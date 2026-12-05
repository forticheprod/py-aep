# Contributing Guide

This guide helps you understand the py_aep codebase and contribute new features, fixes, and improvements.

## Quick Start

1. **Fork and clone** the repository
2. **Install with dev dependencies**:
   - With uv (recommended): `uv sync --extra dev`
   - With pip: `pip install -e ".[dev]"`
3. **Run tests**: `uv run pytest` (or `pytest`)
4. **Make your changes** following this guide
5. **Submit a pull request**

## Understanding the Codebase

### Architecture Overview

py_aep transforms binary .aep files into typed Python objects through a three-stage pipeline:

```
.aep file > Binary I/O (binary/) > Raw Chunks > Parsers > Model Classes
```

**Stage 1: Binary Parsing**
- `src/py_aep/binary/chunk.py` - Chunk base classes, `read_aep()`/`write_aep()`
- `src/py_aep/binary/fmt_field.py` - `fmt_field()` declarative field-format binding
- `src/py_aep/binary/bitfield.py` - `BitField` descriptor for single-bit flag access
- `src/py_aep/binary/utils.py` - Chunk navigation helpers (`find_by_type`, `find_by_list_type`, `filter_by_type`)
- Chunk modules: `scalar_chunks.py`, `property_chunks.py`, `item_chunks.py`, `composition_chunks.py`, `layer_chunks.py`, `misc_chunks.py`, `footage_chunks.py`, `render_chunks.py`

**Stage 2: Data Transformation (Parsers)**
- `src/py_aep/parsers/` - Locate chunks and pass chunk references to model constructors
- Entry point: `parse()` in `__init__.py`
- Pattern: Each parser receives chunks + context, passes chunks to the model

**Stage 3: Data Models**
- `src/py_aep/models/` - Classes using ChunkField descriptors, mirroring AE's object model
- `items/` - CompItem, FootageItem, FolderItem
- `layers/` - Layer types (AVLayer, TextLayer, ShapeLayer, etc.)
- `properties/` - Effects and animation (Property, PropertyGroup, Keyframe, MarkerValue)
- `sources/` - Footage sources (FileSource, SolidSource, PlaceholderSource)
- `renderqueue/` - Render queue (RenderQueueItem, OutputModule, SettingsView)
- `text/` - TextDocument and FontObject (COS-dict-backed via CosField descriptors)

**Supporting Modules**
- `src/py_aep/enums/` - Enumerations matching ExtendScript values
- `src/py_aep/resolvers/` - Business logic for computing derived values
- `src/py_aep/cos/` - COS (PDF-like) format parser for embedded text data
- `src/py_aep/models/validators.py` - Field validators for model attributes

### Key Concepts

**Chunks**: AEP files use the RIFX format (big-endian RIFF). The file is a tree of "chunks" identified by 4-character types (e.g., `"cdta"`, `"ldta"`).

**LIST chunks**: Special chunks that contain other chunks. They have a `list_type` field (e.g., `"Layr"` for layers).

**Chunk data access**: Chunk attributes live directly on the chunk:
```python
chunk.list_type          # the list_type of a LIST chunk
cdta_chunk.time_scale    # a typed field on the chunk
```

**Chunk navigation**: Use helper functions from `binary/utils.py`:
```python
from py_aep.binary.utils import find_by_type, find_by_list_type, filter_by_type

data_chunk = find_by_type(chunks=child_chunks, chunk_type="cdta")
comp_chunk = find_by_list_type(chunks=root_chunks, list_type="Comp")
layer_chunks = filter_by_list_type(chunks=comp_chunks, list_type="Layr")
```

**ChunkField descriptors**: Model attributes backed by binary chunk fields or chunk `@property`. Reads and writes pass through to the binary:
```python
class CompItem(AVItem):
    frame_rate = ChunkField[float](
        "_cdta", "frame_rate",
    )
    """The frame rate of the composition. Read / Write."""
```

When a user writes `comp.frame_rate = 30.0`, the descriptor converts the value back to binary representation and writes it to the underlying chunk.

**Serialization roundtrip**: `parse()` then `save()` must produce byte-identical output. Parsers must not mutate chunk data. ChunkField descriptors use `reverse` (scalar) to convert user-facing values back to binary format. For multi-field writes, add a `@property` with a setter on the chunk class. The binary writer (`write_aep()`) backpatches parent chunk sizes automatically.

### Property & Effect Parsing Flow

Properties go through three pipeline stages: binary parsing, type dispatch, and post-processing (defaults and synthesis). The diagram below shows the full call chain.

#### Overview

```mermaid
flowchart TD
    AEP[".aep file"] --> Binary["Binary I/O (binary/)"]
    Binary --> Chunks["Raw RIFX chunks"]
    Chunks --> PL["Layer._build_property_tree()\n(first property access)"]

    subgraph Phase1["Phase 1 - Effect Definitions (project-level)"]
        EfdG["LIST:EfdG"] --> EfDf["EfDf children"]
        EfDf --> parT["LIST:parT > pard chunks"]
        parT --> ParamDefs["effect_param_defs\n{effect_mn > {param_mn > def}}"]
    end

    subgraph Phase2["Phase 2 - Property Dispatch (parse_properties)"]
        PL --> MNR["get_match_name_runs()"]
        MNR --> dispatch{"list_type?"}
        dispatch -->|"tdgp"| PG["parse_property_group()\n--> recursive parse_properties()"]
        dispatch -->|"tdbs"| PP["parse_property()\ntdsb + tdb4 + cdat + keyframes"]
        dispatch -->|"sspc"| PE["parse_effect()"]
        dispatch -->|"tdgp +\nADBE Mask Atom"| PM["_parse_mask_atom()\n--> MaskPropertyGroup"]
        dispatch -->|"otst / btds / om-s"| PS["parse_orientation()\nparse_text_document()\nparse_shape()"]
        dispatch -->|"mrst"| MK["parse_markers()"]
        dispatch -->|"OvG2"| SK["skipped\n(Essential Graphics\noverride metadata)"]
    end

    subgraph Phase2A["Effect Parsing (parse_effect)"]
        PE --> FN["fnam (effect name)"]
        PE --> PD["parse_effect_param_defs()\nfallback: project._effect_param_defs"]
        PD --> EPP["_parse_effect_properties()"]
        EPP --> Walk["ordered walk over param_defs:\nmerge existing | synthesize missing"]
        Walk --> Tail["append tail children\n+ synthesize Compositing Options"]
    end

    PG --> Result["Layer with properties"]
    PP --> Result
    PE --> Result
    PM --> Result
    PS --> Result
    MK --> Result
    Result --> PostProc["Post-processing\n(see lifecycle below)"]
    Phase1 -.-> PE
```

#### Property Synthesis Lifecycle

Every property on a layer goes through a well-defined lifecycle from binary parsing to user-facing API. The diagram below shows every state a property can be in and what triggers transitions between them.

##### State Diagram

```mermaid
stateDiagram-v2
    direction TB

    state "1. Binary Parsing" as Phase1
    state "2. Post-Processing (Synthesis)" as Phase2
    state "3. User API" as Phase3

    state Phase1 {
        direction LR
        state "parse_properties()\ndispatch by list_type" as Dispatch
        state "parse_property()\nparse_property_group()" as ParseProp
        state "parse_effect()\n+ _synthesize_effect_property()" as ParseEffect

        Dispatch --> ParseProp : tdbs / tdgp
        Dispatch --> ParseEffect : sspc
    }

    state Phase2 {
        direction TB
        state "synthesize_layer_properties()" as SLP
        state "_synthesize_missing_top_level_groups()\nreorder + synthesize top-level" as SMTLG
        state "_set_transform_defaults()\ndefault_value + reorder + synthesize + bounds" as STD
        state "synthesize_children()\nrecursive _reorder_and_fill()\n+ Layer Styles enabled\n+ min/max bounds" as SC

        SLP --> SMTLG
        SMTLG --> STD
        STD --> SC
    }

    state Phase3 {
        direction LR
        state "Read\n(works on real & synthesized)" as Read
        state "Write" as Write
        state "_ensure_materialized()\nflip synthetic flags" as Mat

        Read --> Read
        Write --> Mat : if synthetic
        Write --> Read : if already real
        Mat --> Read : materialized
    }

    [*] --> Phase1 : parse(aep_file)
    Phase1 --> Phase2
    Phase2 --> Phase3 : parser scope exits
```

Every parser entry point (`parse_layer`, `parse_properties`, `parse_effect`, ...) is decorated with `_suppress_materialization()`, which forbids descriptor writes while the parser runs - a guard for round-trip idempotency: parsers must never mutate chunk data. Parsers fill in decoded values with the private `Property._cache_value()` / `Keyframe._cache_value()` helpers (or `__dict__` overrides), never the public setters; the public setters always have user-write semantics (validation, keyframe guard, container rebuilds). Because the parsers own this scope, call sites that re-parse chunks (e.g. `Layer.duplicate()`, deferred layer parsing) need no wrapping. Once the parsers return, end-user writes are allowed.

Layers are built in two steps. `comp.layers` runs `parse_layer`, which builds each layer from its `ldta` and name alone; the property tree waits until something reads a property (`_properties` stays out of the instance until then, so the first read lands in `Layer.__getattr__`, which runs `Layer._load_property_tree` under the same guard). The binary side matches: a layer's root `tdgp` is decoded on first access, and decoding it leaves each top-level group (Transform, Effects, ...) to its own first access (`binary/chunk.py` `_deferred_children`). So a reader of layer attributes alone (names, times, sources, flags) never decodes or builds properties: layer attributes must not read the property tree when the chunks answer (see `AVLayer.time_remap_enabled`). A synthesized value the tree caches is then computed when the tree is built, not at parse time: state that moves a left-out default must build the affected trees before it changes (`CompItem._build_live_defaults`).

Each property in the tree is in one of two states:

| State | Backing | Created by | Value source | Writable? |
|---|---|---|---|---|
| **Real** | `TdsbChunk` + `Tdb4Chunk` + `CdatChunk` (synthetic=False) | `parse_property()`, `parse_property_group()`, `parse_effect()` (existing params) | `cdat` chunk or keyframes | Yes, directly |
| **Synthesized** | `TdsbChunk` + `Tdb4Chunk` (synthetic=True) | `Property._new()`, `_synthesize_effect_property()`, `_reorder_and_fill()` (in `models/properties/property_group.py`) | `PropSpec.value` / `PropSpec.default_value` / effect param def | Yes, triggers materialization on first write |

##### Lifecycle Phases in Detail

**Phase 1 - Binary parsing**: Dispatch by `list_type` is shown in the overview flowchart above. Most dispatch targets produce properties with real chunk backing. The exception is `parse_effect()` (sspc), which produces a mix: existing params get real backing, missing params are synthesized with `synthetic=True` chunks via `_synthesize_effect_property()`.

**Phase 2 - Post-processing** (single pass in `synthesis/core.py`):

After `parse_properties` returns, `Layer._build_property_tree` calls `synthesize_layer_properties(layer)` - the single entry point for all static property enrichment. All writes during this phase use synthetic chunks (the `_suppress_materialization` scope opened by `Layer._load_property_tree` is still active).

```
Layer._build_property_tree()
  |
  +-- synthesize_layer_properties(layer)     # synthesis/core.py
        |
        +-- _synthesize_missing_top_level_groups()    # Site 1: Top-level groups
        |     _reorder_and_fill() with _TOP_LEVEL_SPECS
        |     - synthesizes missing groups (up to 17 for AVLayer)
        |     - skips groups irrelevant to layer type (text-only, shape-only)
        |     - reorders to canonical ExtendScript order
        |
        +-- _set_transform_defaults(layer)            # Site 2: Transform
        |     Phase 1: set default_value on parsed transform properties
        |     Phase 2: _reorder_and_fill() with _TRANSFORM_SPECS
        |              - synthesizes missing transform properties (up to 12)
        |              - reorders to canonical ExtendScript order
        |     Phase 3: context-dependent naming (2D/3D, Camera/Light)
        |     Phase 4: apply min/max bounds on transform leaf properties
        |
        +-- for each top-level PropertyGroup:         # Site 3: Sub-properties
              synthesize_children(group)
                _reorder_and_fill() with _GROUP_CHILD_SPECS
                - synthesizes missing children for known groups
                - special handling for Layer Styles sub-groups
                - derives collapsed enabled state for Layer Styles
                  and mirrors it onto Blend Options
                - applies _PROPERTY_MIN_MAX bounds to leaf children
                - recurses into PropertyGroup children
```

Effect parameter synthesis (Site 4) remains a separate dynamic step inside `parse_effect()` > `_parse_effect_properties()` during Phase 1, because it relies on binary parT/pard data rather than static spec tables. See the effect parameter definitions section below.

**Phase 3 - User API** (materialization on write):

After the parsers return, the `_suppress_materialization` guard is released and the property tree is ready for use. Properties with real chunk backing are directly readable and writable. Synthesized properties (synthetic=True) are readable immediately - writes trigger materialization:

```
user writes comp.layers[0].transform.opacity.value = 50
  |
  +-- ChunkField.__set__() on Property
  |     calls obj._ensure_materialized()
  |
  +-- Property._ensure_materialized()
  |     if _tdsb.synthetic:
  |       parent._ensure_materialized()     # recursive: ensure parent group exists
  |       flip synthetic=False on entire subtree
  |     else: no-op (already real)
  |
  +-- ChunkField writes value to chunk
```

After materialization the property is indistinguishable from one parsed from binary. The synthetic flags are cleared and all subsequent reads and writes go through real chunk fields.

##### Materialization Trigger Convention

Materialization is triggered explicitly:

- **`ChunkField.__set__`** calls `obj._ensure_materialized()` automatically.
- **`@property` setters** must call `self._ensure_materialized()` as their first statement.

When adding a new writable `@property` on `PropertyBase`, `Property`, or `PropertyGroup`, add `self._ensure_materialized()` as the first line of the setter.

##### _reorder_and_fill - The Core Synthesis Primitive

All static synthesis sites delegate to `_reorder_and_fill()` (in `models/properties/property_group.py`). This function takes a container (layer or group), a list of canonical specs, and:

1. **Preserves** existing children: moves them to canonical position, updates metadata (`_auto_name`, `color`, `min_value`, `max_value`, `default_value`, `can_vary_over_time`)
2. **Synthesizes** missing children: creates `Property._new()` (for `PropSpec`) or empty `PropertyGroup` (for `GroupSpec`) with `synthetic=True` backing
3. **Skips** match names in the `skip` set (layer-type filtering)
4. **Appends** non-spec children at the end, controlled by `tail_mode`:
   - `"none"` - drop non-spec children (transform)
   - `"groups"` - keep only `PropertyGroup` children (default)
   - `"all"` - keep everything (top-level groups)

#### Key Spec Tables (in `synthesis/property.py`)

- **`PropSpec`** - Metadata for synthesizing a leaf `Property` (match_name, name, value, type, dimensions, spatial, color, min/max, default_value, can_vary_over_time)
- **`GroupSpec`** - Metadata for synthesizing an empty `PropertyGroup` (match_name, name)
- **`_GROUP_CHILD_SPECS`** - Maps group match_name to ordered child specs (Material Options, Camera, Light, Masks, Blend Options, Vector shapes, etc.)
- **`_LAYER_STYLE_CHILD_SPECS`** - Maps Layer Style sub-group match_name to child specs (Drop Shadow, Inner Glow, etc.)
- **`_TRANSFORM_SPECS`** / **`_TRANSFORM_FIXED_DEFAULTS`** - Transform property canonical order and fixed defaults
- **`_TOP_LEVEL_SPECS`** - Canonical order and specs of top-level property groups on a layer

#### Override Tables (in `models/properties/overrides.py`)

Facts that once needed large hand-curated tables are derived from the
binary wherever After Effects actually stores them; the override tables
hold only the residue. Effect parameters read `canVaryOverTime` from the
`pard` flags byte (`PardChunk.param_flags`) and their valid
`minValue`/`maxValue` range from the pard bounds fields - the override
tables cover non-effect properties and a handful of AE internals where
the binary disagrees with ExtendScript.

Before adding a new table entry, check whether the value can be derived
from chunk data instead: create a sample exercising the property, export
its ExtendScript JSON, and probe the pard/tdb4 bytes against it. A wrong
value that repeats across many match names is usually an undecoded field,
not a list of exceptions.

#### Effect Parameter Definitions

Effects use a two-level param def system:

1. **Project-level** (`LIST:EfdG`): Parsed once during `parse_project_item()` into `project._effect_param_defs`. Contains canonical parameter names, types, defaults, and min/max.
2. **Layer-level** (`LIST:parT` inside `LIST:sspc`): Parsed per effect instance. Overrides project-level if present.

During `_parse_effect_properties()`:
- A single ordered walk over `param_defs` handles both cases: existing binary properties are enriched via `_merge_param_def()`, while missing parameters are synthesized via `_synthesize_effect_property()` (creates `Property` with `synthetic=True` chunks). Children come out in canonical `parT` order without a separate sort.
- Tail children not in `param_defs` (e.g. `ADBE Effect Built In Params`) are appended in their original parsed order.
- If `ADBE Effect Built In Params` (Compositing Options) is absent from the binary, it is synthesized as an empty `PropertyGroup` so that `synthesize_children()` can fill it from `_COMPOSITING_OPTIONS_SPECS` during post-processing.

#### Keyframe Mutations & Complex Property Kinds

Keyframe mutations (`add_key`, `remove_key`, `set_value_at_time`) must
reproduce AE's on-disk forms exactly - After Effects silently drops
layers whose `tdb4` metadata is inconsistent with their keyframe state.

For numeric properties, animating swaps the `cdat` for a keyframe
`LIST:list` (lhd3 + ldat) and rewrites `tdb4` to the animated state;
removing the last keyframe reverts both.

Orientation, marker, shape, gradient and text store per-keyframe values
in a parallel sibling container instead of the ldat items. Everything
kind-specific (wrapper / container LIST types, header item type, value
chunk construction, static `cdat` form, materialization `tdb4`
baselines) lives in one descriptor per kind in
`models/properties/parallel.py`; the generic mutation algorithms in
`Property` are written once against those descriptors. To change one
kind's behavior or add binary knowledge, edit its `ParallelKind`
subclass - not the algorithms.

When changing mutation code, validate against AE itself, not just the
Python round-trip:

1. Generate ground truth: save AE file pairs differing only in the
   mutation (e.g. static vs one keyframe) and diff with `aep-compare`.
2. Replicate the mutation with py_aep and `aep-compare` the output
   against AE's file - only save counters and opaque GUI caches should
   differ.
3. Open and re-save the py_aep output in AE headlessly (see
   `scripts/jsx/ae_resave.jsx`), verifying the property's `numKeys` and
   values survive - `save()` silently fails on damaged files.

#### Chunk Types Reference

| Chunk | Role |
|---|---|
| `tdmn` | Match name identifier (links property to its spec) |
| `LIST:tdgp` | PropertyGroup container |
| `LIST:tdbs` | Leaf Property container (fixed children: tdsb, tdsn, tdb4) |
| `tdsb` | Property flags (enabled, hidden, ratio_unlinked, roto_bezier, dimensions_separated) |
| `tdsn` | Property display name |
| `tdb4` | Property metadata (dimensions, is_spatial, color, can_vary_over_time, ...) |
| `cdat` | Property static value data |
| `LIST:list` | Keyframe container (lhd3 header + ldat items) |
| `LIST:sspc` | Effect container (fnam + tdgp + parT) |
| `LIST:parT` / `pard` | Effect parameter definitions |
| `LIST:EfdG` / `EfDf` | Project-level cached effect definitions |
| `LIST:om-s` | Shape/mask path data |
| `LIST:otst` | Orientation property |
| `LIST:btds` | Text document property (COS format) |
| `LIST:mrst` | Marker property container |
| `LIST:OvG2` | Essential Graphics override metadata (skipped) |

## Development Workflow

### Setting Up Your Environment

```bash
# Clone the repository
git clone https://github.com/forticheprod/py-aep.git
cd py-aep

# Install with dev dependencies (pick one)
uv sync --extra dev    # recommended
pip install -e ".[dev]" # alternative

# Verify installation
uv run pytest
```

### Running Checks

```bash
# Run all tests (parallel)
uv run pytest

# Run with coverage
uv run pytest --cov=src/py_aep --cov-report html --cov-report term:skip-covered

# Type checking
uv run ty check src/py_aep

# Linting and formatting
uv run ruff check src/ tests/ ; uv run ruff format src/ tests/
```

### CLI Tools

#### aep-validate

Compare parsed output against ExtendScript JSON. **Use after any parsing change.**

```bash
# Basic validation
aep-validate sample.aep sample.json

# All field comparisons
aep-validate sample.aep sample.json --verbose

# Filter by category
aep-validate sample.aep sample.json --category layers
```

#### aep-compare

Compare AEP files to find byte-level differences. **Use to investigate unknown fields.**

```bash
# Two-file comparison
aep-compare file1.aep file2.aep

# Multi-file comparison against a reference
aep-compare ref.aep v1.aep v2.aep v3.aep
```

#### aep-inspect

Single-file chunk inspection: item summary, chunk tree, hex dumps.

```bash
# Item summary / full chunk tree
aep-inspect file.aep
aep-inspect file.aep --tree

# List all chunk paths in a file
aep-inspect file.aep --list

# Dump raw bytes of a specific chunk path
aep-inspect file.aep --dump "LIST:Fold/ftts"
```

#### aep-visualize

Visualize the parsed project structure:

```bash
aep-visualize project.aep
aep-visualize project.aep --depth 2
aep-visualize project.aep --no-properties
```

#### After Effects JSX Scripts

Located in `scripts/jsx/`, these scripts help generate test samples and validation data:

**export_project_json.jsx**: Export AE project to JSON for testing. Open After Effects, open your .aep file, then File > Scripts > Run Script File. The resulting `.json` file serves as ground truth for `aep-validate`.

**generate_model_samples.jsx**: Generate comprehensive test samples covering many attributes. Used by the test suite.

#### Expression Probe

Located in `scripts/expressions/`, these scripts take After Effects' expression results and check py_aep against them:

- **expr_probe.jsx** builds a project with one layer of each kind, sets each probe expression on a property and records the value AE gives at each time. `samples/expressions/probe.aep` is the project it builds in AE 2026.
- **run_probe.ps1** runs it headless, once per expression engine. `-Cases` runs a case list instead of the built-in cases.
- **score.py** replays a run in py_aep and lists the cases that differ from AE. `--against` lists the cases where AE's result differs from another run.
- **build_test_truth.py** turns the runs into `tests/data/expression_truth.json.gz`, which `tests/roundtrip/test_expression_truth.py` replays. The runs themselves are not in the repository.

When a new After Effects version comes out, check it as below. The commands take AE 2027 as the example.

1. Run the language cases in it.
   ```powershell
   pwsh scripts/expressions/run_probe.ps1 -AeVersion 2027 -Cases scripts/expressions/versions_cases.txt -OutDir <truth>/ae_truth_ver/ae2027
   ```
2. Score py_aep on the run and list what changed since the previous version.
   ```powershell
   uv run python scripts/expressions/score.py <truth>/ae_truth_ver/ae2027 --against <truth>/ae_truth_ver/ae2026
   ```
3. If AE changed, add a profile to `src/py_aep/expressions/js/profiles.json` with the language level and the built-ins it hides, and return it from `profile_for` in `src/py_aep/expressions/__init__.py`. Score again until py_aep scores as it does on the previous version.
4. Add `ae_truth_ver/ae2027` to `SETS` in `build_test_truth.py`, rebuild the truth and run the expression tests.
   ```powershell
   uv run python scripts/expressions/build_test_truth.py <truth>
   uv run pytest tests/roundtrip/test_expression_truth.py
   ```

### Debugging Tips

**Finding chunk types**: Use `aep-visualize` to see the parsed project structure.

**Comparing files**: To understand what bytes change when you modify an attribute:
1. Create a minimal .aep file and save it
2. Change ONE attribute in After Effects and save as a different file
3. Compare: `aep-compare before.aep after.aep`

**Using Python REPL**:
```python
from py_aep import parse

app = parse("samples/models/composition/bgColor_custom.aep")
comp = app.project.compositions[0]
print(comp.frame_rate)
```

## Adding New Features

### Adding a New Attribute

#### 1. Identify the Data Location

Use `aep-compare` to find where the attribute is stored:

```bash
# Create two files that differ only in the target attribute
aep-compare without_attr.aep with_attr.aep
```

Note the chunk type and byte position.

#### 2. Update Binary Chunk (if needed)

If the chunk type isn't already parsed, add a chunk class in the appropriate `binary/*_chunks.py` module:

```python
@register("xxxx")
@attrs.define
class XxxxChunk(Chunk):
    my_field: int = u1_field(default=1)
```

For boolean flags, use `BitField`:
```python
my_flag = BitField("_flags_byte", bit=2)
```

#### 3. Update the Model

Add the attribute as a **ChunkField descriptor** on the model class. Use inline docstrings after each field:

```python
class CompItem(AVItem):
    """Composition item containing layers."""

    shutter_angle = ChunkField[int](
        "_cdta", "shutter_angle",
    )
    """
    The shutter angle setting for the composition. This corresponds to the
    Shutter Angle setting in the Advanced tab of the Composition Settings
    dialog box. Read / Write.
    """
```

For read-only fields, set `read_only=True`:

```python
    duration = ChunkField[float](
        "_cdta", "duration",
        transform=...,
        read_only=True,
    )
    """The total duration of the composition, in seconds. Read-only."""
```

**Descriptor types:**

| Pattern | When to use |
|---------|-------------|
| `ChunkField("_body", "field")` | Direct 1:1 mapping to a fmt_field |
| `ChunkField.bool("_body", "field")` | Boolean field (BitField, coerce=bool, or @property); bakes in `validate_bool` |
| `ChunkField.bool("_body", "field", transform=bool, reverse=int)` | Generic integer field exposed as `bool` |
| `ChunkField.enum(MyEnum, "_body", "field")` | IntEnum field (auto-detects `from_binary`/`to_binary`) |
| `ChunkField.enum(MyEnum, "_body", "field", allow_out_of_enum_values=True)` | As above, but an out-of-enum stored value reads back raw (writes stay strict) |
| `ChunkField("_body", "computed_prop")` | Multi-field derived value via chunk-level computed `@property` with setter |
| `@property` (with optional setter) | Computed from multiple fields or non-chunk data |

**Important**: Always add docstrings referencing the [After Effects Scripting Guide](https://ae-scripting.docsforadobe.dev/). Keep docstring lines under 80 characters. End each docstring with "Read-only." or "Read / Write." as appropriate.

#### 4. Update the Parser

Parsers should be thin chunk-locators: find chunks, pass chunks to the model constructor. Don't extract individual fields:

```python
def parse_comp_item(child_chunks: list[Chunk], ...) -> CompItem:
    cdta_chunk = find_by_type(chunks=child_chunks, chunk_type="cdta")

    return CompItem(
        _cdta=cdta_chunk,  # Pass the whole chunk
        # ... other chunks and non-chunk args ...
    )
```

The **constructor parameter ordering** convention is: private chunk bodies (`_`-prefixed) first, then back-references (`project`, `parent_folder`, etc.), then public domain parameters.

#### 5. Add Enum Mappings (if binary values differ from ExtendScript)

Single-parameter binary-to-ExtendScript mappings use a `from_binary` classmethod on the enum:

```python
# In enums/general.py
class BlendingMode(IntEnum):
    ADD = 1
    MULTIPLY = 2
    # ...

    @classmethod
    def from_binary(cls, value: int) -> BlendingMode:
        _MAP = {0: cls.ADD, 1: cls.MULTIPLY, ...}
        return _MAP.get(value, cls.ADD)
```

Multi-parameter mappings go in `enums/mappings.py`:

```python
def map_alpha_mode(value: int, has_alpha: bool) -> AlphaMode:
    ...
```

#### 6. Validate and Test

**Always validate** parsed output against ExtendScript using `aep-validate`:

```bash
aep-validate sample.aep sample.json
```

Create a test in the appropriate test file:

```python
def test_comp_shutter_angle():
    app = parse("samples/models/composition/shutterAngle_180.aep")
    comp = app.project.compositions[0]
    assert comp.shutter_angle == 180.0
```

For writable fields, add a **roundtrip test** in `tests/roundtrip/` (these
parse fresh so a mutation can never corrupt a cached read-only sample),
following the pattern in `tests/roundtrip/test_models_composition.py`:

```python
class TestRoundtripShutterAngle:
    def test_modify_shutter_angle(self, tmp_path: Path) -> None:
        project = parse_project_fresh(SAMPLES_DIR / "shutterAngle_180.aep")
        comp = project.compositions[0]
        assert comp.shutter_angle == 180

        comp.shutter_angle = 360
        project.save(tmp_path / "modified.aep")

        project2 = parse_project_fresh(tmp_path / "modified.aep")
        assert project2.compositions[0].shutter_angle == 360
```

#### 7. Create Test Samples

Use After Effects to create test samples:
- One .aep file per test case, minimal project structure
- Naming: `samples/models/<type>/<attribute>_<value>.aep`
- Run the JSX export script to generate the matching `.json` file

#### 8. Document the Binary Layout

[docs/file_format.md](docs/file_format.md) is the specification of the `.aep`
format. Add what you decoded to the chunk's section (a new row in its offset
table, or a new section and a row in the chunk index for a new chunk), with
the evidence the rest of the page states: which samples show it, what After
Effects does with it.

### Adding Boolean Flags (1-bit Attributes)

Boolean flags are stored as individual bits within a byte:

#### 1. Find the Bit Position

```bash
aep-compare test_false.aep test_true.aep
```

Convert byte values to binary to identify the bit:
```
10 (decimal) = 00001010 (binary)
14 (decimal) = 00001110 (binary)
                    ^
                    bit 2 changed
```

#### 2. Update Binary Chunk

Add a `BitField` to the chunk class:

```python
@register("cdta")
@attrs.define
class CdtaChunk(Chunk):
    _flags: int = fmt_field("B", endian=">", default=0)
    motion_blur = BitField("_flags", bit=5)
```

#### 3. Wire to Model

Use `ChunkField.bool` (it bakes in `validate=validate_bool`, so a
writable bool field cannot silently take a non-bool):

```python
motion_blur = ChunkField.bool("_cdta", "motion_blur")
"""When `True`, motion blur is enabled for the composition. Read / Write."""
```

## Testing

### Running Tests

```bash
# Run all tests
uv run pytest

# Run all tests in one folder (e.g. only read-only, or only roundtrip)
uv run pytest tests/read_only

# Run specific test file
uv run pytest tests/read_only/test_models_layer.py

# Run specific test
uv run pytest tests/read_only/test_models_layer.py::TestLayerBasic -v

# Run with coverage
uv run pytest --cov=src/py_aep --cov-report html --cov-report term:skip-covered
```

### Test Structure

Tests are split into three folders by how they touch sample projects:

- `tests/read_only/` - parse a sample and only **read** it (assert against
  ExtendScript JSON). These share an `lru_cache`d parse via
  `helpers.parse_project`, so they must never mutate the parsed objects.
- `tests/roundtrip/` - **mutate** a project (setters, add / remove /
  duplicate, save + reparse). These parse fresh via
  `helpers.parse_project_fresh` (or `py_aep.parse`) so a mutation can never
  corrupt a cached read-only sample shared by another worker.
- `tests/unit/` - exercise pure functions, in-memory chunks, byte-level
  round-trips, or the CLI - no sample model project involved.

Shared helpers live in `tests/helpers.py`, importable from any folder as
`from helpers import ...` (enabled by `pythonpath = ["tests"]`). A given model
type can have a file in more than one folder, e.g. both
`read_only/test_models_layer.py` and `roundtrip/test_models_layer.py`.

### Writing Tests

Follow the existing test patterns. Compare with JSON values whenever possible:

```python
def test_attribute_name():
    """Test parsing <attribute> from <object>."""
    app = parse("samples/models/<type>/<attribute>_<value>.aep")
    project = app.project
    comp = project.compositions[0]
    assert comp.attribute_name == expected_value
```

For writable attributes, add roundtrip tests (parse > modify > save > re-parse > assert).

### Creating Test Samples

Test samples should be minimal and focused:
- One .aep file per test case
- Minimal project structure (one comp, one layer if possible)
- Descriptive filename: `<attribute>_<value>.aep`
- Store in `samples/models/<type>/`

## Code Style

### Python Conventions

- **Type hints**: All functions must have type hints (ruff `ANN` rules)
- **Imports**: Use `from __future__ import annotations` in every file; modern type syntax (`list[int]` not `List[int]`)
- **Conditional imports**: Use `TYPE_CHECKING` to avoid circular imports
- **Naming**: `snake_case` for functions/variables, `PascalCase` for classes
- **Paths**: Use `pathlib` for file paths
- **Docstrings**: Google-style (Args, Returns, Raises sections) for functions; inline docstrings after each field for model classes
- **Cross-references**: Use mkdocstrings syntax `[ClassName][]` or `[text][fully.qualified.path]` to link to other classes in docstrings. Do **not** use Sphinx-style `:class:` / `:func:` notation.
- **No `struct` module in model code**: All binary decoding is in `binary/` chunk classes

### Avoiding Code Slop

- **No identity casts**: don't `int(x)` when x is already int, `str(x)` when x is already str, `bool(x == y)` when `==` already returns bool
- **No redundant exception tuples**: `except (SpecificError, Exception)` - `Exception` already catches everything
- **Only catch what can be raised**: don't add `try/except` "just in case"
- **No silent `except Exception: pass`** without a comment explaining why
- **No dead defaults**: `getattr(obj, "attr", 0)` when the attribute always exists is misleading - access directly
- **Comments explain WHY, not WHAT**: `# Convert None to 0 for pre-v23 files` is useful; `# Get the chunk` is not
- **No docstrings that restate the function name or signature**

### Linting and Type Checking

```bash
# Check code style and auto-fix
uv run ruff check src/ tests/ ; uv run ruff format src/ tests/

# Type checking
uv run ty check src/py_aep
```

## Documentation

### Building Documentation

```bash
# Install docs dependencies
uv sync --extra docs

# Build static site
uv run zensical build --strict

# Serve with live reload
uv run zensical serve --strict
```

Documentation is auto-deployed to GitHub Pages when changes are pushed to `main`.

### Writing Documentation

API docs are auto-generated from docstrings using mkdocstrings. Reference the [After Effects Scripting Guide](https://ae-scripting.docsforadobe.dev/) in docstrings.

The `.aep` format itself is specified by hand in [docs/file_format.md](docs/file_format.md): every chunk, its layout, the file versions that write it, and a chunk index. Keep it current: a change that adds or decodes a chunk, a field or a version-dependent layout documents it there in the same pull request, stating the evidence (sample files, measurements on After Effects) rather than guesses.

Use [scoped cross-references](https://mkdocstrings.github.io/python/usage/configuration/docstrings/#scoped_crossrefs) to link to other classes:

```python
# Short form - resolved via scoped cross-references
"""The [CompItem][] that contains this layer."""

# Explicit path - for cross-module or ambiguous references
"""See [FileSource][py_aep.models.sources.file.FileSource]."""

# Don't use Sphinx-style notation
"""Returns a :class:`CompItem` instance."""  # Wrong
```

## Getting Help

- **Issue tracker**: [GitHub Issues](https://github.com/forticheprod/py-aep/issues)
- **Discussions**: [GitHub Discussions](https://github.com/forticheprod/py-aep/discussions)
- **After Effects Scripting**: [Official Scripting Guide](https://ae-scripting.docsforadobe.dev/)
- **Lottie Docs**: [AEP format documentation](https://github.com/hunger-zh/lottie-docs/blob/main/docs/aep.md)
