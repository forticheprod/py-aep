"""Tests for CompItem model parsing."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Iterator

import pytest
from helpers import (
    get_comp,
    parse_project_fresh,
)

from py_aep import AdvancedRendererOptions
from py_aep import parse as parse_aep
from py_aep.binary.chunk import ListChunk
from py_aep.binary.utils import filter_by_list_type
from py_aep.enums import GuideOrientationType, ShadowMapResolution
from py_aep.models.items.composition import CompItem
from py_aep.models.items.footage import FootageItem
from py_aep.models.properties.property import Property

SAMPLES_DIR = Path(__file__).parent.parent.parent / "samples" / "models" / "composition"
LAYER_SAMPLES_DIR = Path(__file__).parent.parent.parent / "samples" / "models" / "layer"
PROPERTY_SAMPLES_DIR = (
    Path(__file__).parent.parent.parent / "samples" / "models" / "property"
)
MARKER_SAMPLES_DIR = (
    Path(__file__).parent.parent.parent / "samples" / "models" / "marker"
)
FOOTAGE_SAMPLES_DIR = (
    Path(__file__).parent.parent.parent / "samples" / "models" / "footage"
)
EG_SAMPLES_DIR = (
    Path(__file__).parent.parent.parent / "samples" / "models" / "essential_graphics"
)


class TestHasAudio:
    """Tests for CompItem.has_audio."""

    def test_reads_each_nested_comp_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        project = parse_project_fresh(FOOTAGE_SAMPLES_DIR / "no_audio.aep")
        with_audio = next(f for f in project.footages if f.name == "mov_23_976.mov")
        silent = next(
            f for f in project.footages if f.name == "mov_23_976_no_audio.mov"
        )
        root = project.root_folder
        inner = root.add_comp("C0", 100, 100, 1.0, 1.0, 24.0)
        inner.add(silent)
        comp = inner
        # Each level uses the one below three times.
        for depth in range(1, 8):
            outer = root.add_comp(f"C{depth}", 100, 100, 1.0, 1.0, 24.0)
            for _ in range(3):
                outer.add(comp)
            comp = outer
        reads: list[FootageItem] = []
        has_audio = FootageItem.has_audio

        def counted(item: FootageItem) -> bool:
            reads.append(item)
            return has_audio.fget(item)

        monkeypatch.setattr(FootageItem, "has_audio", property(counted))
        assert comp.has_audio is False
        assert reads == [silent]
        inner.add(with_audio)
        assert comp.has_audio is True


class TestRoundtripRenderer:
    """Roundtrip tests for CompItem.renderer."""

    def test_modify_renderer_to_advanced(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "renderer_classic_3d.aep").project
        comp = project.compositions[0]
        assert comp.renderer == "ADBE Advanced 3d"

        comp.renderer = "ADBE Calder"
        out = tmp_path / "modified_renderer.aep"
        project.save(out)
        comp2 = parse_aep(out).project.compositions[0]
        assert comp2.renderer == "ADBE Calder"

    def test_modify_renderer_to_cinema_4d(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "renderer_classic_3d.aep").project
        comp = project.compositions[0]

        comp.renderer = "ADBE Ernst"
        out = tmp_path / "modified_renderer_c4d.aep"
        project.save(out)
        comp2 = parse_aep(out).project.compositions[0]
        assert comp2.renderer == "ADBE Ernst"

    def test_modify_renderer_back_to_classic(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "renderer_advanced_3d.aep").project
        comp = project.compositions[0]
        assert comp.renderer == "ADBE Calder"

        comp.renderer = "ADBE Advanced 3d"
        out = tmp_path / "modified_renderer_classic.aep"
        project.save(out)
        comp2 = parse_aep(out).project.compositions[0]
        assert comp2.renderer == "ADBE Advanced 3d"

    def test_renderer_validation_rejects_invalid(self) -> None:
        comp = parse_project_fresh(
            SAMPLES_DIR / "renderer_classic_3d.aep"
        ).compositions[0]
        with pytest.raises(ValueError, match="must be one of"):
            comp.renderer = "Not A Renderer"

    def test_renderer_change_swaps_display_name_and_options(
        self, tmp_path: Path
    ) -> None:
        """A renderer change must not leave the old renderer's prda behind.

        Rewriting only prin.match_name produced a file claiming one
        renderer but storing another's options blob, which AE silently
        misread field-by-field (a Classic Shadow Map Resolution index
        came back as Advanced 3D's Quality).
        """
        project = parse_aep(SAMPLES_DIR / "renderer_options_classic_3d.aep").project
        comp = project.compositions[0]
        assert comp.renderer_options.shadow_map_resolution is (
            ShadowMapResolution.RES_750
        )

        comp.renderer = "ADBE Calder"
        out = tmp_path / "switched_renderer.aep"
        project.save(out)

        comp2 = parse_aep(out).project.compositions[0]
        assert comp2._prin.display_name == "Advanced 3D"
        opts = comp2.renderer_options
        assert isinstance(opts, AdvancedRendererOptions)
        # Advanced 3D defaults, not Classic leftovers read as Quality.
        assert opts.quality == 8

    def test_renderer_reassign_same_value_keeps_options(self) -> None:
        project = parse_aep(SAMPLES_DIR / "renderer_options_classic_3d.aep").project
        comp = project.compositions[0]

        comp.renderer = "ADBE Advanced 3d"  # already Classic 3D

        assert comp.renderer_options.shadow_map_resolution is (
            ShadowMapResolution.RES_750
        )


class TestCompItemLazyLayerParsing:
    """Tests for deferred composition layer parsing."""

    def test_layers_parsed_on_first_access(self) -> None:
        comp = get_comp(parse_aep(LAYER_SAMPLES_DIR / "type.aep").project, "type_text")

        assert comp._layers_loaded is False
        assert comp._deferred_layers is not None
        assert len(comp._deferred_layers[0]) == 1

        # Non-layer attributes should not trigger layer parsing.
        _ = comp.width
        assert comp._layers_loaded is False

        layers = comp.layers
        assert comp._layers_loaded is True
        assert len(layers) == 1
        assert comp._deferred_layers is None

    def test_markers_are_eager_without_loading_layers(self) -> None:
        comp = get_comp(parse_aep(LAYER_SAMPLES_DIR / "type.aep").project, "type_text")

        assert comp._layers_loaded is False

        markers = comp.markers
        assert markers == []

        # Reading comp markers must not force regular layer parsing.
        assert comp._layers_loaded is False

    def test_source_used_in_linking_without_layer_parse(self) -> None:
        project = parse_aep(FOOTAGE_SAMPLES_DIR / "footage_not_missing.aep").project
        comp = project.compositions[0]

        assert comp._layers_loaded is False
        assert comp._deferred_layers is not None

        # Trigger lazy linking via used_in - source IDs are extracted
        # on-demand from DeferredListChunk raw bytes.
        footage_items = [it for it in project.items.values() if hasattr(it, "_used_in")]
        linked = [it for it in footage_items if comp in it.used_in]
        assert linked
        assert comp._layers_loaded is False


class TestRoundtripBgColor:
    """Roundtrip tests for CompItem.bg_color."""

    def test_modify_bg_color(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "bgColor.aep").project
        comp = get_comp(project, "bgColor_red")

        # Modify
        comp.bg_color = [0.1, 0.2, 0.3]

        # Save and re-parse
        out = tmp_path / "modified_bg.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "bgColor_red")

        assert math.isclose(comp2.bg_color[0], 0.1, abs_tol=0.005)
        assert math.isclose(comp2.bg_color[1], 0.2, abs_tol=0.005)
        assert math.isclose(comp2.bg_color[2], 0.3, abs_tol=0.005)

    def test_bg_color_validation_rejects_bad_length(self) -> None:
        comp = get_comp(parse_project_fresh(SAMPLES_DIR / "bgColor.aep"), "bgColor_red")
        with pytest.raises(ValueError, match="expected 3 elements"):
            comp.bg_color = [0.1, 0.2]

    def test_bg_color_validation_rejects_out_of_range(self) -> None:
        comp = get_comp(parse_project_fresh(SAMPLES_DIR / "bgColor.aep"), "bgColor_red")
        with pytest.raises(ValueError, match="must be <= 1.0"):
            comp.bg_color = [1.5, 0.0, 0.0]


class TestRoundtripFrameRate:
    """Roundtrip tests for CompItem.frame_rate."""

    def test_modify_frame_rate_integer(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "frameRate.aep").project
        comp = get_comp(project, "frameRate_30")
        assert math.isclose(comp.frame_rate, 30.0, rel_tol=0.001)

        comp.frame_rate = 24.0
        out = tmp_path / "modified_fps.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "frameRate_30")
        assert math.isclose(comp2.frame_rate, 24.0, rel_tol=0.001)

    def test_modify_frame_rate_fractional(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "frameRate.aep").project
        comp = get_comp(project, "frameRate_30")

        comp.frame_rate = 29.97
        out = tmp_path / "modified_fps29.97.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "frameRate_30")
        assert math.isclose(comp2.frame_rate, 29.97, rel_tol=0.001)

    def test_frame_rate_validation_rejects_zero(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "frameRate.aep"), "frameRate_30"
        )
        with pytest.raises(ValueError, match="must be >= 1.0"):
            comp.frame_rate = 0.0

    def test_frame_rate_validation_rejects_too_high(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "frameRate.aep"), "frameRate_30"
        )
        # AE 2026's range is 1 to 999 ("out of range 1 to 999").
        with pytest.raises(ValueError, match="must be <= 999.0"):
            comp.frame_rate = 1000.0


class TestRoundtripPixelAspect:
    """Roundtrip tests for CompItem.pixel_aspect."""

    def test_modify_pixel_aspect(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "pixelAspect.aep").project
        comp = get_comp(project, "pixelAspect_2")
        assert math.isclose(comp.pixel_aspect, 2.0, rel_tol=0.01)

        comp.pixel_aspect = 1.0
        out = tmp_path / "modified_par.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "pixelAspect_2")
        assert math.isclose(comp2.pixel_aspect, 1.0, rel_tol=0.01)

    def test_pixel_aspect_validation_rejects_invalid(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "pixelAspect.aep"), "pixelAspect_2"
        )
        with pytest.raises(ValueError, match="must be >= 0.01"):
            comp.pixel_aspect = -5


class TestRoundtripSize:
    """Roundtrip tests for CompItem.width and .height."""

    def test_modify_width_and_height(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "size.aep").project
        comp = get_comp(project, "size_1920x1080")
        assert comp.width == 1920
        assert comp.height == 1080

        comp.width = 3840
        comp.height = 2160
        out = tmp_path / "modified_size.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "size_1920x1080")
        assert comp2.width == 3840
        assert comp2.height == 2160

    def test_width_validation_rejects_too_small(self) -> None:
        comp = get_comp(parse_project_fresh(SAMPLES_DIR / "size.aep"), "size_1920x1080")
        with pytest.raises(ValueError, match="must be >= 4"):
            comp.width = 3

    def test_width_validation_rejects_too_large(self) -> None:
        comp = get_comp(parse_project_fresh(SAMPLES_DIR / "size.aep"), "size_1920x1080")
        with pytest.raises(ValueError, match="must be <= 30000"):
            comp.width = 30001

    def test_width_validation_rejects_non_int(self) -> None:
        comp = get_comp(parse_project_fresh(SAMPLES_DIR / "size.aep"), "size_1920x1080")
        with pytest.raises(TypeError, match="expected an integer"):
            comp.width = 1920.5  # type: ignore[assignment]

    def test_height_validation_rejects_too_small(self) -> None:
        comp = get_comp(parse_project_fresh(SAMPLES_DIR / "size.aep"), "size_1920x1080")
        with pytest.raises(ValueError, match="must be >= 4"):
            comp.height = 0

    def test_height_validation_rejects_too_large(self) -> None:
        comp = get_comp(parse_project_fresh(SAMPLES_DIR / "size.aep"), "size_1920x1080")
        with pytest.raises(ValueError, match="must be <= 30000"):
            comp.height = 30001


class TestRoundtripFlags:
    """Roundtrip tests for boolean CompItem flags."""

    def test_toggle_motion_blur(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "comp_flags.aep").project
        comp = get_comp(project, "motionBlur_true")
        assert comp.motion_blur is True

        comp.motion_blur = False
        out = tmp_path / "modified_mb.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "motionBlur_true")
        assert comp2.motion_blur is False

    def test_toggle_frame_blending(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "comp_flags.aep").project
        comp = get_comp(project, "frameBlending_true")
        assert comp.frame_blending is True

        comp.frame_blending = False
        out = tmp_path / "modified_fb.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "frameBlending_true")
        assert comp2.frame_blending is False

    def test_toggle_hide_shy_layers(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "comp_flags.aep").project
        comp = get_comp(project, "hideShyLayers_true")
        assert comp.hide_shy_layers is True

        comp.hide_shy_layers = False
        out = tmp_path / "modified_shy.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "hideShyLayers_true")
        assert comp2.hide_shy_layers is False


class TestRoundtripShutter:
    """Roundtrip tests for shutter settings."""

    def test_modify_shutter_angle(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "shutterAngle.aep").project
        comp = get_comp(project, "shutterAngle_180")

        comp.shutter_angle = 360
        out = tmp_path / "modified_shutter.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "shutterAngle_180")
        assert comp2.shutter_angle == 360

    def test_shutter_angle_validation_rejects_negative(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "shutterAngle.aep"), "shutterAngle_180"
        )
        with pytest.raises(ValueError, match="must be >= 0"):
            comp.shutter_angle = -1

    def test_shutter_angle_validation_rejects_too_large(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "shutterAngle.aep"), "shutterAngle_180"
        )
        with pytest.raises(ValueError, match="must be <= 720"):
            comp.shutter_angle = 721

    def test_shutter_angle_validation_rejects_non_int(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "shutterAngle.aep"), "shutterAngle_180"
        )
        with pytest.raises(TypeError, match="expected an integer"):
            comp.shutter_angle = 180.5  # type: ignore[assignment]

    def test_modify_shutter_phase(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "comp_flags.aep").project
        comp = get_comp(project, "shutterPhase_minus90")

        comp.shutter_phase = -180
        out = tmp_path / "modified_phase.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "shutterPhase_minus90")
        assert comp2.shutter_phase == -180

    def test_shutter_phase_validation_rejects_too_small(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_flags.aep"), "shutterPhase_minus90"
        )
        with pytest.raises(ValueError, match="must be >= -360"):
            comp.shutter_phase = -361

    def test_shutter_phase_validation_rejects_too_large(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_flags.aep"), "shutterPhase_minus90"
        )
        with pytest.raises(ValueError, match="must be <= 360"):
            comp.shutter_phase = 361

    def test_shutter_phase_validation_rejects_non_int(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_flags.aep"), "shutterPhase_minus90"
        )
        with pytest.raises(TypeError, match="expected an integer"):
            comp.shutter_phase = -90.5  # type: ignore[assignment]


class TestRoundtripResolution:
    """Roundtrip tests for CompItem.resolution_factor."""

    def test_modify_resolution_factor(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "resolutionFactor.aep").project
        comp = get_comp(project, "resolutionFactor_half")

        comp.resolution_factor = [1, 1]
        out = tmp_path / "modified_res.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "resolutionFactor_half")
        assert comp2.resolution_factor == [1, 1]


class TestTimeScaleReadOnly:
    """Test that time_scale is read-only."""

    def test_time_scale_is_read_only(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "frameRate.aep"), "frameRate_30"
        )
        with pytest.raises(AttributeError, match="read-only"):
            comp.time_scale = 12345


class TestRoundtripDerivedTimes:
    """Roundtrip tests: changing frame_rate affects derived time fields."""

    def test_frame_rate_change_updates_frame_duration(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "frameRate.aep").project
        comp = get_comp(project, "frameRate_30")
        original_frame_duration = comp.frame_duration

        comp.frame_rate = 60.0
        out = tmp_path / "modified_fps60b.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "frameRate_30")

        # Duration in seconds should be the same
        assert math.isclose(comp2.duration, comp.duration, rel_tol=0.01)
        # Frame duration should be roughly double at 60fps
        assert comp2.frame_duration > original_frame_duration


class TestRoundtripCombined:
    """Test multiple modifications at once."""

    def test_multiple_fields_at_once(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "size.aep").project
        comp = get_comp(project, "size_1920x1080")

        comp.width = 1280
        comp.height = 720
        comp.bg_color = [0.0, 0.0, 0.0]
        comp.frame_rate = 25.0

        out = tmp_path / "modified_multi.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "size_1920x1080")

        assert comp2.width == 1280
        assert comp2.height == 720
        assert math.isclose(comp2.bg_color[0], 0.0, abs_tol=0.005)
        assert math.isclose(comp2.bg_color[1], 0.0, abs_tol=0.005)
        assert math.isclose(comp2.bg_color[2], 0.0, abs_tol=0.005)
        assert math.isclose(comp2.frame_rate, 25.0, rel_tol=0.001)


class TestRoundtripDisplayStartTime:
    """Roundtrip tests for CompItem.display_start_time."""

    def test_modify_display_start_time(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "displayStart.aep").project
        comp = get_comp(project, "displayStartTime_10")

        comp.display_start_time = 5.0
        out = tmp_path / "modified_dst.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "displayStartTime_10")
        assert math.isclose(comp2.display_start_time, 5.0, abs_tol=0.01)

    def test_display_start_time_validation_rejects_too_small(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "displayStart.aep"), "displayStartTime_10"
        )
        with pytest.raises(ValueError, match="must be >= -10800.0"):
            comp.display_start_time = -10801.0

    def test_display_start_time_validation_rejects_too_large(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "displayStart.aep"), "displayStartTime_10"
        )
        # AE 2026's range is -10800 to 86400.
        with pytest.raises(ValueError, match="must be <= 86400.0"):
            comp.display_start_time = 86400.01


class TestRoundtripDuration:
    """Roundtrip tests for CompItem.duration and .frame_duration."""

    def test_modify_duration(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "comp_misc.aep").project
        comp = get_comp(project, "duration_60")

        comp.duration = 120.0
        out = tmp_path / "modified_dur.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "duration_60")
        assert math.isclose(comp2.duration, 120.0, rel_tol=0.01)

    def test_modify_frame_duration(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "comp_misc.aep").project
        comp = get_comp(project, "duration_60")
        fps = comp.frame_rate

        comp.frame_duration = 300
        out = tmp_path / "modified_fdur.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "duration_60")
        assert comp2.frame_duration == 300
        assert math.isclose(comp2.duration, 300 / fps, rel_tol=0.01)

    def test_duration_validation_rejects_negative(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_misc.aep"), "duration_60"
        )
        with pytest.raises(ValueError, match="must be >= 0.0"):
            comp.duration = -1.0

    def test_duration_validation_rejects_too_large(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_misc.aep"), "duration_60"
        )
        with pytest.raises(ValueError, match="must be <= 10800.0"):
            comp.duration = 10801.0

    def test_frame_duration_validation_rejects_zero(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_misc.aep"), "duration_60"
        )
        with pytest.raises(ValueError, match="must be >= 1"):
            comp.frame_duration = 0

    @pytest.mark.parametrize(
        ("fps", "frames", "dividend", "divisor"),
        [
            # The cdta duration AE 2026 stores after `comp.duration = frames /
            # fps` on a new comp: the nearest frame, half a frame rounding up,
            # in timebase units.
            (24.0, 52.0479, 53248, 24576),
            (24.0, 52.4, 53248, 24576),
            (24.0, 52.5, 54272, 24576),
            (24.0, 0.5, 1024, 24576),
            (25.0, 52.5, 54272, 25600),
            (29.97, 52.5, 42400, 23976),
            (23.976, 52.0479, 52000, 23976),
            (23.976, 52.5, 53000, 23976),
            (59.94, 52.6, 21200, 23976),
        ],
    )
    def test_duration_snaps_to_nearest_frame(
        self, tmp_path: Path, fps: float, frames: float, dividend: int, divisor: int
    ) -> None:
        project = parse_project_fresh(SAMPLES_DIR / "comp_misc.aep")
        comp = project.root_folder.add_comp("snapped", 100, 100, 1.0, 10.0, fps)
        comp.duration = frames / fps
        out = tmp_path / "snapped.aep"
        project.save(out)
        cdta = get_comp(parse_aep(out).project, "snapped")._cdta
        assert (cdta.duration_dividend, cdta.duration_divisor) == (dividend, divisor)

    def test_duration_snaps_on_a_parsed_comp(self) -> None:
        """The reported case: an out point 52.0479 frames in at 24 fps."""
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_misc.aep"), "duration_60"
        )
        fps = comp.frame_rate
        comp.duration = 52.0479 / fps
        assert comp.duration == 52 / fps

    def test_duration_under_half_a_frame_keeps_one_frame(self) -> None:
        # AE stores a zero-length composition here; py_aep keeps one frame.
        project = parse_project_fresh(SAMPLES_DIR / "comp_misc.aep")
        comp = project.root_folder.add_comp("short", 100, 100, 1.0, 10.0, 24.0)
        comp.duration = 0.3 / 24
        assert comp.duration == 1 / 24

    def test_add_comp_rounds_half_a_frame_up(self) -> None:
        # AE 2026: addComp with 52.5 frames of duration makes a 53-frame comp.
        project = parse_project_fresh(SAMPLES_DIR / "comp_misc.aep")
        comp = project.root_folder.add_comp("half", 100, 100, 1.0, 52.5 / 24, 24.0)
        assert (comp._cdta.duration_dividend, comp._cdta.duration_divisor) == (
            54272,
            24576,
        )

    def test_frame_duration_validation_rejects_non_int(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_misc.aep"), "duration_60"
        )
        with pytest.raises(TypeError, match="expected an integer"):
            comp.frame_duration = 300.5  # type: ignore[assignment]

    def test_frame_duration_validation_rejects_too_large(self) -> None:
        # The bound is the 3-hour duration limit, not the current duration.
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_misc.aep"), "duration_60"
        )
        with pytest.raises(ValueError, match="must be <= 10800.0"):
            comp.frame_duration = round(10800 * comp.frame_rate) + 1

    def test_frame_duration_counts_every_frame_at_ntsc(self) -> None:
        # 52 frames at 23.976 fps: duration x the 16.16 stored rate is
        # 51.999995, which truncation would make 51.
        project = parse_project_fresh(SAMPLES_DIR / "comp_misc.aep")
        comp = project.root_folder.add_comp("ntsc", 100, 100, 1.0, 10.0, 23.976)
        comp.duration = 52 / 23.976
        assert comp.frame_duration == 52

    def test_frame_duration_can_grow(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_misc.aep"), "duration_60"
        )
        comp.frame_duration = 2000
        assert comp.frame_duration == 2000
        # Stored in timebase units, like AE's own durations.
        assert (comp._cdta.duration_dividend, comp._cdta.duration_divisor) == (
            2000 * 1024,
            24576,
        )


class TestCompTimeWrites:
    """Work area, current time and display start writes store what AE 2026
    stores for the same call on a new 24 fps comp (timebase 24576, 1024
    units a frame): whole timebase units, snapped to the nearest frame with
    half a frame rounding up."""

    @staticmethod
    def _comp(fps: float = 24.0) -> CompItem:
        project = parse_project_fresh(SAMPLES_DIR / "comp_misc.aep")
        return project.root_folder.add_comp("timed", 100, 100, 1.0, 10.0, fps)

    @pytest.mark.parametrize(
        ("frames", "units"), [(12.24, 12288), (12.5, 13312), (12.6, 13312), (0.4, 0)]
    )
    def test_work_area_start(self, frames: float, units: int) -> None:
        comp = self._comp()
        comp.work_area_start = frames / 24
        cdta = comp._cdta
        assert (cdta.work_area_start_dividend, cdta.work_area_start_divisor) == (
            units,
            24576,
        )
        # A work area that ran to the end of the comp still does.
        assert (cdta.work_area_end_dividend, cdta.work_area_end_divisor) == (
            0xFFFFFFFF,
            24576,
        )

    @pytest.mark.parametrize(
        ("frames", "end"),
        [(24.24, 36864), (24.5, 37888), (24.6, 37888), (228, 0xFFFFFFFF)],
    )
    def test_work_area_duration(self, frames: float, end: int) -> None:
        # From frame 12; 228 frames reach the end, which AE stores as such.
        comp = self._comp()
        comp.work_area_start = 12 / 24
        comp.work_area_duration = frames / 24
        cdta = comp._cdta
        assert (cdta.work_area_end_dividend, cdta.work_area_end_divisor) == (
            end,
            24576,
        )

    def test_work_area_start_keeps_the_duration(self) -> None:
        comp = self._comp()
        comp.work_area_duration = 5.0
        comp.work_area_start = 1.0
        assert comp.work_area_duration == 5.0
        assert comp._cdta.work_area_end_dividend == 6 * 24576

    def test_work_area_start_past_the_end(self) -> None:
        # AE 2026 moves the start back (to frame 119, a frame short of what
        # fits); py_aep keeps the start and ends the work area with the comp.
        comp = self._comp()
        comp.work_area_duration = 5.0
        comp.work_area_start = 8.0
        assert comp.work_area_start == 8.0
        assert comp._cdta.work_area_end_dividend == 0xFFFFFFFF
        assert comp.work_area_duration == 2.0

    @pytest.mark.parametrize(
        ("frames", "units"), [(12.24, 12288), (12.5, 13312), (12.6, 13312)]
    )
    def test_time(self, frames: float, units: int) -> None:
        comp = self._comp()
        comp.time = frames / 24
        assert (comp._cdta.time_dividend, comp._cdta.time_divisor) == (units, 24576)

    def test_time_may_precede_the_display_start(self) -> None:
        # AE 2026 takes 0 to 10800 s whatever the display start.
        comp = self._comp()
        comp.display_start_time = 0.5
        comp.time = 0.26
        assert comp.time == 0.25

    def test_ntsc(self) -> None:
        comp = self._comp(23.976)
        comp.work_area_start = 52.5 / 23.976
        comp.work_area_duration = 24.5 / 23.976
        comp.time = 52.5 / 23.976
        cdta = comp._cdta
        assert (
            cdta.work_area_start_dividend,
            cdta.work_area_end_dividend,
            cdta.time_dividend,
        ) == (53000, 78000, 53000)

    @pytest.mark.parametrize(
        ("fps", "frames", "expected"),
        [
            # AE 2026's displayStartFrame for the same display start time:
            # away from zero, but 52 frames at 29.97 or 59.94 fps (a hair
            # over 52 once stored as float32) stay 52.
            (24.0, 12.24, 13),
            (24.0, 12.00001, 13),
            (24.0, 11.9999, 12),
            (24.0, -12.24, -13),
            (24.0, -11.9999, -12),
            (24.0, 0.00002, 1),
            (29.97, 52, 52),
            (59.94, 52, 52),
            (23.976, 52, 52),
        ],
    )
    def test_display_start_frame(
        self, fps: float, frames: float, expected: int
    ) -> None:
        comp = self._comp(fps)
        comp.display_start_time = frames / fps
        assert comp.display_start_frame == expected

    @pytest.mark.parametrize(
        ("seconds", "ratio"),
        [(0.51, (2139095, 4194304)), (0.5, (1, 2)), (0.00002 / 24, (330, 396000001))],
    )
    def test_display_start_time_is_stored_as_float32(
        self, seconds: float, ratio: tuple[int, int]
    ) -> None:
        comp = self._comp()
        comp.display_start_time = seconds
        cdta = comp._cdta
        assert (
            cdta.display_start_time_dividend,
            cdta.display_start_time_divisor,
        ) == ratio
        # AE re-stores the work area start and current time over the
        # timebase alongside.
        assert (cdta.work_area_start_divisor, cdta.time_divisor) == (24576, 24576)

    @pytest.mark.parametrize(
        ("fps", "frames", "ratio"),
        [(24.0, 13, (13312, 24576)), (29.97, 52, (41600, 23976))],
    )
    def test_display_start_frame_write(
        self, fps: float, frames: int, ratio: tuple[int, int]
    ) -> None:
        comp = self._comp(fps)
        comp.display_start_frame = frames
        cdta = comp._cdta
        assert (
            cdta.display_start_time_dividend,
            cdta.display_start_time_divisor,
        ) == ratio
        assert comp.display_start_frame == frames

    def test_frame_writes_land_on_their_frame(self) -> None:
        comp = self._comp(23.976)
        comp.work_area_start_frame = 52
        comp.work_area_duration_frame = 25
        comp.frame_time = 53
        assert (
            comp.work_area_start_frame,
            comp.work_area_duration_frame,
            comp.frame_time,
        ) == (52, 25, 53)
        assert comp._cdta.work_area_start_dividend == 52000


class TestRoundtripMotionBlurSamples:
    """Roundtrip tests for motion blur sample settings."""

    def test_modify_samples_per_frame(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "comp_flags.aep").project
        comp = get_comp(project, "motionBlurSamplesPerFrame_32")

        comp.motion_blur_samples_per_frame = 16
        out = tmp_path / "modified_spf.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "motionBlurSamplesPerFrame_32")
        assert comp2.motion_blur_samples_per_frame == 16

    def test_samples_per_frame_validation_rejects_too_small(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_flags.aep"),
            "motionBlurSamplesPerFrame_32",
        )
        with pytest.raises(ValueError, match="must be >= 2"):
            comp.motion_blur_samples_per_frame = 1

    def test_samples_per_frame_validation_rejects_too_large(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_flags.aep"),
            "motionBlurSamplesPerFrame_32",
        )
        with pytest.raises(ValueError, match="must be <= 64"):
            comp.motion_blur_samples_per_frame = 65

    def test_samples_per_frame_validation_rejects_non_int(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_flags.aep"),
            "motionBlurSamplesPerFrame_32",
        )
        with pytest.raises(TypeError, match="expected an integer"):
            comp.motion_blur_samples_per_frame = 16.5  # type: ignore[assignment]

    def test_modify_adaptive_sample_limit(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "comp_flags.aep").project
        comp = get_comp(project, "motionBlurAdaptiveSampleLimit_256")

        comp.motion_blur_adaptive_sample_limit = 128
        out = tmp_path / "modified_asl.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "motionBlurAdaptiveSampleLimit_256")
        assert comp2.motion_blur_adaptive_sample_limit == 128

    def test_adaptive_sample_limit_validation_rejects_too_small(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_flags.aep"),
            "motionBlurAdaptiveSampleLimit_256",
        )
        with pytest.raises(ValueError, match=r"must be >= \d+"):
            comp.motion_blur_adaptive_sample_limit = 1

    def test_adaptive_sample_limit_validation_rejects_too_large(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_flags.aep"),
            "motionBlurAdaptiveSampleLimit_256",
        )
        with pytest.raises(ValueError, match="must be <= 256"):
            comp.motion_blur_adaptive_sample_limit = 257

    def test_adaptive_sample_limit_validation_rejects_non_int(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_flags.aep"),
            "motionBlurAdaptiveSampleLimit_256",
        )
        with pytest.raises(TypeError, match="expected an integer"):
            comp.motion_blur_adaptive_sample_limit = 128.5  # type: ignore[assignment]

    def test_adaptive_sample_limit_rejects_below_samples_per_frame(
        self,
    ) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "comp_flags.aep"),
            "motionBlurAdaptiveSampleLimit_256",
        )
        # samples_per_frame is 16, so 8 must be rejected
        assert comp.motion_blur_samples_per_frame == 16
        with pytest.raises(ValueError, match="must be >= 16"):
            comp.motion_blur_adaptive_sample_limit = 8


class TestRoundtripWorkAreaStart:
    """Roundtrip tests for CompItem.work_area_start."""

    def test_modify_work_area_start(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "workArea.aep").project
        comp = get_comp(project, "workAreaStart_5")

        comp.work_area_start = 2.0
        out = tmp_path / "modified_was.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "workAreaStart_5")
        assert math.isclose(comp2.work_area_start, 2.0, abs_tol=0.01)

    def test_modify_work_area_start_frame(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "workArea.aep").project
        comp = get_comp(project, "workAreaStart_5")

        comp.work_area_start_frame = 48
        out = tmp_path / "modified_wasf.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "workAreaStart_5")
        assert comp2.work_area_start_frame == 48

    def test_work_area_start_validation_rejects_negative(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "workArea.aep"), "workAreaStart_5"
        )
        with pytest.raises(ValueError, match="must be >= 0"):
            comp.work_area_start = -1.0

    def test_work_area_start_validation_rejects_too_large(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "workArea.aep"), "workAreaStart_5"
        )
        with pytest.raises(ValueError, match="must be <="):
            comp.work_area_start = comp.duration

    def test_work_area_start_frame_validation_rejects_negative(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "workArea.aep"), "workAreaStart_5"
        )
        with pytest.raises(ValueError, match="must be >= 0"):
            comp.work_area_start_frame = -1

    def test_work_area_start_frame_validation_rejects_too_large(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "workArea.aep"), "workAreaStart_5"
        )
        with pytest.raises(ValueError, match="must be <="):
            comp.work_area_start_frame = comp.frame_duration


class TestRoundtripWorkAreaDuration:
    """Roundtrip tests for CompItem.work_area_duration."""

    def test_modify_work_area_duration(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "workArea.aep").project
        comp = get_comp(project, "workAreaDuration_10")

        comp.work_area_duration = 5.0
        out = tmp_path / "modified_wad.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "workAreaDuration_10")
        assert math.isclose(comp2.work_area_duration, 5.0, abs_tol=0.01)

    def test_modify_work_area_duration_frame(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "workArea.aep").project
        comp = get_comp(project, "workAreaDuration_10")

        comp.work_area_duration_frame = 120
        out = tmp_path / "modified_wadf.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "workAreaDuration_10")
        assert comp2.work_area_duration_frame == 120

    def test_work_area_duration_validation_rejects_too_small(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "workArea.aep"), "workAreaDuration_10"
        )
        with pytest.raises(ValueError, match="must be >="):
            comp.work_area_duration = 0.0

    def test_work_area_duration_validation_rejects_too_large(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "workArea.aep"), "workAreaDuration_10"
        )
        with pytest.raises(ValueError, match="must be <="):
            comp.work_area_duration = comp.duration + 1.0

    def test_work_area_duration_frame_validation_rejects_zero(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "workArea.aep"), "workAreaDuration_10"
        )
        with pytest.raises(ValueError, match="must be >= 1"):
            comp.work_area_duration_frame = 0

    def test_work_area_duration_frame_validation_rejects_too_large(self) -> None:
        comp = get_comp(
            parse_project_fresh(SAMPLES_DIR / "workArea.aep"), "workAreaDuration_10"
        )
        with pytest.raises(ValueError, match="must be <="):
            comp.work_area_duration_frame = comp.frame_duration + 1


class TestRoundtripGuides:
    """Roundtrip tests for CompItem.guides."""

    def test_modify_guide_position(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_horizontal")
        comp.guides[0].position = 100.0

        out = tmp_path / "modified_guide.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "guides_horizontal")
        assert comp2.guides[0].position == 100.0

    def test_modify_guide_orientation(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_horizontal")
        assert comp.guides[0].orientation_type == 0
        comp.guides[0].orientation_type = 1

        out = tmp_path / "modified_orient.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "guides_horizontal")
        assert comp2.guides[0].orientation_type == 1


class TestValidateGuidePosition:
    """Validation tests for Guide.position bounds."""

    def test_position_accepts_negative_and_fractional(self, tmp_path: Path) -> None:
        """Guides sit anywhere on the ruler, including outside the comp.

        AE 2026 accepts both through ExtendScript (probed headlessly:
        `comp.addGuide(0, -100)` -> position -100, `addGuide(0, -0.5)` ->
        position -0.5), and the backing field is a signed f8, so neither
        the format nor After Effects justifies a `>= 0` bound.
        """
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_horizontal")
        comp.guides[0].position = -100.0
        idx = comp.add_guide(1, -0.5)

        out = tmp_path / "negative_guides.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "guides_horizontal")
        assert comp2.guides[0].position == -100.0
        assert comp2.guides[idx].position == -0.5

    def test_position_rejects_non_numeric(self) -> None:
        comp = get_comp(
            parse_aep(SAMPLES_DIR / "guides.aep").project, "guides_horizontal"
        )
        with pytest.raises(TypeError):
            comp.guides[0].position = "nope"  # type: ignore[assignment]


class TestAddGuide:
    """Tests for Item.add_guide()."""

    def test_add_guide_to_existing(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_both")
        original_count = len(comp.guides)

        idx = comp.add_guide(0, 500)
        assert idx == original_count
        assert len(comp.guides) == original_count + 1
        assert comp.guides[idx].orientation_type == GuideOrientationType.HORIZONTAL
        assert comp.guides[idx].position == 500.0

        out = tmp_path / "add_guide.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "guides_both")
        assert len(comp2.guides) == original_count + 1
        assert comp2.guides[idx].orientation_type == GuideOrientationType.HORIZONTAL
        assert comp2.guides[idx].position == 500.0

    def test_add_guide_vertical(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_horizontal")

        idx = comp.add_guide(1, 200)
        assert comp.guides[idx].orientation_type == GuideOrientationType.VERTICAL
        assert comp.guides[idx].position == 200.0

        out = tmp_path / "add_vert.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "guides_horizontal")
        assert comp2.guides[idx].orientation_type == GuideOrientationType.VERTICAL
        assert comp2.guides[idx].position == 200.0

    def test_add_guide_to_empty_comp(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_none")
        assert comp.guides == []

        idx = comp.add_guide(0, 300)
        assert idx == 0
        assert len(comp.guides) == 1
        assert comp.guides[0].position == 300.0

        out = tmp_path / "bootstrap_guide.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "guides_none")
        assert len(comp2.guides) == 1
        assert comp2.guides[0].orientation_type == GuideOrientationType.HORIZONTAL
        assert comp2.guides[0].position == 300.0

    def test_add_guide_returns_index(self) -> None:
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_none")
        assert comp.add_guide(0, 100) == 0
        assert comp.add_guide(1, 200) == 1
        assert comp.add_guide(0, 300) == 2

    def test_add_guide_invalid_orientation_defaults_horizontal(self) -> None:
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_none")
        comp.add_guide(99, 100)
        assert comp.guides[0].orientation_type == GuideOrientationType.HORIZONTAL

    def test_add_guide_invariant(self) -> None:
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_both")
        comp.add_guide(0, 123)
        assert len(comp._ldat.items) == comp._lhd3.count


class TestRemoveGuide:
    """Tests for Item.remove_guide()."""

    def test_remove_guide_first(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_both")
        original_count = len(comp.guides)
        second_guide_pos = comp.guides[1].position

        comp.remove_guide(0)
        assert len(comp.guides) == original_count - 1
        assert comp.guides[0].position == second_guide_pos

        out = tmp_path / "remove_first.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "guides_both")
        assert len(comp2.guides) == original_count - 1
        assert comp2.guides[0].position == second_guide_pos

    def test_remove_guide_last_remaining(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_horizontal")
        assert len(comp.guides) == 1

        comp.remove_guide(0)
        assert comp.guides == []
        # After Effects always keeps an (empty) LIST:Gide for an item even with
        # zero guides; deleting the container entirely leaves a project AE opens
        # but cannot re-save. The container stays with count 0 and no ldat.
        assert comp._gide is not None
        assert comp._lhd3 is not None
        assert comp._lhd3.count == 0
        assert comp._ldat is None

        out = tmp_path / "remove_last.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "guides_horizontal")
        assert comp2.guides == []

    def test_remove_guide_invalid_index_raises(self) -> None:
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_horizontal")
        with pytest.raises(IndexError):
            comp.remove_guide(5)
        with pytest.raises(IndexError):
            comp.remove_guide(-1)

    def test_remove_guide_invariant(self) -> None:
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_both")
        comp.remove_guide(0)
        assert len(comp._ldat.items) == comp._lhd3.count

    def test_remove_all_then_add(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_horizontal")
        comp.remove_guide(0)
        assert comp.guides == []

        idx = comp.add_guide(1, 400)
        assert idx == 0
        assert comp.guides[0].orientation_type == GuideOrientationType.VERTICAL

        out = tmp_path / "remove_add.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "guides_horizontal")
        assert len(comp2.guides) == 1
        assert comp2.guides[0].orientation_type == GuideOrientationType.VERTICAL
        assert comp2.guides[0].position == 400.0


class TestRemoveAllGuides:
    """Tests for Item.remove_all_guides()."""

    def test_remove_all_guides(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_both")
        assert len(comp.guides) > 1

        comp.remove_all_guides()
        assert comp.guides == []
        # Same end state as removing the last guide by index: the empty
        # LIST:Gide stays, its ldat is dropped.
        assert comp._lhd3 is not None
        assert comp._lhd3.count == 0
        assert comp._ldat is None

        out = tmp_path / "remove_all_guides.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "guides_both")
        assert comp2.guides == []

    def test_remove_all_guides_noop(self) -> None:
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_none")
        assert comp.guides == []
        comp.remove_all_guides()
        assert comp.guides == []

    def test_remove_all_then_add(self) -> None:
        project = parse_aep(SAMPLES_DIR / "guides.aep").project
        comp = get_comp(project, "guides_both")
        comp.remove_all_guides()
        assert comp.add_guide(1, 250) == 0
        assert comp.guides[0].position == 250.0


class TestRoundtripDraft3d:
    """Roundtrip tests for CompItem.draft3d."""

    def test_toggle_draft3d(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "renderer_classic_3d.aep").project
        comp = project.compositions[0]

        comp.draft3d = True
        out = tmp_path / "modified.aep"
        project.save(out)
        comp2 = parse_aep(out).project.compositions[0]
        assert comp2.draft3d is True

        comp2.draft3d = False
        out2 = tmp_path / "toggled.aep"
        parse_aep(out).project.save(out2)
        # Re-parse to check original state preserved
        project3 = parse_aep(out).project
        comp3 = project3.compositions[0]
        comp3.draft3d = False
        out3 = tmp_path / "toggled_back.aep"
        project3.save(out3)
        comp4 = parse_aep(out3).project.compositions[0]
        assert comp4.draft3d is False


class TestRoundtripPreserveNested:
    """Roundtrip tests for CompItem.preserve_nested_*."""

    def test_toggle_preserve_nested_frame_rate(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "comp_flags.aep").project
        comp = get_comp(project, "preserveNestedFrameRate_true")
        assert comp.preserve_nested_frame_rate is True

        comp.preserve_nested_frame_rate = False
        out = tmp_path / "modified.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "preserveNestedFrameRate_true")
        assert comp2.preserve_nested_frame_rate is False

    def test_toggle_preserve_nested_resolution(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "comp_flags.aep").project
        comp = get_comp(project, "preserveNestedResolution_true")
        assert comp.preserve_nested_resolution is True

        comp.preserve_nested_resolution = False
        out = tmp_path / "modified.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "preserveNestedResolution_true")
        assert comp2.preserve_nested_resolution is False


class TestRoundtripDropFrame:
    """Roundtrip tests for CompItem.drop_frame."""

    def test_toggle_drop_frame(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "dropFrame.aep").project
        comp = get_comp(project, "dropFrame_true")
        assert comp.drop_frame is True

        comp.drop_frame = False
        out = tmp_path / "modified.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "dropFrame_true")
        assert comp2.drop_frame is False


class TestRoundtripEssentialGraphics:
    """Roundtrip tests for Essential Graphics panel."""

    def test_rename_template(self, tmp_path: Path) -> None:
        project = parse_aep(EG_SAMPLES_DIR / "fill_color_added.aep").project
        comp = next(c for c in project.compositions if c.name == "primary")
        assert comp.motion_graphics_template_name == "Untitled"

        comp.motion_graphics_template_name = "My New Name"
        out = tmp_path / "modified.aep"
        project.save(out)
        comp2 = next(
            c for c in parse_aep(out).project.compositions if c.name == "primary"
        )
        assert comp2.motion_graphics_template_name == "My New Name"

    def test_rename_controller(self, tmp_path: Path) -> None:
        project = parse_aep(EG_SAMPLES_DIR / "fill_color_added.aep").project
        comp = next(c for c in project.compositions if c.name == "primary")
        assert comp.motion_graphics_controllers[0].name == "Fill Color"

        comp.motion_graphics_controllers[0].name = "New Controller Name"
        out = tmp_path / "modified.aep"
        project.save(out)
        comp2 = next(
            c for c in parse_aep(out).project.compositions if c.name == "primary"
        )
        assert comp2.motion_graphics_controllers[0].name == "New Controller Name"

    def test_rename_multiple_controllers(self, tmp_path: Path) -> None:
        project = parse_aep(EG_SAMPLES_DIR / "multiple_controllers.aep").project
        comp = next(c for c in project.compositions if c.name == "primary")

        comp.motion_graphics_controllers[1].name = "Renamed Opacity"
        out = tmp_path / "modified.aep"
        project.save(out)
        comp2 = next(
            c for c in parse_aep(out).project.compositions if c.name == "primary"
        )
        assert comp2.motion_graphics_controllers[0].name == "Brightness"
        assert comp2.motion_graphics_controllers[1].name == "Renamed Opacity"
        assert comp2.motion_graphics_controllers[2].name == "Background Color"

    def test_create_template_name(self, tmp_path: Path) -> None:
        """Setting motion_graphics_template_name on a comp without EG
        creates the CIF3 chunk structure and roundtrips correctly."""
        project = parse_aep(EG_SAMPLES_DIR / "base.aep").project
        comp = next(c for c in project.compositions if c.name == "main")
        assert comp.motion_graphics_template_name == "Untitled"

        # Overwrite existing template name
        comp.motion_graphics_template_name = "Brand New Template"
        out = tmp_path / "modified.aep"
        project.save(out)
        comp2 = next(c for c in parse_aep(out).project.compositions if c.name == "main")
        assert comp2.motion_graphics_template_name == "Brand New Template"

    def test_create_template_name_from_scratch(self) -> None:
        """Setting motion_graphics_template_name when _eg_template_name_utf8
        is None creates a new CIF3 chunk structure in memory."""
        project = parse_aep(EG_SAMPLES_DIR / "base.aep").project
        comp = next(c for c in project.compositions if c.name == "main")
        # Force deferred EG parsing, then clear to simulate from-scratch.
        comp._ensure_comp_parsed()
        comp._eg_template_name_utf8 = None
        assert comp.motion_graphics_template_name is None

        comp.motion_graphics_template_name = "Created Template"
        assert comp.motion_graphics_template_name == "Created Template"
        assert comp.motion_graphics_template_controller_count == 0

    def test_caps_only_names_before_cps2(self, tmp_path: Path) -> None:
        """Projects saved by AE 15.0 and earlier hold the template and
        controller names in `LIST:CapS` only (no `LIST:CpS2`): they parse
        from there and renames write back there."""
        project = parse_aep(EG_SAMPLES_DIR / "multiple_controllers.aep").project
        for comp in project.compositions:
            for cif in comp._cif_containers():
                for lst in (cif, *filter_by_list_type(cif.chunks, "CCtl")):
                    lst.chunks = [
                        c
                        for c in lst.chunks
                        if not (isinstance(c, ListChunk) and c.list_type == "CpS2")
                    ]
        caps_only = tmp_path / "caps_only.aep"
        project.save(caps_only)

        project = parse_aep(caps_only).project
        comp = get_comp(project, "primary")
        assert comp.motion_graphics_template_name == "Untitled"
        assert comp.motion_graphics_template_controller_names == [
            "Brightness",
            "Layer Opacity",
            "Background Color",
        ]

        comp.motion_graphics_template_name = "Caption Template"
        comp.motion_graphics_controllers[1].name = "Renamed Opacity"
        out = tmp_path / "modified.aep"
        project.save(out)
        comp2 = get_comp(parse_aep(out).project, "primary")
        assert comp2.motion_graphics_template_name == "Caption Template"
        assert comp2.motion_graphics_template_controller_names == [
            "Brightness",
            "Renamed Opacity",
            "Background Color",
        ]


class TestRoundtripFrameRateRetiming:
    """Retiming behaviour of CompItem.frame_rate.

    After Effects keeps keyframe times fixed in SECONDS across a frame-rate
    change, storing them as an integer count of `internal_timebase` units
    (`seconds = time_units / internal_timebase`). Every expected value below
    was measured on AE 2026.
    """

    @staticmethod
    def _keyed(comp: CompItem) -> Iterator[Property]:
        return (prop for prop in comp._walk_properties() if prop.keyframes)

    @staticmethod
    def _layer_marker(comp: CompItem) -> Property:
        return next(
            child
            for layer in comp.layers
            for child in layer
            if getattr(child, "match_name", "") == "ADBE Marker"
        )

    def test_keyframe_times_hold_in_seconds(self, tmp_path: Path) -> None:
        """24 -> 30 fps must not move any keyframe. Before the fix these
        drifted to [0, 2.4, 4.8, 7.2]: the frame indices were preserved
        instead of the times."""
        project = parse_project_fresh(PROPERTY_SAMPLES_DIR / "keyframe_misc.aep")
        comp = project.compositions[0]
        before = {
            p.match_name: [k.time for k in p.keyframes] for p in self._keyed(comp)
        }
        assert before["ADBE Scale"] == [0.0, 3.0, 6.0, 9.0]

        comp.frame_rate = 30.0
        out = tmp_path / "modified.aep"
        project.save(out)

        comp2 = parse_aep(out).project.compositions[0]
        after = {
            p.match_name: [k.time for k in p.keyframes] for p in self._keyed(comp2)
        }
        assert comp2.frame_rate == 30.0
        assert after == before

    def test_time_units_rescale_by_timebase_ratio(self, tmp_path: Path) -> None:
        """25 -> 30 moves internal_timebase 25600 -> 30720, so every stored
        unit count scales by 1.2."""
        project = parse_project_fresh(PROPERTY_SAMPLES_DIR / "effect_point_speed.aep")
        comp = project.compositions[0]
        assert comp.frame_rate == 25.0
        assert comp._cdta.internal_timebase == 25600
        before = {
            p.match_name: [k._ldat_item.time_units for k in p.keyframes]
            for p in self._keyed(comp)
        }

        comp.frame_rate = 30.0
        out = tmp_path / "modified.aep"
        project.save(out)

        comp2 = parse_aep(out).project.compositions[0]
        assert comp2._cdta.internal_timebase == 30720
        for prop in self._keyed(comp2):
            expected = [round(u * 30720 / 25600) for u in before[prop.match_name]]
            assert [k._ldat_item.time_units for k in prop.keyframes] == expected

    def test_no_rescale_when_only_time_scale_moves(self, tmp_path: Path) -> None:
        """30 -> 60 keeps internal_timebase at 30720 and halves time_scale, so
        the stored unit counts must NOT change. The seconds must not drift
        either, which needs the cached conversion factors refreshed."""
        project = parse_project_fresh(PROPERTY_SAMPLES_DIR / "keyframe_misc.aep")
        comp = project.compositions[0]
        comp.frame_rate = 30.0
        units_at_30 = {
            p.match_name: [k._ldat_item.time_units for k in p.keyframes]
            for p in self._keyed(comp)
        }
        seconds_at_30 = {
            p.match_name: [k.time for k in p.keyframes] for p in self._keyed(comp)
        }

        comp.frame_rate = 60.0
        out = tmp_path / "modified.aep"
        project.save(out)

        comp2 = parse_aep(out).project.compositions[0]
        assert comp2._cdta.internal_timebase == 30720
        assert comp2.time_scale == 2.0
        for prop in self._keyed(comp2):
            name = prop.match_name
            assert [k._ldat_item.time_units for k in prop.keyframes] == units_at_30[
                name
            ]
            assert [k.time for k in prop.keyframes] == seconds_at_30[name]

    def test_tdb4_time_base_is_restamped(self, tmp_path: Path) -> None:
        """AE writes cdta.internal_timebase into every property tdb4 and
        rejects the file when the copy is wrong."""
        project = parse_project_fresh(PROPERTY_SAMPLES_DIR / "keyframe_misc.aep")
        comp = project.compositions[0]
        comp.frame_rate = 30.0
        out = tmp_path / "modified.aep"
        project.save(out)

        comp2 = parse_aep(out).project.compositions[0]
        timebase = comp2._cdta.internal_timebase
        assert timebase == 30720
        stamps = {
            p._tdb4._time_base
            for p in comp2._walk_properties()
            if p._tdb4 is not None and p._is_live()
        }
        assert stamps == {timebase}

    def test_duration_requantizes_by_rounding(self, tmp_path: Path) -> None:
        """A 253-frame 24 fps comp is 263.54 frames at 25 fps. AE rounds to
        264 (10.56 s); truncating would give 263 (10.52 s)."""
        project = parse_project_fresh(PROPERTY_SAMPLES_DIR / "keyframe_misc.aep")
        comp = project.compositions[0]
        comp.duration = 253.0 / 24.0

        comp.frame_rate = 25.0
        out = tmp_path / "modified.aep"
        project.save(out)

        comp2 = parse_aep(out).project.compositions[0]
        assert comp2.duration == pytest.approx(10.56)
        assert round(comp2.duration * 25.0) == 264

    @pytest.mark.parametrize("sample", ["comp_marker.aep", "layer_marker.aep"])
    def test_marker_times_hold_in_seconds(self, sample: str, tmp_path: Path) -> None:
        """Markers are keyframes on a marker property, so they ride the same
        rescale, on the comp and on the layer alike."""
        on_comp = sample.startswith("comp")
        project = parse_project_fresh(MARKER_SAMPLES_DIR / sample)
        comp = project.compositions[0]
        marker = comp.marker_property if on_comp else self._layer_marker(comp)
        assert marker is not None
        marker.keyframes[0].time = 3.0

        comp.frame_rate = 30.0
        out = tmp_path / "modified.aep"
        project.save(out)

        comp2 = parse_aep(out).project.compositions[0]
        marker2 = comp2.marker_property if on_comp else self._layer_marker(comp2)
        assert marker2 is not None
        assert marker2.keyframes[0].time == 3.0

    def test_nested_comp_is_untouched(self, tmp_path: Path) -> None:
        """Changing the outer frame rate leaves a precomp source alone: its
        own rate, duration and timebase all hold."""
        project = parse_project_fresh(SAMPLES_DIR / "duplicate.aep")
        outer = get_comp(project, "DupSrc")
        inner = get_comp(project, "Inner")
        before = (inner.frame_rate, inner.duration, inner._cdta.internal_timebase)

        outer.frame_rate = 60.0
        out = tmp_path / "modified.aep"
        project.save(out)

        inner2 = get_comp(parse_aep(out).project, "Inner")
        assert (
            inner2.frame_rate,
            inner2.duration,
            inner2._cdta.internal_timebase,
        ) == before

    def test_noop_write_changes_nothing(self) -> None:
        """Writing the frame rate a comp already has must not retime it, or
        tooling that echoes values back would requantize timings that are
        legitimately off-grid."""
        project = parse_project_fresh(PROPERTY_SAMPLES_DIR / "keyframe_misc.aep")
        comp = project.compositions[0]
        comp.duration = 253.0 / 24.0
        before_duration = comp.duration
        before_units = [
            k._ldat_item.time_units for p in self._keyed(comp) for k in p.keyframes
        ]

        comp.frame_rate = comp.frame_rate

        assert comp.duration == before_duration
        assert [
            k._ldat_item.time_units for p in self._keyed(comp) for k in p.keyframes
        ] == before_units

    @pytest.mark.parametrize(
        ("fps", "frames", "new_fps", "dividend", "divisor"),
        [
            # The cdta duration AE 2026 stores after the same rate change:
            # the nearest frame, half a frame rounding up, in units of the
            # new timebase.
            (24.0, 12, 25.0, 13312, 25600),
            (24.0, 253, 25.0, 270336, 25600),
            (30.0, 300, 23.976, 240000, 23976),
            (23.976, 52, 24.0, 53248, 24576),
            (24.0, 12, 30.0, 15360, 30720),
        ],
    )
    def test_duration_snaps_like_ae(
        self,
        tmp_path: Path,
        fps: float,
        frames: int,
        new_fps: float,
        dividend: int,
        divisor: int,
    ) -> None:
        project = parse_project_fresh(SAMPLES_DIR / "comp_misc.aep")
        comp = project.root_folder.add_comp("retimed", 100, 100, 1.0, 10.0, fps)
        comp.duration = frames / fps
        comp.frame_rate = new_fps
        out = tmp_path / "retimed.aep"
        project.save(out)
        cdta = get_comp(parse_aep(out).project, "retimed")._cdta
        assert (cdta.duration_dividend, cdta.duration_divisor) == (dividend, divisor)

    def test_work_area_and_time_snap_like_ae(self) -> None:
        """AE 2026, 24 -> 25 fps: the work area's start (frame 12) and end
        (frame 73) snap on their own - 13 and 76, so its 61 frames become 63,
        not the 64 they would round to alone - and the current time snaps
        with them. The display start is left alone."""
        project = parse_project_fresh(SAMPLES_DIR / "comp_misc.aep")
        comp = project.root_folder.add_comp("retimed", 100, 100, 1.0, 10.0, 24.0)
        comp.work_area_start = 12 / 24
        comp.work_area_duration = 61 / 24
        comp.display_start_time = 12 / 24
        comp.time = 12 / 24
        comp.frame_rate = 25.0
        cdta = comp._cdta
        assert (cdta.work_area_start_dividend, cdta.work_area_start_divisor) == (
            13312,
            25600,
        )
        assert (cdta.work_area_end_dividend, cdta.work_area_end_divisor) == (
            77824,
            25600,
        )
        assert (cdta.time_dividend, cdta.time_divisor) == (13312, 25600)
        assert comp.work_area_duration == pytest.approx(2.52)
        assert comp.display_start_time == 0.5
