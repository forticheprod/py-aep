"""Tests for AVLayer geometry methods against AE 2026 probe fixtures.

`geometry_probe.aep` / `camera_rigs.aep` were generated headlessly in
AE 2026 (2026-07-14) together with per-method ground-truth JSONs read back
via ExtendScript: `sourcePointToComp` / `compPointToSource` for seven layer
setups at two times, `calculateTransformFromPoints` for eleven point sets
(including mirrored and non-orthogonal ones), `sourceRectAtTime` for every
layer kind, and the point conversions under four camera rigs.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from conftest import parse_project
from helpers import parse_project_fresh

from py_aep.resolvers.shape_bounds import BoxAccumulator
from py_aep.svg.fonts import font_version_string

SAMPLES_DIR = Path(__file__).parent.parent.parent / "samples" / "models" / "layer"
GEOMETRY_AEP = SAMPLES_DIR / "geometry_probe.aep"
CAMERAS_AEP = SAMPLES_DIR / "camera_rigs.aep"
SHAPES_AEP = SAMPLES_DIR / "shape_source_rect.aep"
AUTO_ORIENT_AEP = SAMPLES_DIR / "auto_orient.aep"
TEXT_INK_AEP = SAMPLES_DIR / "text_ink.aep"
TEXT_INK_LAYOUT_AEP = SAMPLES_DIR / "text_ink_layout.aep"

POINTS = [[0.0, 0.0], [100.0, 50.0], [960.0, 540.0]]
CAMERA_POINTS = [[0.0, 0.0], [100.0, 50.0], [200.0, 100.0]]


def _skip_unless_fonts_match(layer) -> None:  # type: ignore[no-untyped-def]
    """Skip where the text cannot be composed as the fixture was: without
    uharfbuzz (Python 3.7), or with a font missing or at another version
    than the one AE embedded."""
    pytest.importorskip("uharfbuzz")
    _skip_unless_fonts_installed(layer)


def _skip_unless_fonts_installed(layer) -> None:  # type: ignore[no-untyped-def]
    """Skip where a font is missing or at another version than the one AE
    embedded."""
    document = layer.text["ADBE Text Document"].value
    for font in document._fonts:
        if font_version_string(font.post_script_name) != font.version:
            pytest.skip(
                f"{font.post_script_name} not installed at the fixture's version"
            )


def _fixture(name: str) -> dict:
    with open(SAMPLES_DIR / name, encoding="utf-8") as fp:
        return json.load(fp)


def _probe_comp(project):
    return next(c for c in project.compositions if c.name == "PROBE_MAIN")


def _layer(comp, name: str):
    return next(ly for ly in comp.layers if ly.name == name)


class TestPointConversions:
    """sourcePointToComp / compPointToSource vs the AE probe values."""

    @pytest.mark.parametrize("time_key,time_val", [("time0", 0.0), ("time1.5", 1.5)])
    def test_all_layers_match_ae(self, time_key: str, time_val: float) -> None:
        expected = _fixture("geometry_points_probe.json")[time_key]
        comp = _probe_comp(parse_project(GEOMETRY_AEP))
        for layer_name, entry in expected.items():
            layer = _layer(comp, layer_name)
            for pi, pt in enumerate(POINTS):
                want = entry["s2c"][pi]
                if want["ok"]:
                    got = layer.source_point_to_comp(pt, time=time_val)
                    assert got == pytest.approx(want["value"], abs=5e-3), (
                        f"{layer_name} s2c {pt} @ {time_val}"
                    )
                want = entry["c2s"][pi]
                if want["ok"]:
                    got = layer.comp_point_to_source(pt, time=time_val)
                    assert got == pytest.approx(want["value"], abs=5e-3), (
                        f"{layer_name} c2s {pt} @ {time_val}"
                    )

    def test_default_time_is_comp_time(self) -> None:
        # The saved playhead of the fixture is 0, so the no-time call must
        # equal the explicit t=0 call (AE evaluates at the comp time).
        comp = _probe_comp(parse_project(GEOMETRY_AEP))
        assert comp.time == 0.0
        layer = _layer(comp, "solid_keyed")
        assert layer.source_point_to_comp([0.0, 0.0]) == pytest.approx(
            layer.source_point_to_comp([0.0, 0.0], time=0.0)
        )

    def test_roundtrip_inverse_2d(self) -> None:
        comp = _probe_comp(parse_project(GEOMETRY_AEP))
        layer = _layer(comp, "solid_xform")
        for pt in POINTS:
            comp_pt = layer.source_point_to_comp(pt, time=0.0)
            back = layer.comp_point_to_source(comp_pt, time=0.0)
            assert back == pytest.approx(pt, abs=1e-6)

    def test_invalid_point_raises(self) -> None:
        comp = _probe_comp(parse_project(GEOMETRY_AEP))
        layer = _layer(comp, "solid_default")
        with pytest.raises(ValueError):
            layer.source_point_to_comp([1.0, 2.0, 3.0])


class TestPointConversionsUnderCameras:
    """The four camera rigs: s2c is camera-independent, c2s is not."""

    @pytest.mark.parametrize(
        "comp_name,fixture_key",
        [
            ("CAM_ONE", "one_node"),
            ("CAM_TWO", "two_node"),
            ("CAM_KEYED", "keyed_zoom"),
            ("CAM_NONE", "no_camera"),
        ],
    )
    def test_rig_matches_ae(self, comp_name: str, fixture_key: str) -> None:
        expected = _fixture("camera_rigs_probe.json")[fixture_key]["conv"]
        project = parse_project(CAMERAS_AEP)
        comp = next(c for c in project.compositions if c.name == comp_name)
        layer = _layer(comp, "target3d")
        for time_key, entry in expected.items():
            time_val = float(time_key[1:])
            for pi, pt in enumerate(CAMERA_POINTS):
                want = entry["s2c"][pi]
                if want["ok"]:
                    got = layer.source_point_to_comp(pt, time=time_val)
                    assert got == pytest.approx(want["value"], abs=5e-3), (
                        f"{comp_name} s2c {pt} @ {time_val}"
                    )
                want = entry["c2s"][pi]
                if want["ok"]:
                    got = layer.comp_point_to_source(pt, time=time_val)
                    assert got == pytest.approx(want["value"], abs=5e-3), (
                        f"{comp_name} c2s {pt} @ {time_val}"
                    )


class TestCalculateTransformFromPoints:
    """All eleven AE-probed point sets, on 2D and 3D layers."""

    # (fixture group, key) -> (tl, tr, bl) inputs used in the probe run.
    _SQ = 141.4213562373095  # 200 * sin(45 deg)
    SETS = {
        "identity_bl": ([0, 0, 0], [200, 0, 0], [0, 100, 0]),
        "identity_br": ([0, 0, 0], [200, 0, 0], [200, 100, 0]),
        "translated": ([300, 200, 0], [500, 200, 0], [300, 300, 0]),
        "rot90": ([0, 0, 0], [0, 200, 0], [-100, 0, 0]),
        "scaled2x": ([0, 0, 0], [400, 0, 0], [0, 200, 0]),
        "tilt_y45": ([0, 0, 0], [_SQ, 0, -_SQ], [0, 100, 0]),
    }
    MIRROR_SETS = {
        "mirrorX": ([0, 0, 0], [-200, 0, 0], [0, 100, 0]),
        "mirrorY": ([0, 0, 0], [200, 0, 0], [0, -100, 0]),
        "mirrorBoth": ([0, 0, 0], [-200, 0, 0], [0, -100, 0]),
    }
    FOOTAGE_SETS = {
        "identity_srcdims": ([0, 0, 0], [640, 0, 0], [0, 346, 0]),
        "rect200x100": ([0, 0, 0], [200, 0, 0], [0, 100, 0]),
    }

    @staticmethod
    def _assert_matches(got: dict, want: dict) -> None:
        assert got["anchor_point"] == want["anchorPoint"]
        assert got["position"] == pytest.approx(want["position"], abs=1e-9)
        assert got["x_rotation"] == pytest.approx(want["xRotation"], abs=1e-4)
        assert got["y_rotation"] == pytest.approx(want["yRotation"], abs=1e-4)
        assert got["z_rotation"] == pytest.approx(want["zRotation"], abs=1e-4)
        assert got["scale"] == pytest.approx(want["scale"], abs=1e-4)

    @pytest.mark.parametrize("layer_key", ["layer2d", "layer3d"])
    def test_solid_point_sets(self, layer_key: str) -> None:
        expected = _fixture("geometry_ctfp_probe.json")[layer_key]
        comp = _probe_comp(parse_project(GEOMETRY_AEP))
        layer = _layer(comp, "solid_default" if layer_key == "layer2d" else "solid_3d")
        for key, (tl, tr, bl) in self.SETS.items():
            got = layer.calculate_transform_from_points(tl, tr, bl)
            self._assert_matches(got, expected[key]["value"])

    def test_mirrored_point_sets(self) -> None:
        expected = _fixture("geometry_ctfp_probe2.json")["solid"]
        comp = _probe_comp(parse_project(GEOMETRY_AEP))
        layer = _layer(comp, "solid_default")
        for key, (tl, tr, bl) in self.MIRROR_SETS.items():
            got = layer.calculate_transform_from_points(tl, tr, bl)
            self._assert_matches(got, expected[key]["value"])

    def test_source_dimension_divisor(self) -> None:
        # 640x346 footage: confirms the scale divisor is the SOURCE size.
        expected = _fixture("geometry_ctfp_probe2.json")["footage"]
        comp = _probe_comp(parse_project(GEOMETRY_AEP))
        layer = _layer(comp, "footage_layer")
        for key, (tl, tr, bl) in self.FOOTAGE_SETS.items():
            got = layer.calculate_transform_from_points(tl, tr, bl)
            self._assert_matches(got, expected[key]["value"])

    def test_degenerate_points_raise(self) -> None:
        comp = _probe_comp(parse_project(GEOMETRY_AEP))
        layer = _layer(comp, "solid_default")
        with pytest.raises(ValueError):
            layer.calculate_transform_from_points([0, 0, 0], [0, 0, 0], [0, 1, 0])
        with pytest.raises(ValueError):  # collinear
            layer.calculate_transform_from_points([0, 0, 0], [1, 0, 0], [2, 0, 0])


class TestSourceRectAtTime:
    """Footage/solid/precomp/shape rects; text refuses."""

    def test_rects_match_ae(self) -> None:
        expected = _fixture("geometry_rects_probe.json")
        comp = _probe_comp(parse_project(GEOMETRY_AEP))
        for layer_name in (
            "solid_default",
            "solid_xform",
            "solid_parented",
            "solid_3d",
            "solid_keyed",
            "precomp_layer",
            "footage_layer",
            "shape_rect",
        ):
            layer = _layer(comp, layer_name)
            for time_val in (0.0, 1.5, 2.5):
                for extents in (False, True):
                    suffix = "ext" if extents else "noext"
                    want = expected[layer_name][f"t{time_val:g}_{suffix}"]["value"]
                    got = layer.source_rect_at_time(time_val, extents)
                    assert got["top"] == pytest.approx(want["top"])
                    assert got["left"] == pytest.approx(want["left"])
                    assert got["width"] == pytest.approx(want["width"])
                    assert got["height"] == pytest.approx(want["height"])

    @pytest.mark.parametrize("layer_name", ["text_point", "text_box", "text_animated"])
    def test_text_rects_match_ae(self, layer_name: str) -> None:
        expected = _fixture("geometry_rects_probe.json")[layer_name]
        layer = _layer(_probe_comp(parse_project(GEOMETRY_AEP)), layer_name)
        _skip_unless_fonts_match(layer)
        for key, record in expected.items():
            time_key, suffix = key.split("_")
            got = layer.source_rect_at_time(float(time_key[1:]), suffix == "ext")
            for side in ("top", "left", "width", "height"):
                assert got[side] == pytest.approx(record["value"][side], abs=1e-3)

    def test_invalid_args_raise(self) -> None:
        comp = _probe_comp(parse_project(GEOMETRY_AEP))
        layer = _layer(comp, "solid_default")
        with pytest.raises(TypeError):
            layer.source_rect_at_time([0.0], False)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            layer.source_rect_at_time(0.0, "yes")  # type: ignore[arg-type]


class TestCalculateTransformFromPointsNumerics:
    """The returned transform must be finite whenever the inputs are.

    The method validates that its points are finite, and its result is
    documented as assignable to the transform properties - an `inf` scale is
    not. `_vec3_norm` computed `sqrt(x*x + y*y + z*z)`, whose intermediate
    square overflows to `inf` above ~1.34e154, so finite-but-huge points
    produced a non-finite scale.
    """

    @pytest.mark.parametrize("magnitude", [1e6, 1e100, 1e154, 1e200, 1e300])
    def test_huge_but_finite_points_give_a_finite_transform(
        self, magnitude: float
    ) -> None:
        layer = _layer(_probe_comp(parse_project(GEOMETRY_AEP)), "solid_default")
        got = layer.calculate_transform_from_points(
            [0.0, 0.0, 0.0], [magnitude, 0.0, 0.0], [0.0, magnitude, 0.0]
        )
        values = (
            list(got["anchor_point"])
            + list(got["position"])
            + list(got["scale"])
            + [got["x_rotation"], got["y_rotation"], got["z_rotation"]]
        )
        assert all(math.isfinite(v) for v in values), got

    def test_scale_is_proportional_at_huge_magnitudes(self) -> None:
        # 1e300 wide over a source `width` must scale to 1e300 / width * 100,
        # not saturate.
        layer = _layer(_probe_comp(parse_project(GEOMETRY_AEP)), "solid_default")
        got = layer.calculate_transform_from_points(
            [0.0, 0.0, 0.0], [1e300, 0.0, 0.0], [0.0, 1e300, 0.0]
        )
        assert got["scale"][0] == pytest.approx(1e300 / layer.width * 100.0)
        assert got["scale"][1] == pytest.approx(1e300 / layer.height * 100.0)


_SHAPE_TRUTH = _fixture("shape_source_rect_probe.json")
_UNMODELED_SHAPES = {"mod_offset", "ps_k2_p5.5_r50"}


class TestShapeSourceRect:
    """Shape layers against AE 2026 (`shape_source_rect.aep`, built headlessly
    in AE 2026 with its `sourceRectAtTime` read back): shape types,
    stroke joins/caps/miter limits, group transforms and nesting, disabled
    items, paint order and path operations."""

    @pytest.fixture(scope="class")
    def comp(self):
        project = parse_project(SHAPES_AEP)
        return next(c for c in project.compositions if c.name == "SHAPE_RECTS")

    @pytest.mark.parametrize("name", sorted(set(_SHAPE_TRUTH) - _UNMODELED_SHAPES))
    @pytest.mark.parametrize("extents", [False, True])
    def test_matches_ae(self, comp, name: str, extents: bool) -> None:
        record = _SHAPE_TRUTH[name]
        want = record["ext" if extents else "noext"]
        got = _layer(comp, name).source_rect_at_time(record["time"], extents)
        for key in ("top", "left", "width", "height"):
            # AE measures in single precision.
            assert got[key] == pytest.approx(want[key], abs=1e-3), key

    @pytest.mark.parametrize(
        "name", ["bez_closed_fill", "ellipse_only_fill", "poly6_fill", "ps_k1_p8_r100"]
    )
    def test_geometry_box_matches_to_the_last_digit(self, comp, name: str) -> None:
        # AE keeps the box edges as float32 and reports their difference
        # as a double, a path from its stored float32 points.
        record = _SHAPE_TRUTH[name]
        got = _layer(comp, name).source_rect_at_time(record["time"], False)
        for key in ("top", "left", "width", "height"):
            want = record["noext"][key]
            assert got[key] == pytest.approx(want, rel=1e-13, abs=1e-13), key

    @pytest.mark.parametrize("extents", [False, True])
    def test_box_stops_a_million_pixels_out(self, extents: bool) -> None:
        # AE 2026 reports a 100 px rectangle scaled by 1e30 as 2e6 wide,
        # with or without its stroke.
        project = parse_project(SAMPLES_DIR.parent / "text" / "text_layout_extents.aep")
        comp = next(c for c in project.compositions if c.layers)
        got = _layer(comp, "ShapeScaled").source_rect_at_time(0.0, extents)
        assert got == {"top": -1e6, "left": -1e6, "width": 2e6, "height": 2e6}

    def test_nan_point_makes_every_edge_nan(self) -> None:
        # AE 2026 reports every edge of a rectangle under an infinite scale
        # as NaN, where the scaled points are NaN.
        box = BoxAccumulator()
        box.add(-50.0, -50.0, 50.0, 50.0)
        box.add(math.nan, 0.0, math.inf, 0.0)
        box.add(-60.0, -60.0, 60.0, 60.0)
        assert all(math.isnan(edge) for edge in box.rect().values())

    @pytest.mark.parametrize("name", sorted(_UNMODELED_SHAPES))
    def test_unmodeled_constructs_raise(self, comp, name: str) -> None:
        with pytest.raises(NotImplementedError):
            _layer(comp, name).source_rect_at_time(0.0, False)


_ORIENT_TRUTH = _fixture("auto_orient_probe.json")


class TestAutoOrientPointConversions:
    """Point conversions under auto-orientation and camera/light parents
    against AE 2026 (`auto_orient.aep`, built headlessly in AE 2026
    with its point conversions read back): along 2D/3D paths
    (straight, curved, eased, with the layer's own rotations, at and past
    keyframes), towards the default and a moving camera, and children of
    an oriented null, two-node and one-node cameras, spot, parallel and
    point lights."""

    @pytest.fixture(scope="class")
    def comps(self):
        project = parse_project(AUTO_ORIENT_AEP)
        return {comp.name: comp for comp in project.compositions}

    @pytest.mark.parametrize("key", sorted(_ORIENT_TRUTH))
    def test_matches_ae(self, comps, key: str) -> None:
        comp_name, layer_name = key.split("/", 1)
        layer = _layer(comps[comp_name], layer_name)
        for time_key, record in _ORIENT_TRUTH[key].items():
            if not time_key.startswith("t"):
                continue
            time = float(time_key[1:])
            for point, got in (
                ("p00", layer.source_point_to_comp([0.0, 0.0], time=time)),
                ("p10050", layer.source_point_to_comp([100.0, 50.0], time=time)),
                ("inv", layer.comp_point_to_source([500.0, 400.0], time=time)),
            ):
                assert got == pytest.approx(record[point], abs=1e-2), (time_key, point)


_TEXT_TRUTH = _fixture("text_ink_probe.json")


class TestTextSourceRect:
    """Text-layer ink boxes against AE 2026 (`text_ink.aep`, built headlessly in AE 2026 with
    its `sourceRectAtTime` read back): sizes 8-500, CFF and
    TrueType fonts, justification, leading, tracking and stroke."""

    @pytest.fixture(scope="class")
    def comp(self):
        project = parse_project(TEXT_INK_AEP)
        return next(c for c in project.compositions if c.name == "TEXT_INK")

    @pytest.mark.parametrize("name", sorted(_TEXT_TRUTH))
    @pytest.mark.parametrize("extents", [False, True])
    def test_matches_ae(self, comp, name: str, extents: bool) -> None:
        layer = _layer(comp, name)
        _skip_unless_fonts_match(layer)
        want = _TEXT_TRUTH[name]["ext" if extents else "noext"]
        got = layer.source_rect_at_time(0.0, extents)
        for side in ("top", "left", "width", "height"):
            # AE measures in single precision.
            assert got[side] == pytest.approx(want[side], abs=1e-3), side


_LAYOUT_TRUTH = _fixture("text_ink_layout_probe.json")


class TestTextSourceRectFromSavedLayout:
    """Ink boxes of text the composer does not lay out, placed at the pens of
    the layout AE saved (`text_ink_layout.aep`, built headlessly in AE 2026
    with its `sourceRectAtTime` read back): kerning kinds, tsume, baseline
    shift, ligatures, tabs, an emoji, box alignment and CFF control points."""

    @pytest.fixture(scope="class")
    def comp(self):
        project = parse_project(TEXT_INK_LAYOUT_AEP)
        return next(c for c in project.compositions if c.name == "TEXT_INK_LAYOUT")

    @pytest.mark.parametrize("name", sorted(set(_LAYOUT_TRUTH) - {"box_elc"}))
    @pytest.mark.parametrize("extents", [False, True])
    def test_matches_ae(self, comp, name: str, extents: bool) -> None:
        layer = _layer(comp, name)
        _skip_unless_fonts_installed(layer)
        want = _LAYOUT_TRUTH[name]["ext" if extents else "noext"]
        got = layer.source_rect_at_time(0.0, extents)
        for side in ("top", "left", "width", "height"):
            assert got[side] == pytest.approx(want[side], abs=4e-5), side

    def test_every_line_composer_is_refused(self, comp) -> None:
        # AE saves the single-line composer's breaks for this box and draws
        # "jumps" on the third line.
        with pytest.raises(NotImplementedError, match="every-line composer"):
            _layer(comp, "box_elc").source_rect_at_time(0.0, False)

    def test_edited_text_is_refused(self) -> None:
        project = parse_project_fresh(TEXT_INK_LAYOUT_AEP)
        comp = next(c for c in project.compositions if c.name == "TEXT_INK_LAYOUT")
        layer = _layer(comp, "optical")
        _skip_unless_fonts_match(layer)
        layer.text["ADBE Text Document"].value.text = "Tea WAVE yoyx"
        with pytest.raises(NotImplementedError, match="optical kerning"):
            layer.source_rect_at_time(0.0, False)
