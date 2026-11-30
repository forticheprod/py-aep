"""regressions: write-path findings of the v14 API fuzz campaign.

Every expectation here was measured against After Effects 2026
"""

from __future__ import annotations

import random
from typing import TYPE_CHECKING

import pytest
from helpers import parse_app_fresh

import py_aep
from py_aep.enums import ParagraphJustification, PropertyValueType
from py_aep.models.properties.shape import Shape
from py_aep.models.text.ranges import _para_run_spans
from py_aep.resolvers.roto_bezier import THIRD

if TYPE_CHECKING:
    from pathlib import Path

    from py_aep.models.layers.layer import Layer
    from py_aep.models.properties.property import Property
    from py_aep.models.text.text_document import TextDocument


def _reload(app: py_aep.Application, tmp_path: Path) -> py_aep.Application:
    out = tmp_path / "out.aep"
    app.project.save(out)
    return parse_app_fresh(out)


def _bounds(prop: Property) -> tuple[float | None, float | None]:
    low = prop._tdum.values[0] if prop._tdum is not None else None
    high = prop._tduM.values[0] if prop._tduM is not None else None
    return low, high


def _text_on_path(comp: py_aep.CompItem) -> Layer:
    layer = comp.add_text("abc")
    layer.masks.add_property("ADBE Mask Atom")
    layer["ADBE Text Properties"]["ADBE Text Path Options"]["ADBE Text Path"].value = 1
    return layer


def _stroke(comp: py_aep.CompItem) -> Layer:
    layer = comp.add_shape()
    contents = layer["ADBE Root Vectors Group"].add_property("ADBE Vector Group")[
        "ADBE Vectors Group"
    ]
    contents.add_property("ADBE Vector Graphic - Stroke")
    return layer


def _new_comp() -> tuple[py_aep.Application, py_aep.CompItem]:
    app = py_aep.new()
    comp = app.project.root_folder.add_comp("c", 640, 360, 1.0, 10.0, 24.0)
    return app, comp


class TestBoundChunks:
    """A stream py materializes gets the `tdum`/`tduM` AE writes for it: AE
    refuses a First/Last Margin or a dash Offset without them, and writes
    the stream's own min/max, its UI slider hints, or none for an angle."""

    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            (("ADBE Text Path Options", "ADBE Text First Margin"), (-32000.0, 32000.0)),
            (("ADBE Text Path Options", "ADBE Text Last Margin"), (-32000.0, 32000.0)),
        ],
    )
    def test_text_margins(
        self, tmp_path: Path, path: tuple[str, str], expected: tuple[float, float]
    ) -> None:
        app, comp = _new_comp()
        _text_on_path(comp)["ADBE Text Properties"][path[0]][path[1]].value = 12.0
        layer = _reload(app, tmp_path).project.compositions[0].layers[0]
        prop = layer["ADBE Text Properties"][path[0]][path[1]]
        assert _bounds(prop) == expected
        assert (prop.min_value, prop.max_value) == (None, None)

    @pytest.mark.parametrize(
        ("match_name", "expected", "read"),
        [
            ("ADBE Vector Stroke Offset", (0.0, 100.0), (None, None)),
            ("ADBE Vector Stroke Dash 1", (0.0, 100.0), (0, None)),
            ("ADBE Vector Stroke Gap 1", (0.0, 100.0), (0, None)),
        ],
    )
    def test_stroke_dashes(
        self,
        tmp_path: Path,
        match_name: str,
        expected: tuple[float, float],
        read: tuple[float | None, float | None],
    ) -> None:
        app, comp = _new_comp()
        stroke = _stroke(comp)["ADBE Root Vectors Group"][0]["ADBE Vectors Group"][
            "ADBE Vector Graphic - Stroke"
        ]
        stroke["ADBE Vector Stroke Dashes"][match_name].set_value_at_time(1.0, 5.0)
        layer = _reload(app, tmp_path).project.compositions[0].layers[0]
        prop = layer["ADBE Root Vectors Group"][0]["ADBE Vectors Group"][
            "ADBE Vector Graphic - Stroke"
        ]["ADBE Vector Stroke Dashes"][match_name]
        assert _bounds(prop) == expected
        assert (prop.min_value, prop.max_value) == read

    def test_layer_streams(self, tmp_path: Path) -> None:
        app, comp = _new_comp()
        solid = comp.add_solid([0.5, 0.5, 0.5], "s", 100, 100)
        solid["ADBE Transform Group"]["ADBE Opacity"].value = 50.0
        camera = comp.add_camera()
        camera["ADBE Camera Options Group"]["ADBE Camera Blur Level"].value = 50.0
        comp2 = _reload(app, tmp_path).project.compositions[0]
        opacity = comp2.layers[1]["ADBE Transform Group"]["ADBE Opacity"]
        assert _bounds(opacity) == (0.0, 100.0)
        blur = comp2.layers[0]["ADBE Camera Options Group"]["ADBE Camera Blur Level"]
        assert _bounds(blur) == (0.0, 0.0)
        assert (blur.min_value, blur.max_value) == (0, None)

    @pytest.mark.parametrize(
        ("match_name", "expected"),
        [
            ("ADBE Text Rotation", (None, None)),
            ("ADBE Text Fill Hue", (None, None)),
            ("ADBE Text Tracking Amount", (-32000.0, 32000.0)),
            ("ADBE Text Line Spacing", (-32000.0, 32000.0)),
            ("ADBE Text Opacity", (0.0, 100.0)),
        ],
    )
    def test_text_animator(
        self,
        tmp_path: Path,
        match_name: str,
        expected: tuple[float | None, float | None],
    ) -> None:
        app, comp = _new_comp()
        layer = comp.add_text("abc")
        animator = layer["ADBE Text Properties"]["ADBE Text Animators"].add_property(
            "ADBE Text Animator"
        )
        prop = animator["ADBE Text Animator Properties"].add_property(match_name)
        prop.set_value_at_time(1.0, prop.value)
        layer2 = _reload(app, tmp_path).project.compositions[0].layers[0]
        prop2 = layer2["ADBE Text Properties"]["ADBE Text Animators"][0][
            "ADBE Text Animator Properties"
        ][match_name]
        assert _bounds(prop2) == expected
        if match_name != "ADBE Text Opacity":
            assert (prop2.min_value, prop2.max_value) == (None, None)


class TestMoveToLastSlot:
    """Moving a child to the last slot wrote it after the group's end
    marker, and AE dropped it from the file."""

    def test_effect_stays_before_group_end(self, tmp_path: Path) -> None:
        app, comp = _new_comp()
        solid = comp.add_solid([0.5, 0.5, 0.5], "s", 100, 100)
        for match_name in ("ADBE Noise HLS2", "ADBE Fill", "ADBE Tint"):
            solid.effects.add_property(match_name)
        solid.effects[0].move_to(2)
        tdgp = solid.effects._tdgp
        assert tdgp.chunks[-1].value == "ADBE Group End"
        names = [e.match_name for e in solid.effects]
        assert names == ["ADBE Fill", "ADBE Tint", "ADBE Noise HLS2"]
        reloaded = _reload(app, tmp_path).project.compositions[0].layers[0]
        assert [e.match_name for e in reloaded.effects] == names

    def test_mask_stays_before_group_end(self) -> None:
        _, comp = _new_comp()
        solid = comp.add_solid([0.5, 0.5, 0.5], "s", 100, 100)
        for _ in range(3):
            solid.masks.add_property("ADBE Mask Atom")
        solid.masks[0].move_to(2)
        assert solid.masks._tdgp.chunks[-1].value == "ADBE Group End"


def test_paint_strokes_group_name() -> None:
    """An effect group whose definition holds no name reads AE's name for
    it: Paint's Strokes read `''`."""
    _, comp = _new_comp()
    solid = comp.add_solid([0.5, 0.5, 0.5], "s", 100, 100)
    paint = solid.effects.add_property("ADBE Paint")
    assert paint["ADBE Paint Group"].name == "Strokes"


class TestValueWrites:
    def test_none_is_refused(self) -> None:
        _, comp = _new_comp()
        solid = comp.add_solid([0.5, 0.5, 0.5], "s", 100, 100)
        mask = solid.masks.add_property("ADBE Mask Atom")
        for prop in (
            solid["ADBE Transform Group"]["ADBE Opacity"],
            mask["ADBE Mask Shape"],
        ):
            with pytest.raises(TypeError):
                prop.value = None

    @pytest.mark.parametrize(
        ("written", "reported"),
        [(116.5, 117.0), (0.5, 1.0), (2.5, 3.0), (0.4, 0.0)],
    )
    def test_integer_slider_reads_rounded(
        self, tmp_path: Path, written: float, reported: float
    ) -> None:
        app, comp = _new_comp()
        solid = comp.add_solid([0.5, 0.5, 0.5], "s", 100, 100)
        radius = solid.effects.add_property("ADBE Median")["ADBE Median-0001"]
        radius.set_value_at_time(0.0, written)
        radius.set_value_at_time(1.0, written)
        assert radius.keyframes[0].value == reported
        assert radius.value_at_time(0.5) == reported
        reloaded = _reload(app, tmp_path).project.compositions[0].layers[0]
        assert reloaded.effects[0]["ADBE Median-0001"].value_at_time(0.5) == reported

    def test_colour_reads_float32_at_once(self) -> None:
        _, comp = _new_comp()
        light = comp.add_light()
        color = light["ADBE Light Options Group"]["ADBE Light Color"]
        color.value = [0.123456789, 0.5, 0.987654321, 1.0]
        assert color.value == [0.12345679104328156, 0.5, 0.9876543283462524, 1.0]

    def test_int_write_reads_float(self) -> None:
        _, comp = _new_comp()
        solid = comp.add_solid([0.5, 0.5, 0.5], "s", 100, 100)
        slider = solid.effects.add_property("ADBE Slider Control")[0]
        slider.value = 150
        assert type(slider.value) is float

    def test_orientation_wraps(self, tmp_path: Path) -> None:
        app, comp = _new_comp()
        solid = comp.add_solid([0.5, 0.5, 0.5], "s", 100, 100)
        solid.three_d_layer = True
        orientation = solid["ADBE Transform Group"]["ADBE Orientation"]
        orientation.value = [1e6, -30.0, 725.0]
        assert orientation.value == [280.0, 330.0, 5.0]
        solid2 = comp.add_solid([0.5, 0.5, 0.5], "t", 100, 100)
        solid2.three_d_layer = True
        keyed = solid2["ADBE Transform Group"]["ADBE Orientation"]
        keyed.set_value_at_time(1.0, [1e6, -30.0, 725.0])
        assert keyed.keyframes[0].value == [280.0, 330.0, 5.0]
        layers = _reload(app, tmp_path).project.compositions[0].layers
        static = layers[1]["ADBE Transform Group"]["ADBE Orientation"]
        assert static.value == [280.0, 330.0, 5.0]
        # AE reads a static Orientation from its otda, not the cdat beside it.
        assert static._kf_value_container.chunks[0].values == [280.0, 330.0, 5.0]

    def test_written_path_on_the_grid(self) -> None:
        """AE snaps each vertex and handle point of a path it is given to
        1 / 65536 px, half away from zero, before it stores it."""
        _, comp = _new_comp()
        solid = comp.add_solid([1, 0, 0], "probe", 200, 100)
        mask_path = solid.masks.add_property("ADBE Mask Atom")["ADBE Mask Shape"]
        mask_path.value = Shape(
            vertices=[
                [10.123456789, 20.987654321],
                [150.000001, 20.5],
                [150.3, 80.7777777],
            ],
            in_tangents=[[0.3333333, 0], [0, 0], [-1.23456789, 2.5]],
            out_tangents=[[0, 0]] * 3,
        )
        # What AE 2026 reports for the same setValue.
        assert mask_path.value.vertices == [
            [10.123458862304688, 20.987655639648438],
            [150.0, 20.5],
            [150.30001831054688, 80.77777099609375],
        ]
        assert mask_path.value.in_tangents[0] == [0.33332824707031250, 0.0]
        tie = 2.0**-17
        mask_path.value = Shape(
            vertices=[[10.0 + tie, -tie], [100.0, 0.0], [100.0, 50.0]]
        )
        assert mask_path.value.vertices[0] == [10.0 + 2 * tie, -2 * tie]


class TestTextPathOptions:
    """AE refuses the text path options while the layer has no path, and
    drops them back to their defaults once the path is gone."""

    def test_refused_without_a_path(self) -> None:
        _, comp = _new_comp()
        options = comp.add_text("abc")["ADBE Text Properties"]["ADBE Text Path Options"]
        margin = options["ADBE Text First Margin"]
        assert not margin.can_set_expression
        with pytest.raises(ValueError, match="hidden"):
            margin.value = 10.0
        with pytest.raises(ValueError, match="hidden"):
            options["ADBE Text Reverse Path"].set_value_at_time(1.0, 1)

    def test_allowed_with_a_path(self) -> None:
        _, comp = _new_comp()
        options = _text_on_path(comp)["ADBE Text Properties"]["ADBE Text Path Options"]
        margin = options["ADBE Text First Margin"]
        assert margin.can_set_expression
        margin.expression = "time"
        margin.value = 10.0

    @pytest.mark.parametrize("how", ["path_none", "remove_mask"])
    def test_reset_when_the_path_goes(self, tmp_path: Path, how: str) -> None:
        app, comp = _new_comp()
        layer = _text_on_path(comp)
        options = layer["ADBE Text Properties"]["ADBE Text Path Options"]
        options["ADBE Text First Margin"].set_value_at_time(1.0, 10.0)
        options["ADBE Text Reverse Path"].value = 1
        if how == "path_none":
            options["ADBE Text Path"].value = 0
        else:
            layer.masks[0].remove()
        margin = options["ADBE Text First Margin"]
        assert not margin.keyframes
        assert margin.value == 0
        assert options["ADBE Text Reverse Path"].value == 0
        reloaded = _reload(app, tmp_path).project.compositions[0].layers[0]
        options2 = reloaded["ADBE Text Properties"]["ADBE Text Path Options"]
        for match_name in ("ADBE Text First Margin", "ADBE Text Reverse Path"):
            assert options2[match_name]._tdsb.synthetic


class TestRemoveReferencedLayer:
    """Removing a layer an effect param names left the param on the dead
    layer and AE refused the file. AE resets it to its default: the layer
    the effect is on (Set Matte) or none (3D Glasses)."""

    def test_params_reset_to_default(self, tmp_path: Path) -> None:
        app, comp = _new_comp()
        target = comp.add_solid([0.5, 0.5, 0.5], "target", 100, 100)
        owner = comp.add_solid([0.5, 0.5, 0.5], "owner", 100, 100)
        params = {}
        for match_name in ("ADBE Set Matte3", "ADBE 3D Glasses2"):
            effect = owner.effects.add_property(match_name)
            param = next(
                p
                for p in effect
                if p.property_value_type == PropertyValueType.LAYER_INDEX
            )
            param.value = comp.layers.index(target) + 1
            params[match_name] = param
        target.remove()
        assert params["ADBE Set Matte3"].value == comp.layers.index(owner) + 1
        assert params["ADBE 3D Glasses2"].value == 0

        comp2 = _reload(app, tmp_path).project.compositions[0]
        owner2 = comp2.layers[0]
        tdpis = [
            next(
                p
                for p in effect
                if p.property_value_type == PropertyValueType.LAYER_INDEX
            )._tdpi.value
            for effect in owner2.effects
        ]
        assert tdpis == [owner2.id, 0]


def _orientation(comp: py_aep.CompItem, name: str) -> Property:
    solid = comp.add_solid([0.5, 0.5, 0.5], name, 100, 100)
    solid.three_d_layer = True
    return solid["ADBE Transform Group"]["ADBE Orientation"]


class TestOrientationRead:
    """AE 2026 reads a static Orientation from its `otda` and wraps what it
    reads into [0, 360), the stored angles staying as they are."""

    def test_stored_angle_outside_the_range_round_trips(self, tmp_path: Path) -> None:
        app, comp = _new_comp()
        static = _orientation(comp, "static")
        static.value = [40.0, 0.0, 0.0]
        static._cdat.values = [400.0, 0.0, 0.0]
        static._kf_value_container.chunks[0].values = [400.0, 0.0, 0.0]
        keyed = _orientation(comp, "keyed")
        keyed.set_value_at_time(0.0, [40.0, 0.0, 0.0])
        keyed.set_value_at_time(1.0, [50.0, 0.0, 0.0])
        keyed._kf_value_container.chunks[0].values = [400.0, 0.0, 0.0]
        first = tmp_path / "first.aep"
        app.project.save(first)
        reloaded = parse_app_fresh(first)
        layers = reloaded.project.compositions[0].layers
        assert layers[1]["ADBE Transform Group"]["ADBE Orientation"].value == [
            40.0,
            0.0,
            0.0,
        ]
        keys = layers[0]["ADBE Transform Group"]["ADBE Orientation"].keyframes
        assert keys[0].value == [40.0, 0.0, 0.0]
        second = tmp_path / "second.aep"
        reloaded.project.save(second)
        assert second.read_bytes() == first.read_bytes()

    def test_static_value_comes_from_the_otda(self, tmp_path: Path) -> None:
        app, comp = _new_comp()
        orientation = _orientation(comp, "s")
        orientation.value = [5.0, 5.0, 5.0]
        orientation._cdat.values = [10.0, 20.0, 30.0]
        orientation._kf_value_container.chunks[0].values = [0.0, 0.0, 0.0]
        layer = _reload(app, tmp_path).project.compositions[0].layers[0]
        assert layer["ADBE Transform Group"]["ADBE Orientation"].value == [
            0.0,
            0.0,
            0.0,
        ]

    @pytest.mark.parametrize("bad", [[float("inf"), 0.0, 0.0], ["a", 0.0, 0.0]])
    def test_bad_angles_are_refused_before_wrapping(self, bad: list) -> None:
        _, comp = _new_comp()
        orientation = _orientation(comp, "s")
        with pytest.raises((TypeError, ValueError)) as static_error:
            orientation.value = bad
        assert "nan" not in str(static_error.value)
        assert "'<='" not in str(static_error.value)
        with pytest.raises((TypeError, ValueError)):
            orientation.set_value_at_time(1.0, bad)
        assert not orientation.keyframes


class TestShapeGeometry:
    """A Shape keeps the coordinates it was given, and a stored path edited
    in place lands on AE's 1 / 65536 px grid like one given to setValue."""

    def test_caller_lists_are_copied(self) -> None:
        _, comp = _new_comp()
        solid = comp.add_solid([0.5, 0.5, 0.5], "s", 200, 100)
        path = solid.masks.add_property("ADBE Mask Atom")["ADBE Mask Shape"]
        first = [100.0, 100.0]
        shape = Shape([first, [150.0, 100.0], [150.0, 150.0]])
        first[1] = 200.0
        assert shape.vertices[0] == [100.0, 100.0]
        path.value = shape
        assert path.value.vertices[0] == [100.0, 100.0]

    def test_refused_write_keeps_the_shape(self) -> None:
        _, comp = _new_comp()
        solid = comp.add_solid([0.5, 0.5, 0.5], "s", 200, 100)
        path = solid.masks.add_property("ADBE Mask Atom")["ADBE Mask Shape"]
        shape = Shape(
            [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0]],
            out_tangents=[[3e38, 0.0], [0.0, 0.0], [0.0, 0.0]],
        )
        with pytest.raises(ValueError):
            shape.vertices = [[3e38, 0.0], [10.0, 0.0], [10.0, 10.0]]
        assert shape.vertices[0] == [0.0, 0.0]
        path.value = shape

    def test_new_shape_reads_back_as_given(self) -> None:
        rng = random.Random(0)
        coords: list[list[list[float]]] = [[], [], []]
        for pairs in coords:
            for _ in range(50):
                pairs.append(
                    [rng.uniform(-1000.0, 1000.0), rng.uniform(-1000.0, 1000.0)]
                )
        shape = Shape(coords[0], coords[1], coords[2])
        assert shape.vertices == coords[0]
        assert shape.in_tangents == coords[1]
        assert shape.out_tangents == coords[2]

    def test_in_place_edit_is_snapped(self) -> None:
        _, comp = _new_comp()
        solid = comp.add_solid([0.5, 0.5, 0.5], "s", 200, 100)
        in_place = solid.masks.add_property("ADBE Mask Atom")["ADBE Mask Shape"]
        assigned = solid.masks.add_property("ADBE Mask Atom")["ADBE Mask Shape"]
        tie = 2.0**-17
        vertices = [[10.0 + tie, -tie], [100.0, 0.0], [100.0, 50.0]]
        in_place.value = Shape([[0.0, 0.0], [90.0, 0.0], [90.0, 50.0]])
        in_place.value.vertices = vertices
        assigned.value = Shape(vertices)
        assert in_place.value.vertices[0] == [10.0 + 2 * tie, -2 * tie]
        assert in_place.value._stored_geometry() == assigned.value._stored_geometry()


def _paragraph_keys(doc: TextDocument) -> list:
    return [style.get("0") for _, _, style in _para_run_spans(doc)]


def _two_paragraphs(comp: py_aep.CompItem) -> Property:
    prop = comp.add_text("x\ny")["ADBE Text Properties"]["ADBE Text Document"]
    doc = prop.value
    doc.justification = ParagraphJustification.LEFT_JUSTIFY
    doc.paragraph_range(
        1
    ).character_range().justification = ParagraphJustification.RIGHT_JUSTIFY
    return prop


class TestJustification:
    """AE 2026 stores center-aligned paragraphs for MULTIPLE_JUSTIFICATIONS,
    as the Scripting Guide documents, and reads a paragraph without a stored
    justification, or one holding -1, as left-aligned."""

    def test_multiple_stores_center(self, tmp_path: Path) -> None:
        app, comp = _new_comp()
        prop = _two_paragraphs(comp)
        doc = prop.value
        assert doc.justification == ParagraphJustification.MULTIPLE_JUSTIFICATIONS
        doc.justification = doc.justification
        assert _paragraph_keys(doc) == [2, 2]
        assert doc.justification == ParagraphJustification.CENTER_JUSTIFY
        layer = _reload(app, tmp_path).project.compositions[0].layers[0]
        doc = layer["ADBE Text Properties"]["ADBE Text Document"].value
        assert doc.justification == ParagraphJustification.CENTER_JUSTIFY

    def test_multiple_through_a_range_centres_the_range(self) -> None:
        _, comp = _new_comp()
        doc = comp.add_text("x\ny")["ADBE Text Properties"]["ADBE Text Document"].value
        doc.justification = ParagraphJustification.RIGHT_JUSTIFY
        doc.paragraph_range(
            1
        ).character_range().justification = (
            ParagraphJustification.MULTIPLE_JUSTIFICATIONS
        )
        assert _paragraph_keys(doc) == [1, 2]
        assert doc.justification == ParagraphJustification.MULTIPLE_JUSTIFICATIONS
        assert doc.character_range(0, -1).justification is None

    @pytest.mark.parametrize("stored", ["missing", -1])
    def test_left_when_not_stored(self, stored: object) -> None:
        _, comp = _new_comp()
        doc = comp.add_text("x\ny")["ADBE Text Properties"]["ADBE Text Document"].value
        style = _para_run_spans(doc)[1][2]
        if stored == "missing":
            style.pop("0")
        else:
            style["0"] = stored
        assert doc.justification == ParagraphJustification.LEFT_JUSTIFY
        whole = doc.character_range(0, -1).justification
        assert whole == ParagraphJustification.LEFT_JUSTIFY

    def test_unknown_composer_engine_reads_none(self) -> None:
        _, comp = _new_comp()
        doc = comp.add_text("x")["ADBE Text Properties"]["ADBE Text Document"].value
        doc._para_style["35"] = 2
        assert doc.composer_engine is None


class TestRotoBezierAddKey:
    """AE 2026 keys a RotoBezier in-between with the tensions it blends,
    so the new key keeps the in-between's drawn handles."""

    @pytest.mark.parametrize(
        ("tensions", "expected"),
        [((0.2, 0.6), 0.4), (None, THIRD)],
    )
    def test_added_key_keeps_the_blended_tensions(
        self, tmp_path: Path, tensions: tuple | None, expected: float
    ) -> None:
        app, comp = _new_comp()
        solid = comp.add_solid([0.5, 0.5, 0.5], "s", 200, 100)
        mask = solid.masks.add_property("ADBE Mask Atom")
        mask.roto_bezier = True
        path = mask["ADBE Mask Shape"]
        for time, x in ((0.0, 0.0), (2.0, 40.0)):
            path.set_value_at_time(
                time,
                Shape(
                    [[10.0 + x, 10.0], [100.0 + x, 10.0], [100.0 + x, 80.0]],
                    in_tangents=[[-5.0, 0.0]] * 3,
                    out_tangents=[[5.0, 0.0]] * 3,
                ),
            )
        for index, key in enumerate(path.keyframes):
            key.value._set_tensions([tensions[index]] * 3 if tensions else [])
        between = path.value_at_time(1.0)
        assert between._tensions == pytest.approx([expected] * 3, abs=1e-6)
        path.add_key(1.0)
        added = path.keyframes[1].value
        assert added._own_tensions() == between._tensions
        assert added.in_tangents == between.in_tangents
        layer = _reload(app, tmp_path).project.compositions[0].layers[0]
        reloaded = layer.masks[0]["ADBE Mask Shape"].keyframes[1].value
        assert reloaded._own_tensions() == between._tensions
