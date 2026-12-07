"""Paint strokes: the properties After Effects lists for a stroke, its Path
and its Duration.

`samples/expressions/probe.aep` holds, on the 200 x 200 layer HP of comp H, a
Paint effect with one stroke added by script ("Brush 1"), which stores no
path and few properties. AE 2026 values throughout.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest
from helpers import SAMPLES_DIR, get_comp, parse_project_fresh

from py_aep import parse
from py_aep.binary.ldat_chunks import ShapePoint
from py_aep.binary.misc_chunks import ShphChunk
from py_aep.enums import PropertyType, PropertyValueType
from py_aep.models.properties.property import Property
from py_aep.models.properties.property_group import PropertyGroup
from py_aep.models.properties.shape import Shape

if TYPE_CHECKING:
    from pathlib import Path

    from py_aep.models.layers.layer import Layer

_PROBE = SAMPLES_DIR / "expressions" / "probe.aep"


def _stroke() -> PropertyGroup:
    layer = get_comp(parse_project_fresh(_PROBE), "H").layer(name="HP")
    return cast(
        "PropertyGroup",
        layer["ADBE Effect Parade"]["ADBE Paint"]["ADBE Paint Group"][0],
    )


def _names(group: PropertyGroup) -> list[tuple[str, str]]:
    return [(child.match_name, child.name) for child in group.properties]


def test_stroke_lists_what_after_effects_lists() -> None:
    stroke = _stroke()
    assert _names(stroke) == [
        ("ADBE Paint Transfer Mode", "Blending Mode"),
        ("ADBE Paint Duration", "Duration"),
        ("ADBE Paint Shape", "Path"),
        ("ADBE Paint Properties", "Stroke Options"),
        ("ADBE Paint Transform", "Transform"),
        ("ADBE Paint Nibbler Group", "Strokes"),
    ]
    assert [name for _, name in _names(stroke["ADBE Paint Properties"])] == [
        "Start",
        "End",
        "Color",
        "Diameter",
        "Angle",
        "Hardness",
        "Roundness",
        "Spacing",
        "Channels",
        "Opacity",
        "Flow",
        "Clone Source",
        "Clone Position",
        "Clone Time",
        "Clone Time Shift",
        "Clone Source Type",
    ]
    assert [name for _, name in _names(stroke["ADBE Paint Transform"])] == [
        "Anchor Point",
        "Position",
        "Scale",
        "Rotation",
    ]
    nibbler = stroke["ADBE Paint Nibbler Group"]
    assert nibbler.property_type == PropertyType.INDEXED_GROUP
    assert nibbler.elided
    assert stroke.can_set_enabled


def test_stroke_values_and_flags() -> None:
    stroke = _stroke()
    options = stroke["ADBE Paint Properties"]
    transform = stroke["ADBE Paint Transform"]
    assert stroke["ADBE Paint Duration"].value == [0.0, 0.0]
    assert options["ADBE Paint Color"].value == [1.0, 0.0, 0.0, 1.0]
    assert options["ADBE Paint Diameter"].value == 13.0
    assert options["ADBE Paint Tip Spacing"].value == 25.0
    assert transform["ADBE Paint Scale"].value == [100.0, 100.0]
    path = cast("Property", stroke["ADBE Paint Shape"])
    assert path.property_value_type == PropertyValueType.CUSTOM_VALUE
    assert path.is_spatial
    assert path.can_set_expression
    assert not stroke["ADBE Paint Transfer Mode"].can_set_expression
    assert not options["ADBE Paint Clone Position"].can_set_expression
    assert not options["ADBE Paint Clone Time Shift"].can_set_expression
    assert options["ADBE Paint Opacity"].can_set_expression
    # Clone Source names a layer, its own by default, so None reads modified.
    clone = cast("Property", options["ADBE Paint Clone Layer"])
    assert clone.property_value_type == PropertyValueType.LAYER_INDEX
    assert clone.value == 0
    assert clone.is_modified


def test_unstored_path_spans_the_middle_of_the_layer() -> None:
    path = cast("Shape", _stroke()["ADBE Paint Shape"].value)
    assert path.vertices == [[50.0, 50.0], [150.0, 150.0]]
    assert path.in_tangents == [[0.0, 0.0], [0.0, 0.0]]
    assert path.out_tangents == [[0.0, 0.0], [0.0, 0.0]]
    assert not path.closed


def test_duration_is_stored_in_seconds(tmp_path: Path) -> None:
    stroke = _stroke()
    duration = cast("Property", stroke["ADBE Paint Duration"])
    duration.value = [1.5, 2.25]
    out = tmp_path / "paint.aep"
    stroke._containing_layer.containing_comp._project.save(out)
    layer = get_comp(parse(out).project, "H").layer(name="HP")
    saved = layer["ADBE Effect Parade"]["ADBE Paint"]["ADBE Paint Group"][0][
        "ADBE Paint Duration"
    ]
    assert saved._cdat.values[:2] == [1.5, 2.25]
    assert saved.value == [1.5, 2.25]


class _Layer:
    """A layer of the size a stored path is read against."""

    width = 37
    height = 523


@pytest.mark.parametrize(
    ("x", "y", "want"),
    [
        (0.25, 0.25, [9.25, 130.75]),
        (0.1, 0.9, [3.75, 470.75]),
        (0.5, 0.0013, [18.5, 0.75]),
    ],
)
def test_stored_path_reads_on_the_quarter_pixel_grid(
    x: float, y: float, want: list[float]
) -> None:
    shph = ShphChunk()
    shph.top_left_x, shph.top_left_y = 0.0, 0.0
    shph.bottom_right_x, shph.bottom_right_y = 1.0, 1.0
    shph.open = True
    points = [ShapePoint(x=x, y=y), ShapePoint(x=x, y=y), ShapePoint(x=x, y=y)]
    layer = cast("Layer", _Layer())
    shape = Shape._from_binary(_shph=shph, _points=points, _layer=layer, _paint=True)
    assert shape.vertices == [want]
