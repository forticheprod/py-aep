"""Property synthesis - single-pass post-processing for parsed layers.

After binary parsing produces a raw property tree, this module runs one
pass over it to:

* Set `default_value` on transform properties parsed from the binary.
* Synthesize missing transform properties (AE always exposes twelve).
* Reorder top-level layer groups to match the canonical ExtendScript order.
* Synthesize missing children in standard property groups
  (Material Options, Geometry Options, Layer Styles, Mask atoms, etc.).
* Set `min_value` / `max_value` on properties with known bounds.

The single public entry point is `synthesize_layer_properties`, called
once per layer when its property tree is built
(`Layer._build_property_tree`).

Note:
    Effect parameter synthesis remains a separate dynamic step inside
    `parse_effect()`, because it relies on binary parT/pard data rather
    than static spec tables.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from ..ae_version import get_ae_version_major
from ..models.layers.av_layer import AVLayer
from ..models.layers.camera_layer import CameraLayer
from ..models.layers.light_layer import LightLayer
from ..models.layers.parametric_mesh_layer import ParametricMeshLayer
from ..models.layers.shape_layer import ShapeLayer
from ..models.layers.text_layer import TextLayer
from ..models.layers.three_d_model_layer import ThreeDModelLayer
from ..models.properties.property import Property
from ..models.properties.property_group import (
    PropertyGroup,
    _apply_bounds,
    _derive_layer_styles_enabled,
    _reorder_and_fill,
)
from ..parsers.effect import _bind_point_default
from .property import (
    _PARAMETRIC_MESH_TOP_LEVEL_SPECS,
    _SKIP_FOR_CAMERA,
    _SKIP_FOR_LIGHT,
    _SKIP_FOR_REGULAR_AV,
    _SKIP_FOR_SHAPE,
    _SKIP_FOR_TEXT,
    _TOP_LEVEL_SPECS,
    _TRANSFORM_FIXED_DEFAULTS,
    _TRANSFORM_SPECS,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..models.layers.layer import Layer


# ---------------------------------------------------------------------------
# Recursive child synthesis + bounds application (single pass)
# ---------------------------------------------------------------------------


def synthesize_children(group: PropertyGroup, ae_major: int) -> None:
    """Register deferred child synthesis for a group.

    Child groups and leaf min/max bounds are synthesized when the group's
    `properties` are first accessed. Layer Styles keeps its collapsed
    `enabled` state eagerly derived to preserve existing behavior.
    """
    if group.match_name == "ADBE Layer Styles":
        _derive_layer_styles_enabled(
            group,
            ae_major,
            synthesize_subgroups=False,
        )
    group._deferred_ae_major = ae_major


# ---------------------------------------------------------------------------
# Top-level group synthesis
# ---------------------------------------------------------------------------


def _synthesize_missing_top_level_groups(layer: Layer, ae_major: int) -> None:
    """Add missing top-level property groups expected by ExtendScript.

    ExtendScript always reports a fixed set of top-level property groups
    on every AV layer, even when most are empty.  The binary only stores
    groups that contain data.  This function synthesizes the missing empty
    groups and reorders all groups to match the canonical ExtendScript order.
    """
    specs = _TOP_LEVEL_SPECS
    if isinstance(layer, CameraLayer):
        skip_groups = _SKIP_FOR_CAMERA
    elif isinstance(layer, LightLayer):
        skip_groups = _SKIP_FOR_LIGHT
    elif not isinstance(layer, AVLayer):
        return
    elif isinstance(layer, TextLayer):
        skip_groups = _SKIP_FOR_TEXT
    elif isinstance(layer, ShapeLayer):
        skip_groups = _SKIP_FOR_SHAPE
    elif isinstance(layer, ParametricMeshLayer):
        # Mesh layers expose a different group set AND order (Geometry
        # Options / Essential Properties after Material Assignment), so
        # they use their own full spec list instead of a skip set.
        specs = _PARAMETRIC_MESH_TOP_LEVEL_SPECS
        skip_groups = frozenset()
    else:  # AVLayer
        skip_groups = _SKIP_FOR_REGULAR_AV

    _reorder_and_fill(
        layer, specs, 1, skip=skip_groups, tail_mode="all", ae_major=ae_major
    )

    # Post-processing: Layer Sets elided flag and depth fixup.
    canonical_mns = {s.match_name for s in specs}
    for child in layer.properties:
        if child.match_name == "ADBE Layer Sets":
            child._elided = True
        if isinstance(child, PropertyGroup) and child.match_name in canonical_mns:
            child._property_depth = 1


# ---------------------------------------------------------------------------
# Transform defaults
# ---------------------------------------------------------------------------


def _set_transform_defaults(layer: Layer, ae_major: int) -> None:
    """Assign defaults and synthesize missing transform properties.

    After Effects always exposes twelve transform properties via ExtendScript
    regardless of whether the layer is 2-D or 3-D.  The binary format, however,
    only stores properties relevant to the current layer state.  This function:

    1. Sets `default_value` on every transform property already parsed from
       the binary so that `Property.is_modified` works correctly.
    2. Creates `Property` objects for any of the twelve canonical properties
       that are absent from the binary.
    3. Re-orders `transform.properties` to match the canonical ExtendScript
       order.
    4. Applies context-dependent naming (Rotation vs Z Rotation, Point of
       Interest vs Anchor Point).
    5. Applies min/max bounds on transform leaf properties.

    Spatial defaults (Anchor Point, Position, and the X / Y / Z separated
    followers) depend on layer dimensions - and a camera or light's Position
    on a camera zoom - and are computed here; all other defaults are fixed
    constants defined in `_TRANSFORM_FIXED_DEFAULTS`.
    """
    transform = layer.transform
    if transform is None:
        return

    # Anchor Point is relative to the layer itself (source dimensions),
    # while Position is relative to the containing composition.
    comp_w = layer.containing_comp.width
    comp_h = layer.containing_comp.height
    source_backed = False
    if isinstance(layer, AVLayer):
        if (
            isinstance(
                layer, (TextLayer, ShapeLayer, ParametricMeshLayer, ThreeDModelLayer)
            )
            or layer.null_layer
        ):
            # Source-less AVLayers: anchor defaults to origin. So does a 3D
            # model layer, whose anchor is in model space (AE 2026 reports
            # [0, 0, 0] for an untouched one).
            anchor_w = 0
            anchor_h = 0
        else:
            # The centre of the source, at its current size: set by
            # `follow_source_anchor` below.
            anchor_w = anchor_h = 0
            source_backed = True
    else:
        anchor_w = comp_w
        anchor_h = comp_h

    position = layer._default_position()

    # Spatial defaults depend on layer dimensions. The X / Y / Z followers
    # default to the leader's components: separating a camera or light
    # Position left at its default reads all three unmodified in AE 2026.
    spatial_defaults: dict[str, list[float] | float] = {
        "ADBE Anchor Point": [anchor_w / 2.0, anchor_h / 2.0, 0.0],
        "ADBE Position": position,
        "ADBE Position_0": position[0],
        "ADBE Position_1": position[1],
        "ADBE Position_2": position[2],
    }

    # --- Phase 1: set default_value on properties parsed from binary --------
    existing: dict[str, Property] = {}
    for prop in transform.properties:
        if isinstance(prop, Property):
            existing[prop.match_name] = prop
            # A 2-component Scale padded to 3 used to be handled here. AE
            # never writes one: probed on AE 2026, Scale reads back 3
            # components and ThreeD on a 2D layer as much as a 3D one, and
            # even `setValue([50, 50])` stores [50, 50, 100]. Every one of
            # the 12721 Scale properties in samples/ carries dimensions=3
            # from its own tdb4, so the padding never ran. (Half of it
            # could not have worked anyway: `property_value_type` is a
            # plain property, so the `__dict__` write was discarded.)
            if prop.default_value is not None:
                continue  # already set (e.g. by effect param defs)
            default = _TRANSFORM_FIXED_DEFAULTS.get(prop.match_name)
            if default is None:
                default = spatial_defaults.get(prop.match_name)
            if default is not None:
                # When the parser stores a vector property as a scalar
                # (e.g. Orientation parsed as 0.0 instead of [0,0,0]),
                # coerce the default to match the actual value type.
                if isinstance(default, list) and not isinstance(
                    prop._own_value(), (list, tuple)
                ):
                    default = default[0] if default else 0.0
                prop.default_value = default

    # --- Phase 2: synthesize missing properties & reorder -------------------
    # Match names whose synthesized `value` is 0.0 (inactive separation
    # followers) while their `default` comes from spatial_defaults.
    _INACTIVE_FOLLOWER_VALUE: dict[str, float] = {
        "ADBE Position_0": 0.0,
        "ADBE Position_1": 0.0,
        "ADBE Position_2": 0.0,
    }

    overrides: dict[str, tuple[float | list[float], float | list[float]]] = {}
    for spec in _TRANSFORM_SPECS:
        mn = spec.match_name
        default = _TRANSFORM_FIXED_DEFAULTS.get(mn)
        if default is None:
            default = spatial_defaults.get(mn)
        value: list[float] | float | None = _INACTIVE_FOLLOWER_VALUE.get(mn)
        if value is None:
            value = default
        if value is None:
            value = [0.0] * spec.dimensions if spec.dimensions > 1 else 0.0
        if default is None:
            default = value
        overrides[mn] = (value, default)

    _reorder_and_fill(
        transform,
        _TRANSFORM_SPECS,
        2,
        value_overrides=overrides,
        tail_mode="none",
        ae_major=ae_major,
    )

    # A null's Opacity defaults to 0: left out, it reads 0, while a written
    # 100 reads 100 (AE 2026, a file py writes too).
    if isinstance(layer, AVLayer) and layer.null_layer:
        opacity = cast("Property", transform["ADBE Opacity"])
        opacity.default_value = 0.0
        if not opacity._is_live():
            opacity._value = 0.0

    if source_backed:
        follow_source_anchor(cast("Property", transform["ADBE Anchor Point"]))

    # --- Phase 3: context-dependent naming ----------------------------------
    apply_dimensionality_naming(layer)

    # Camera and Light layers show "Point of Interest" instead of
    # "Anchor Point" in the Transform group.
    if isinstance(layer, (CameraLayer, LightLayer)):
        anchor = transform.property("ADBE Anchor Point")
        if anchor is not None:
            anchor._auto_name = "Point of Interest"

    # --- Phase 4: set min/max on transform properties -----------------------
    for child in transform.properties:
        if isinstance(child, Property):
            _apply_bounds(child)


def follow_source_anchor(anchor: Property) -> None:
    """Read a source-backed layer's default Anchor Point - and the anchor
    itself when left out - as the centre of the source at its current size.

    AE stores a footage, solid or precomp layer's anchor as a fraction of its
    source (`Property._effect_scale`): measured on AE 2026, a left-out one
    reads the new centre, unmodified, after `replaceSource`, a solid resize
    or a precomp resize. An audio-only source has no pixels to scale by, so
    the fraction reads as is: AE 2026 reports [0.5, 0.5, 0].
    """
    cdat = anchor._cdat
    if not anchor._is_live() and cdat is not None:
        cdat.values = [0.5, 0.5, 0.0]
        anchor._value = None
    _bind_point_default(anchor, [50.0, 50.0, 0.0])


def _component(source: Callable[[], list[float]], dim: int) -> Callable[[], float]:
    """One component of the vector `source` returns, read on each call."""
    return lambda: source()[dim]


def _follow_live_defaults(layer: Layer) -> None:
    """Make the defaults that follow other state read it as it changes.

    A layer's Position follows its comp's size, and a camera's its Zoom too;
    a camera or light's Point of Interest follows the comp's centre; a
    camera's Zoom and Focus Distance follow the comp's width and pixel
    aspect. `Layer._write_out_moved_defaults` writes them once moved (AE
    2026 keeps a Point of Interest where it was, modified, on a resize).
    """
    transform = layer.transform
    position = cast("Property", transform["ADBE Position"])
    position._default_value_source = layer._default_position
    for dim in range(3):
        follower = cast("Property", transform[f"ADBE Position_{dim}"])
        follower._default_value_source = _component(layer._default_position, dim)
    if isinstance(layer, (CameraLayer, LightLayer)):
        poi = cast("Property", transform["ADBE Anchor Point"])
        poi._default_value_source = layer._comp_centre
    if isinstance(layer, CameraLayer):
        options = cast("PropertyGroup", layer["ADBE Camera Options Group"])
        for match_name in ("ADBE Camera Zoom", "ADBE Camera Focus Distance"):
            prop = cast("Property", options[match_name])
            prop._default_value_source = layer._default_zoom


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def _flatten_scale_z(scale_prop: Property) -> None:
    """Write Scale Z = 100 through to the chunks, static value and keyframes.

    A 2-D layer's Z is dead data; AE normalizes it to 100 whenever it touches
    the layer rather than leaving a stale number behind.
    """
    if scale_prop.keyframes:
        for kf in scale_prop.keyframes:
            value = kf.value
            if isinstance(value, list) and len(value) >= 3:
                kf.value = [value[0], value[1], 100.0]
        return
    current = scale_prop._own_value()
    if isinstance(current, list) and len(current) >= 3:
        scale_prop.value = [current[0], current[1], 100.0]


def apply_dimensionality_naming(layer: Layer, *, reset_scale_z: bool = False) -> None:
    """Apply the transform state that depends on the layer's dimensionality.

    ExtendScript displays `ADBE Rotate Z` as "Rotation" on a 2-D layer and
    "Z Rotation" on a 3-D one, and always reports Scale Z as 100 for a 2-D
    layer whatever the binary holds. Camera and Light layers are always 3-D.

    Called from synthesis and again whenever `three_d_layer` is written -
    AE 2026 renames in both directions the moment the switch is toggled.

    `reset_scale_z` additionally writes the 100 into the chunk. A 2-D layer's
    Scale Z is not masked but DEAD, and AE normalizes it away the moment it
    touches the layer, in both directions (measured on AE 2026: a file whose
    chunk held Z = 0.4 while 2-D came back holding 1.0 once the layer was
    switched to 3-D, and every keyframe's Z with it; a Z of 40 set while 3-D
    reads 100 once the layer is 2-D and still reads 100 on the way back).
    Only the setter passes it - synthesis must not touch the bytes it is
    describing.
    """
    transform = layer.transform
    if transform is None:
        return
    rotate_z = transform.property("ADBE Rotate Z")
    scale_prop = transform.property("ADBE Scale")
    if layer.is_3d:
        # _reorder_and_fill set _auto_name="Rotation" from the spec;
        # undo it so the sentinel _name_utf8 falls through to
        # MATCH_NAME_TO_AUTO_NAME -> "Z Rotation".
        if rotate_z is not None:
            rotate_z._auto_name = None
        if (
            reset_scale_z
            and isinstance(scale_prop, Property)
            and scale_prop._scale_z_override is not None
        ):
            # The layer is arriving from 2-D, where its Z was dead. AE writes
            # the 100 it was showing into the chunk, so there is nothing left
            # to mask - and a later write to Z then actually sticks. Drop the
            # override FIRST or the write reads back its own 100 and no-ops.
            scale_prop._scale_z_override = None
            _flatten_scale_z(scale_prop)
        return
    if rotate_z is not None:
        rotate_z._auto_name = "Rotation"
    if isinstance(scale_prop, Property):
        if reset_scale_z:
            # Leaving 3-D discards the Z outright, keyframes included.
            scale_prop._scale_z_override = None
            _flatten_scale_z(scale_prop)
        # For parsed properties (cdat path), _resolve_value applies
        # the override; for synthesized properties (_value path),
        # fix the user-facing value directly.
        scale_prop._scale_z_override = 100.0
        if isinstance(scale_prop._value, list) and len(scale_prop._value) >= 3:
            scale_prop._value[2] = 100.0
        for kf in scale_prop.keyframes:
            raw = kf._extract_raw_value()
            if isinstance(raw, list) and len(raw) >= 3:
                kf._value = raw
                kf._value[2] = 1.0


def synthesize_layer_properties(layer: Layer) -> None:
    """Run the full post-parse property synthesis pass on a layer.

    This is the single entry point for all static property enrichment:
    transform defaults, top-level group ordering, recursive child
    synthesis, and min/max bounds application.

    Called once per layer when its property tree is built
    (`Layer._build_property_tree`).

    Args:
        layer: The layer whose property tree should be finalized.
    """
    ae_major: int = get_ae_version_major(layer)

    # --- Synthesize missing top-level groups --------------------------------
    _synthesize_missing_top_level_groups(layer, ae_major)

    # --- Synthesize children & apply min/max (single recursive pass) --------
    for group in layer.properties:
        if isinstance(group, PropertyGroup):
            if group.match_name == "ADBE Transform Group":
                continue  # handled by _set_transform_defaults below
            synthesize_children(group, ae_major=ae_major)
        elif isinstance(group, Property):
            _apply_bounds(group)
            # Time Remap max defaults to 0 when no _tduM chunk provides the
            # actual source duration.
            if group.match_name == "ADBE Time Remapping" and group._tduM is None:
                group._max_value_fallback = 0

    # After the pass: a camera's default Position reads its Zoom, which is
    # only synthesized (when AE left it out) once its group is registered.
    _set_transform_defaults(layer, ae_major)
    _follow_live_defaults(layer)
