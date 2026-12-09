"""Paint strokes: the properties After Effects lists for a stroke, its Path
and how its streams are stored.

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
from py_aep.models.properties.keyframe_ease import KeyframeEase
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


def _saved_path(stroke: PropertyGroup, tmp_path: Path) -> Property:
    out = tmp_path / "paint.aep"
    stroke._containing_layer.containing_comp._project.save(out)
    layer = get_comp(parse(out).project, "H").layer(name="HP")
    group = layer["ADBE Effect Parade"]["ADBE Paint"]["ADBE Paint Group"]
    return cast("Property", group[0]["ADBE Paint Shape"])


def _vertices(path: Property, time: float) -> list[list[float]]:
    return cast("Shape", path.value_at_time(time)).vertices


def test_path_value_is_saved(tmp_path: Path) -> None:
    stroke = _stroke()
    # A 300 x 120 layer, so a path divided by the wrong size reads wrong.
    stroke._containing_layer.source.replace_with_solid([0.5, 0.5, 0.5], None, 300, 120)
    stroke["ADBE Paint Shape"].value = Shape(
        [[10.0, 20.0], [30.0, 40.0], [60.0, 10.0]],
        in_tangents=[[0.0, 0.0], [-5.0, 0.0], [0.0, 0.0]],
        out_tangents=[[0.0, 0.0], [5.0, 0.0], [0.0, 0.0]],
        closed=False,
    )
    saved = _saved_path(stroke, tmp_path)
    shape = cast("Shape", saved.value)
    assert shape.vertices == [[10.0, 20.0], [30.0, 40.0], [60.0, 10.0]]
    assert shape.in_tangents == [[0.0, 0.0], [-5.0, 0.0], [0.0, 0.0]]
    assert shape.out_tangents == [[0.0, 0.0], [5.0, 0.0], [0.0, 0.0]]
    assert not shape.closed
    # The stream as AE writes it for a drawn stroke.
    tdb4 = saved._tdb4
    assert (
        tdb4._spatial_static_flags,
        tdb4._value_hint_type,
        tdb4._cvot_flags,
        tdb4._no_value_flags,
        tdb4._type_flags,
    ) == (0x07, 2, 0x07, 0x01, 0x08)
    assert tdb4.pixel_aspect == 2.5


def test_path_keys_are_saved(tmp_path: Path) -> None:
    stroke = _stroke()
    path = cast("Property", stroke["ADBE Paint Shape"])
    path.set_value_at_time(0.0, Shape([[10.0, 20.0], [30.0, 40.0]], closed=False))
    path.set_value_at_time(1.0, Shape([[110.0, 120.0], [130.0, 140.0]], closed=False))
    path.add_key(0.5)
    saved = _saved_path(stroke, tmp_path)
    assert [key.time for key in saved.keyframes] == [0.0, 0.5, 1.0]
    assert _vertices(saved, 0.0) == [[10.0, 20.0], [30.0, 40.0]]
    assert _vertices(saved, 0.5) == [[60.0, 70.0], [80.0, 90.0]]
    assert _vertices(saved, 1.0) == [[110.0, 120.0], [130.0, 140.0]]


def test_add_key_keys_the_unstored_path(tmp_path: Path) -> None:
    stroke = _stroke()
    stroke["ADBE Paint Shape"].add_key(0.0)
    saved = _saved_path(stroke, tmp_path)
    assert len(saved.keyframes) == 1
    assert _vertices(saved, 0.0) == [[50.0, 50.0], [150.0, 150.0]]


def test_path_takes_only_a_shape() -> None:
    with pytest.raises(TypeError, match="takes a Shape"):
        _stroke()["ADBE Paint Shape"].value = [1.0, 2.0]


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
    # Without these AE 2026 refuses the stream, "missing data in file".
    assert (saved._tdum.values, saved._tduM.values) == ([-32000.0], [32000.0])
    assert saved._tdb4._property_category == 0x09


class _Layer:
    """A layer of the size a stored path is read against."""

    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height


def _read_vertex(width: int, height: int, given: list[float]) -> list[float]:
    """The vertex read from `given`, stored on a layer of this size."""
    x, y = given[0] / width, given[1] / height
    shph = ShphChunk()
    shph.top_left_x, shph.top_left_y = 0.0, 0.0
    shph.bottom_right_x, shph.bottom_right_y = 1.0, 1.0
    shph.open = True
    points = [ShapePoint(x=x, y=y), ShapePoint(x=x, y=y), ShapePoint(x=x, y=y)]
    layer = cast("Layer", _Layer(width, height))
    shape = Shape._from_binary(_shph=shph, _points=points, _layer=layer, _paint=True)
    return shape.vertices[0]


@pytest.mark.parametrize(
    ("given", "want"),
    [
        ([0.0390625, 0.9609375], [0.0625, 0.9375]),
        ([100.1015625, 100.8984375], [100.125, 100.875]),
        ([333.0234375, 333.9765625], [333.0, 334.0]),
        ([3000.3671875, 3000.6328125], [3000.375, 3000.625]),
    ],
)
def test_stored_path_reads_on_the_sixteenth_pixel_grid(
    given: list[float], want: list[float]
) -> None:
    # What AE 2026 reports for these points written on a 37 x 523 layer.
    assert _read_vertex(37, 523, given) == want


@pytest.mark.parametrize(
    ("given", "want"),
    [
        ([10.03125, 20.03125], [10.0625, 20.0625]),
        ([10.09375, 20.09375], [10.125, 20.125]),
        ([0.03125, 0.09375], [0.0625, 0.125]),
        ([-10.03125, -20.09375], [-10.0625, -20.125]),
        ([-0.03125, -0.09375], [-0.0625, -0.125]),
        ([100.15625, 50.21875], [100.1875, 50.25]),
    ],
)
def test_stored_path_rounds_a_half_away_from_zero(
    given: list[float], want: list[float]
) -> None:
    # What AE 2026 reports for these points, stored exact on a 256 x 128 layer.
    assert _read_vertex(256, 128, given) == want


_OPTIONS = "ADBE Paint Properties"
_TRANSFORM = "ADBE Paint Transform"

# The `tdb4` fields AE 2026 writes for each kind of stroke stream, flags,
# 0x06, value hint, its flag, interpolations, type, category and key flags.
_SLIDER = (1, 0, 0xFFFF, 0xFF, 0xFF, 4, 8, 0)
_ANGLE = (1, 0, 2, 0xFF, 0xFF, 8, 9, 0)
_SCALE = (1, 0, 0xFFFF, 0xFF, 0xFF, 8, 9, 0)
_COLOR = (7, 0, 2, 0xFF, 0xFF, 1, 1, 1)
_POINT = (15, 3, 0xFFFF, 0xFF, 0xFF, 8, 9, 1)
_POPUP = (1, 0, 2, 0, 0, 4, 4, 0)
_DURATION = (1, 0, 0xFFFF, 0, 0, 8, 9, 0)


def _small_stroke() -> PropertyGroup:
    """The stroke, its layer made 300 x 120 in the 500 x 500 comp."""
    stroke = _stroke()
    stroke._containing_layer.source.replace_with_solid([0.5, 0.5, 0.5], None, 300, 120)
    return stroke


def _stream(stroke: PropertyGroup, group: str, match_name: str) -> Property:
    owner = stroke[group] if group else stroke
    return cast("Property", owner[match_name])


def _saved(
    stroke: PropertyGroup, tmp_path: Path, group: str, match_name: str
) -> Property:
    out = tmp_path / "stream.aep"
    stroke._containing_layer.containing_comp._project.save(out)
    layer = get_comp(parse(out).project, "H").layer(name="HP")
    saved = layer["ADBE Effect Parade"]["ADBE Paint"]["ADBE Paint Group"][0]
    return _stream(cast("PropertyGroup", saved), group, match_name)


def _fields(prop: Property) -> tuple[int, ...]:
    t = prop._tdb4
    return (
        t._spatial_static_flags,
        t._pad2a,
        t._value_hint_type,
        t._value_hint_flag,
        t._cvot_flags,
        t._type_flags,
        t._property_category,
        t._spatial_marker,
    )


@pytest.mark.parametrize(
    ("group", "match_name", "value", "fields", "hidden"),
    [
        ("", "ADBE Paint Transfer Mode", 2, _POPUP, True),
        ("", "ADBE Paint Duration", [0.0, 4.0], _DURATION, True),
        (_OPTIONS, "ADBE Paint Begin", 10.0, _SLIDER, False),
        (_OPTIONS, "ADBE Paint Color", [0.0, 1.0, 0.0, 1.0], _COLOR, False),
        (_OPTIONS, "ADBE Paint Diameter", 20.0, _SLIDER, False),
        (_OPTIONS, "ADBE Paint Angle", 30.0, _ANGLE, False),
        (_OPTIONS, "ADBE Paint Target Channels", 2, _POPUP, False),
        (_OPTIONS, "ADBE Paint Clone Position", [30.0, 40.0], _POINT, True),
        (_OPTIONS, "ADBE Paint Clone Time", 0.5, _SLIDER, True),
        (_OPTIONS, "ADBE Paint Clone Time Shift", 0.25, _SLIDER, True),
        (_OPTIONS, "ADBE Paint Clone Source Type", 2, _POPUP, True),
        (_TRANSFORM, "ADBE Paint Anchor Point", [5.0, 7.0], _POINT, False),
        (_TRANSFORM, "ADBE Paint Position", [10.0, 20.0], _POINT, False),
        (_TRANSFORM, "ADBE Paint Scale", [50.0, 60.0], _SCALE, False),
        (_TRANSFORM, "ADBE Paint Rotation", 45.0, _ANGLE, False),
    ],
)
def test_stream_is_saved_as_after_effects_writes_it(
    tmp_path: Path,
    group: str,
    match_name: str,
    value: float | list[float],
    fields: tuple[int, ...],
    hidden: bool,
) -> None:
    stroke = _small_stroke()
    _stream(stroke, group, match_name).value = value
    saved = _saved(stroke, tmp_path, group, match_name)
    assert saved.value == pytest.approx(value)
    assert _fields(saved) == fields
    # AE 2026 refuses a script write on a stream stored hidden.
    assert saved._tdsb.hidden == hidden


@pytest.mark.parametrize(
    ("group", "match_name", "first", "last", "fields"),
    [
        (_OPTIONS, "ADBE Paint Begin", 10.0, 40.0, _SLIDER),
        (
            _OPTIONS,
            "ADBE Paint Color",
            [0.0, 1.0, 0.0, 1.0],
            [0.0, 0.0, 1.0, 1.0],
            _COLOR,
        ),
        (_OPTIONS, "ADBE Paint Angle", 0.0, 45.0, _ANGLE),
        (_OPTIONS, "ADBE Paint Clone Position", [30.0, 40.0], [60.0, 80.0], _POINT),
        (_TRANSFORM, "ADBE Paint Position", [10.0, 20.0], [50.0, 60.0], _POINT),
        (_TRANSFORM, "ADBE Paint Scale", [50.0, 60.0], [100.0, 120.0], _SCALE),
    ],
)
def test_keyed_stream_keeps_its_fields(
    tmp_path: Path,
    group: str,
    match_name: str,
    first: float | list[float],
    last: float | list[float],
    fields: tuple[int, ...],
) -> None:
    stroke = _small_stroke()
    prop = _stream(stroke, group, match_name)
    prop.set_value_at_time(0.0, first)
    prop.set_value_at_time(1.0, last)
    saved = _saved(stroke, tmp_path, group, match_name)
    assert saved.value_at_time(0.0) == pytest.approx(first)
    assert saved.value_at_time(1.0) == pytest.approx(last)
    # The static bit and the key flags are cleared, nothing else.
    assert _fields(saved) == (fields[0] & ~1, *fields[1:7], 0)
    assert saved._tdb4.animated


def test_points_are_stored_as_fractions_of_the_layer(tmp_path: Path) -> None:
    stroke = _small_stroke()
    _stream(stroke, _TRANSFORM, "ADBE Paint Anchor Point").value = [5.0, 7.0]
    position = _stream(stroke, _TRANSFORM, "ADBE Paint Position")
    position.set_value_at_time(0.0, [10.0, 20.0])
    position.set_value_at_time(1.0, [50.0, 60.0])
    anchor = _saved(stroke, tmp_path, _TRANSFORM, "ADBE Paint Anchor Point")
    assert anchor._cdat.values[:2] == [5.0 / 300.0, 7.0 / 120.0]
    saved = _stream(anchor.parent_property, "", "ADBE Paint Position")
    _, ldat = saved._ensure_animated()
    assert ldat.items[0].kf_data.value == [10.0 / 300.0, 20.0 / 120.0]
    assert ldat.items[1].kf_data.value == [50.0 / 300.0, 60.0 / 120.0]
    # AE 2026 keeps these on a paint point it keys from a script.
    assert saved._tdb4.pixel_aspect == 1.0
    assert saved._tdb4._arc_accuracy == 1e-4


def test_points_on_an_adjustment_layer_are_fractions_of_the_comp(
    tmp_path: Path,
) -> None:
    stroke = _small_stroke()
    stroke._containing_layer.adjustment_layer = True
    _stream(stroke, _TRANSFORM, "ADBE Paint Position").value = [10.0, 20.0]
    saved = _saved(stroke, tmp_path, _TRANSFORM, "ADBE Paint Position")
    assert saved._cdat.values[:2] == [0.02, 0.04]
    assert saved.value == pytest.approx([10.0, 20.0])


def test_path_on_an_adjustment_layer_is_stored_against_the_layer(
    tmp_path: Path,
) -> None:
    stroke = _small_stroke()
    stroke._containing_layer.adjustment_layer = True
    path = cast("Property", stroke["ADBE Paint Shape"])
    assert cast("Shape", path.value).vertices == [[75.0, 30.0], [225.0, 90.0]]
    path.value = Shape([[10.0, 20.0], [30.0, 40.0], [200.0, 100.0]], closed=False)
    saved = cast("Shape", _saved(stroke, tmp_path, "", "ADBE Paint Shape").value)
    assert saved.vertices == [[10.0, 20.0], [30.0, 40.0], [200.0, 100.0]]


def test_clone_position_is_a_fraction_of_the_clone_source(tmp_path: Path) -> None:
    stroke = _small_stroke()
    comp = stroke._containing_layer.containing_comp
    source = comp.layer(name="HEP")
    assert (source.width, source.height) == (400, 200)
    clone = _stream(stroke, _OPTIONS, "ADBE Paint Clone Position")
    # No Clone Source yet, so the painted layer.
    clone.value = [30.0, 40.0]
    assert clone._cdat.values[:2] == [30.0 / 300.0, 40.0 / 120.0]
    # A new Clone Source keeps the fraction, as on AE 2026.
    layer = _stream(stroke, _OPTIONS, "ADBE Paint Clone Layer")
    layer.value = comp.layers.index(source) + 1
    assert clone.value == pytest.approx([40.0, 200.0 / 3.0])
    clone.value = [30.0, 40.0]
    saved = _saved(stroke, tmp_path, _OPTIONS, "ADBE Paint Clone Position")
    assert saved._cdat.values[:2] == [0.075, 0.2]
    assert saved.value == pytest.approx([30.0, 40.0])


def test_keying_restores_the_fields_of_a_stream_stored_without_them(
    tmp_path: Path,
) -> None:
    stroke = _small_stroke()
    position = _stream(stroke, _TRANSFORM, "ADBE Paint Position")
    position.value = [10.0, 20.0]
    t = position._tdb4
    t._spatial_static_flags = 9
    t._pad2a = t._value_hint_type = t._value_hint_flag = 0
    t._cvot_flags = 2
    t._property_category = t._spatial_marker = 0
    position.set_value_at_time(0.0, [10.0, 20.0])
    position.set_value_at_time(1.0, [50.0, 60.0])
    saved = _saved(stroke, tmp_path, _TRANSFORM, "ADBE Paint Position")
    assert _fields(saved) == (14, *_POINT[1:7], 0)


def test_eased_point_plays_as_in_after_effects(tmp_path: Path) -> None:
    stroke = _small_stroke()
    position = _stream(stroke, _TRANSFORM, "ADBE Paint Position")
    position.set_value_at_time(0.0, [10.0, 20.0])
    position.set_value_at_time(1.0, [50.0, 60.0])
    first, last = position.keyframes
    first.out_spatial_tangent = [30.0, 0.0]
    last.in_spatial_tangent = [0.0, -25.0]
    first.in_temporal_ease = [KeyframeEase(0.0, 20.0)]
    first.out_temporal_ease = [KeyframeEase(30.0, 40.0)]
    last.in_temporal_ease = [KeyframeEase(10.0, 60.0)]
    last.out_temporal_ease = [KeyframeEase(0.0, 20.0)]
    saved = _saved(stroke, tmp_path, _TRANSFORM, "ADBE Paint Position")
    # What AE 2026 reads from the same keys set by a script.
    assert saved.value_at_time(0.1) == pytest.approx(
        [19.0031804451249, 20.5149408966591], abs=1e-9
    )
    assert saved.value_at_time(0.5) == pytest.approx(
        [48.1816747276976, 43.9761225077814], abs=1e-9
    )
    assert saved.value_at_time(0.9) == pytest.approx(
        [49.9908283275348, 58.7015701474496], abs=1e-9
    )
    ease = saved.keyframes[0].out_temporal_ease[0]
    assert (ease.speed, ease.influence) == pytest.approx((30.0, 40.0))
    assert saved.keyframes[1].in_spatial_tangent == pytest.approx([0.0, -25.0])


def test_diameter_and_scale_bounds(tmp_path: Path) -> None:
    stroke = _small_stroke()
    _stream(stroke, _OPTIONS, "ADBE Paint Diameter").value = 20.0
    _stream(stroke, _TRANSFORM, "ADBE Paint Scale").value = [50.0, 60.0]
    diameter = _saved(stroke, tmp_path, _OPTIONS, "ADBE Paint Diameter")
    # AE 2026 stores 200 and reports 2500.
    assert (diameter._tdum.values, diameter._tduM.values) == ([1.0], [200.0])
    assert (diameter.min_value, diameter.max_value) == (1, 2500)
    saved_stroke = cast("PropertyGroup", diameter.parent_property.parent_property)
    scale = _stream(saved_stroke, _TRANSFORM, "ADBE Paint Scale")
    assert (scale._tdum.values, scale._tduM.values) == ([-32000.0], [32000.0])
    assert not scale.has_min
    assert not scale.has_max
