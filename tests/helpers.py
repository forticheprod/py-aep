"""Shared test helpers for py_aep tests.

Importable from any test module (including subfolders) thanks to
``pythonpath = ["tests"]`` in ``pyproject.toml``.

Caching policy
--------------
`parse_project` / `parse_app` are ``lru_cache``d so the read-only tests
under ``tests/read_only/`` can share a single parsed sample per worker
without re-parsing on every test. This is ONLY safe because those tests
never mutate the project. Mutation / roundtrip tests live under
``tests/roundtrip/`` and parse fresh via ``from py_aep import parse`` so
they never touch the shared cached instances.
"""

from __future__ import annotations

import io
import json
import math
import os
import struct
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from attrs import fields

from py_aep import Application, Project
from py_aep import parse as _parse_aep
from py_aep.binary.chunk import write_aep
from py_aep.binary.utils import (
    filter_by_list_type,
    find_by_list_type,
    find_by_type,
    recursive_find,
)

if TYPE_CHECKING:
    from py_aep.models.items.composition import CompItem
    from py_aep.models.items.folder import FolderItem
    from py_aep.models.items.footage import FootageItem
    from py_aep.models.layers.layer import Layer
    from py_aep.models.renderqueue.render_queue_item import RenderQueueItem

SAMPLES_DIR = Path(__file__).parent.parent / "samples"


def ai_layer_opti_boxes(
    project: Project,
) -> dict[str, tuple[tuple[float, ...], int, int]]:
    """`{layer name: (artwork box, footage width, footage height)}`.

    Every AI/PDF single-layer footage item in `project`, read straight out of
    its `TEXT` `opti`: the artwork box is four signed big-endian 16.16 values
    at offset 0x10 and the layer name a NUL-terminated string at 0x44. Neither
    is reachable through ExtendScript, hence the raw read.
    """
    out: dict[str, tuple[tuple[float, ...], int, int]] = {}
    for item in project.items.values():
        source = getattr(item, "main_source", None)
        opti = getattr(source, "_opti", None)
        if opti is None:
            continue
        body = opti.tobytes()
        if len(body) < 0x250 or body[:4] != b"TEXT":
            continue
        box = tuple(v / 65536 for v in struct.unpack_from(">4i", body, 0x10))
        end = body.index(bytes([0]), 0x44)
        name = body[0x44:end].decode("utf-8")
        out[name] = (box, item.width, item.height)
    return out


@lru_cache(maxsize=None)
def _parse_app_cached(aep_file_path: str) -> Application:
    return _parse_aep(aep_file_path)


def parse_app(aep_file_path: str | os.PathLike[str]) -> Application:
    """Parse an AEP file and return the (cached) Application object.

    The result is shared across read-only tests; never mutate it.
    """
    return _parse_app_cached(os.fspath(aep_file_path))


def parse_project(aep_file_path: str | os.PathLike[str]) -> Project:
    """Parse an AEP file and return the (cached) Project object.

    The result is shared across read-only tests; never mutate it.
    """
    return parse_app(aep_file_path).project


def parse_app_fresh(aep_file_path: str | os.PathLike[str]) -> Application:
    """Parse an AEP file into a fresh (uncached) Application object.

    Use this in roundtrip/mutation tests so each test gets its own
    object to mutate without affecting any cached read-only instance.
    """
    return _parse_aep(os.fspath(aep_file_path))


def parse_project_fresh(aep_file_path: str | os.PathLike[str]) -> Project:
    """Parse an AEP file into a fresh (uncached) Project object.

    Use this in roundtrip/mutation tests so each test gets its own
    object to mutate without affecting any cached read-only instance.
    """
    return parse_app_fresh(aep_file_path).project


def project_bytes(project: Project) -> bytes:
    """Serialize `project` to `.aep` bytes in memory, as `save()` writes it."""
    buf = io.BytesIO()
    write_aep(buf, project._rifx, project._xmp)
    return buf.getvalue()


def custom_view_positions(item_chunks: list) -> list[list[float]]:
    """The stored Position of each Custom View layer of a composition."""
    positions = []
    for view in filter_by_list_type(chunks=item_chunks, list_type="CLay"):
        for group in recursive_find(view.chunks, list_type="tdgp"):
            for index, chunk in enumerate(group.chunks):
                if chunk.chunk_type == "tdmn" and chunk.value == "ADBE Position":
                    stream = group.chunks[index + 1]
                    cdat = recursive_find(stream.chunks, chunk_type="cdat")[0]
                    positions.append(cdat.values[:3])
    return positions


@lru_cache(maxsize=None)
def load_expected(samples_dir: Path, sample_name: str) -> dict:
    """Load the expected JSON for a sample."""
    json_path = samples_dir / f"{sample_name}.json"
    with open(json_path, encoding="utf-8") as f:
        return json.load(f)


def get_sample_files(samples_dir: Path) -> list[str]:
    """Get all .aep stems in a samples directory."""
    if not samples_dir.exists():
        return []
    return [f.stem for f in samples_dir.glob("*.aep")]


def get_first_layer(project: Project) -> Layer:
    """Get the first layer from the first composition that has layers."""
    assert len(project.compositions) >= 1
    for comp in project.compositions:
        if len(comp.layers) >= 1:
            return comp.layers[0]
    raise AssertionError("No composition with layers found")


def get_first_footage(project: Project) -> FootageItem | None:
    """Get the first footage item."""
    if project.footages:
        return project.footages[0]
    return None


# ---- Name-based lookup helpers for consolidated samples ----


def get_comp(project: Project, name: str) -> CompItem:
    """Get a composition by name from a project."""
    for comp in project.compositions:
        if comp.name == name:
            return comp
    raise ValueError(
        f"Composition '{name}' not found. "
        f"Available: {[c.name for c in project.compositions]}"
    )


def get_layer(project: Project, comp_name: str) -> Layer:
    """Get the first layer from a named composition."""
    comp = get_comp(project, comp_name)
    if not comp.layers:
        raise ValueError(f"Composition '{comp_name}' has no layers")
    return comp.layers[0]


def get_footage(project: Project, name: str) -> FootageItem:
    """Get a footage item by name."""
    for item in project.footages:
        if item.name == name:
            return item
    raise ValueError(
        f"Footage '{name}' not found. Available: {[f.name for f in project.footages]}"
    )


def assert_media_import_matches_ae(item: FootageItem, ae: FootageItem) -> None:
    """Compare a footage import parsed back from disk with AE's own import
    of the same media file (MXF, transport or program stream): every `sspc`
    field but the source stamp (it depends on the checkout) and source flag
    bit 22, the generic `opti` but its codec bytes (offsets 38-41, the
    importer's, which AE re-derives from the file on open and py_aep leaves
    zero as for every other movie format), the `mnfo` start timecode and
    drop-frame chunks, and the item's reported attributes."""
    mine, theirs = item.main_source._sspc, ae.main_source._sspc
    for f in fields(type(mine)):
        if f.name in ("chunk_type", "data", "synthetic", "_source_stamp"):
            continue
        value, expected = getattr(mine, f.name), getattr(theirs, f.name)
        if f.name == "_reserved_71":
            # Byte 0x72 bit 0x40 comes and goes between AE runs on the same
            # file (3 of ~130 batch-imported MPEG items; never when the same
            # files are imported again, cleared by a resave): import-time
            # state, not the media.
            value, expected = (bytes([v[0], v[1] & 0xBF]) for v in (value, expected))
        assert value == expected, f.name
    opti, ae_opti = item.main_source._opti.data, ae.main_source._opti.data
    assert len(opti) == len(ae_opti) == 58
    assert opti[:38] == ae_opti[:38]
    assert opti[42:] == ae_opti[42:]
    for chunk_type in ("strt", "drop"):
        chunks = [
            find_by_type(
                chunks=find_by_list_type(
                    chunks=source._pin.chunks, list_type="mnfo"
                ).chunks,
                chunk_type=chunk_type,
            ).tobytes()
            for source in (item.main_source, ae.main_source)
        ]
        assert chunks[0] == chunks[1], chunk_type
    assert (item.width, item.height) == (ae.width, ae.height)
    assert math.isclose(item.duration, ae.duration, rel_tol=1e-6)
    assert math.isclose(item.frame_rate, ae.frame_rate, rel_tol=1e-6)
    assert math.isclose(item.pixel_aspect, ae.pixel_aspect, rel_tol=1e-6)
    assert item.has_audio == ae.has_audio
    assert (
        item.main_source.field_separation_type == ae.main_source.field_separation_type
    )


def get_folder(project: Project, name: str) -> FolderItem:
    """Get a folder by name."""
    for folder in project.folders:
        if folder.name == name:
            return folder
    raise ValueError(
        f"Folder '{name}' not found. Available: {[f.name for f in project.folders]}"
    )


def get_rqi(project: Project, comp_name: str) -> RenderQueueItem:
    """Get a render queue item by its composition name."""
    for rqi in project.render_queue.items:
        if rqi.comp.name == comp_name:
            return rqi
    raise ValueError(f"RQI for comp '{comp_name}' not found")


# ---- First-item JSON helpers (for non-consolidated single-comp samples) ----


def get_comp_from_json(expected: dict) -> dict:
    """Extract first composition from expected JSON."""
    for item in expected.get("items", []):
        if item.get("typeName") == "Composition":
            return item
    return {}


def get_layer_from_json(expected: dict) -> dict:
    """Extract first layer from expected JSON."""
    for item in expected.get("items", []):
        if "layers" in item and len(item["layers"]) > 0:
            return item["layers"][0]
    return {}


# ---- Name-based JSON lookup helpers ----


def get_comp_from_json_by_name(expected: dict, name: str) -> dict:
    """Get a specific composition from JSON by name."""
    for item in expected.get("items", []):
        if item.get("typeName") == "Composition" and item.get("name") == name:
            return item
    return {}


def get_layer_from_json_by_comp(expected: dict, comp_name: str) -> dict:
    """Get first layer from a named composition in JSON."""
    comp = get_comp_from_json_by_name(expected, comp_name)
    if comp and "layers" in comp and comp["layers"]:
        return comp["layers"][0]
    return {}


def get_text_documents_from_json(expected: object) -> dict[str, dict]:
    """The `textDocument` of every uniquely named text layer in JSON."""
    found: dict[str, list[dict]] = {}

    def first_doc(value: object) -> dict | None:
        if isinstance(value, dict):
            if isinstance(value.get("textDocument"), dict):
                return value["textDocument"]
            children = list(value.values())
        elif isinstance(value, list):
            children = value
        else:
            return None
        for child in children:
            doc = first_doc(child)
            if doc is not None:
                return doc
        return None

    def walk(value: object) -> None:
        if isinstance(value, dict):
            if value.get("matchName") == "ADBE Text Layer":
                doc = first_doc(value)
                if doc is not None:
                    found.setdefault(value["name"], []).append(doc)
                return
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(expected)
    return {name: docs[0] for name, docs in found.items() if len(docs) == 1}


def get_footage_from_json_by_name(expected: dict, name: str) -> dict:
    """Get a specific footage item from JSON by name."""
    for item in expected.get("items", []):
        if item.get("typeName") == "Footage" and item.get("name") == name:
            return item
    return {}


def get_folder_from_json_by_name(expected: dict, name: str) -> dict:
    """Get a specific folder from JSON by name."""
    for item in expected.get("items", []):
        if item.get("typeName") == "Folder" and item.get("name") == name:
            return item
    return {}


def get_comp_marker_from_json_by_name(expected: dict, comp_name: str) -> dict:
    """Get first composition marker from a named composition in JSON."""
    comp = get_comp_from_json_by_name(expected, comp_name)
    markers = comp.get("markers", [])
    if isinstance(markers, list) and markers:
        return markers[0]
    return {}


def get_layer_marker_from_json_by_comp(expected: dict, comp_name: str) -> dict:
    """Get first layer marker value from a named composition in JSON."""
    comp = get_comp_from_json_by_name(expected, comp_name)
    if comp and "layers" in comp:
        for layer in comp["layers"]:
            for prop in layer.get("properties", []):
                if prop.get("matchName") == "ADBE Marker":
                    kfs = prop.get("keyframes", [])
                    if kfs:
                        return kfs[0].get("value", {})
    return {}
