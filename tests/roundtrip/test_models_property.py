"""Tests for Property model parsing with strengthened assertions."""

from __future__ import annotations

import copy
import gc
import weakref
from io import BytesIO
from pathlib import Path
from typing import cast

import pytest
from helpers import (
    get_comp,
    get_first_layer,
    get_layer,
    parse_project_fresh,
)

from py_aep import Project
from py_aep import new as py_aep_new
from py_aep import parse as parse_aep
from py_aep.binary.bin_utils import to_f4
from py_aep.binary.chunk import Chunk, ListChunk, write_chunk
from py_aep.binary.ldat_chunks import KfPosition
from py_aep.binary.misc_chunks import ScalarPardChunk
from py_aep.binary.mutations import (
    clone_chunk_tree,
    collect_layer_ref_tdpi_ids,
    remap_layer_ref_tdpi,
    rewrite_owner_tdpi,
)
from py_aep.binary.utils import find_by_list_type
from py_aep.data.builtin_effects import BUILTIN_EFFECTS
from py_aep.enums import (
    KeyframeInterpolationType,
    Label,
    LightType,
    MaskFeatherFalloff,
    MaskMode,
    MaskMotionBlur,
    PropertyControlType,
    PropertyType,
    PropertyValueType,
)
from py_aep.models import (
    AVLayer,
    FootageItem,
    Keyframe,
    Layer,
    MaskPropertyGroup,
    Property,
    PropertyGroup,
    Shape,
)
from py_aep.models.layers import ShapeLayer, TextLayer
from py_aep.models.properties.property_group import _baked_effect_def
from py_aep.resolvers.interpolation import NORMALIZED_ARC_ACCURACY

SAMPLES_DIR = Path(__file__).parent.parent.parent / "samples" / "models" / "property"
BUGS_DIR = Path(__file__).parent.parent.parent / "samples" / "bugs"
LAYER_SAMPLES_DIR = Path(__file__).parent.parent.parent / "samples" / "models" / "layer"
LAYER_SAMPLES_DIR = Path(__file__).parent.parent.parent / "samples" / "models" / "layer"
VERSIONS_DIR = Path(__file__).parent.parent.parent / "samples" / "versions"
COMPOSITION_SAMPLES_DIR = (
    Path(__file__).parent.parent.parent / "samples" / "models" / "composition"
)
PROPERTY_SAMPLES_DIR = (
    Path(__file__).parent.parent.parent / "samples" / "models" / "property"
)


def _chunk_bytes(chunk: Chunk) -> bytes:
    buffer = BytesIO()
    write_chunk(buffer, chunk)
    return buffer.getvalue()


def _find_property(layer: Layer, match_name: str) -> Property | None:
    """Find a property in the layer's transform by match_name."""
    for prop in layer.transform:
        if prop.match_name == match_name:
            return prop
    return None


def _deanimate(prop) -> None:
    """Remove all keyframes so the static `.value` setter is usable
    (setting a value on a keyframed property raises, as in ExtendScript)."""
    while prop.keyframes:
        prop.remove_key(0)


class TestRoundtripPropertyEnabled:
    """Roundtrip: toggle Layer.enabled and verify save/reload."""

    def test_disable_layer(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "is_modified_false.aep").project
        layer = project.compositions[0].layers[0]
        assert layer.enabled is True

        layer.enabled = False
        out = tmp_path / "disabled_layer.aep"
        project.save(out)

        project2 = parse_aep(out).project
        layer2 = project2.compositions[0].layers[0]
        assert layer2.enabled is False

    def test_reenable_layer(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "is_modified_false.aep").project
        layer = project.compositions[0].layers[0]

        layer.enabled = False
        out = tmp_path / "step1.aep"
        project.save(out)

        project2 = parse_aep(out).project
        layer2 = project2.compositions[0].layers[0]
        layer2.enabled = True
        out2 = tmp_path / "step2.aep"
        project2.save(out2)

        project3 = parse_aep(out2).project
        layer3 = project3.compositions[0].layers[0]
        assert layer3.enabled is True


class TestRoundtripMaskMode:
    """Roundtrip: change MaskPropertyGroup.mask_mode."""

    def test_change_mask_mode(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "mask_add.aep").project
        layer = project.compositions[0].layers[0]
        mask = layer.masks[0]
        assert isinstance(mask, MaskPropertyGroup)
        assert mask.mask_mode == MaskMode.ADD

        mask.mask_mode = MaskMode.SUBTRACT
        out = tmp_path / "mask_subtract.aep"
        project.save(out)

        project2 = parse_aep(out).project
        mask2 = project2.compositions[0].layers[0].masks[0]
        assert isinstance(mask2, MaskPropertyGroup)
        assert mask2.mask_mode == MaskMode.SUBTRACT


class TestRoundtripMaskInverted:
    """Roundtrip: toggle MaskPropertyGroup.inverted."""

    def test_invert_mask(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "mask_add.aep").project
        layer = project.compositions[0].layers[0]
        mask = layer.masks[0]
        assert isinstance(mask, MaskPropertyGroup)
        assert mask.inverted is False

        mask.inverted = True
        out = tmp_path / "mask_inverted.aep"
        project.save(out)

        project2 = parse_aep(out).project
        mask2 = project2.compositions[0].layers[0].masks[0]
        assert isinstance(mask2, MaskPropertyGroup)
        assert mask2.inverted is True


class TestRoundtripMaskLocked:
    """Roundtrip: toggle MaskPropertyGroup.locked."""

    def test_lock_mask(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "mask_add.aep").project
        layer = project.compositions[0].layers[0]
        mask = layer.masks[0]
        assert isinstance(mask, MaskPropertyGroup)
        assert mask.locked is False

        mask.locked = True
        out = tmp_path / "mask_locked.aep"
        project.save(out)

        project2 = parse_aep(out).project
        mask2 = project2.compositions[0].layers[0].masks[0]
        assert isinstance(mask2, MaskPropertyGroup)
        assert mask2.locked is True


class TestRoundtripMaskMotionBlur:
    """Roundtrip: change MaskPropertyGroup.mask_motion_blur."""

    def test_change_motion_blur(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "mask_motion_blur_same_as_layer.aep").project
        layer = project.compositions[0].layers[0]
        mask = layer.masks[0]
        assert isinstance(mask, MaskPropertyGroup)
        assert mask.mask_motion_blur == MaskMotionBlur.SAME_AS_LAYER

        mask.mask_motion_blur = MaskMotionBlur.ON
        out = tmp_path / "mask_motion_blur_on.aep"
        project.save(out)

        project2 = parse_aep(out).project
        mask2 = project2.compositions[0].layers[0].masks[0]
        assert isinstance(mask2, MaskPropertyGroup)
        assert mask2.mask_motion_blur == MaskMotionBlur.ON


class TestRoundtripMaskColor:
    """Roundtrip: change MaskPropertyGroup.color."""

    def test_change_color(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "mask_add.aep").project
        layer = project.compositions[0].layers[0]
        mask = layer.masks[0]
        assert isinstance(mask, MaskPropertyGroup)

        mask.color = [0.5, 0.25, 0.75]
        out = tmp_path / "mask_color.aep"
        project.save(out)

        project2 = parse_aep(out).project
        mask2 = project2.compositions[0].layers[0].masks[0]
        assert isinstance(mask2, MaskPropertyGroup)
        # Colors are stored as uint8, so precision is 1/255
        assert abs(mask2.color[0] - 0.5) < 0.005
        assert abs(mask2.color[1] - 0.25) < 0.005
        assert abs(mask2.color[2] - 0.75) < 0.005


class TestRoundtripMaskFeatherFalloff:
    """Roundtrip: change MaskPropertyGroup.mask_feather_falloff."""

    def test_change_feather_falloff(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "mask_feather_falloff_smooth.aep").project
        layer = project.compositions[0].layers[0]
        mask = layer.masks[0]
        assert isinstance(mask, MaskPropertyGroup)
        assert mask.mask_feather_falloff == MaskFeatherFalloff.FFO_SMOOTH

        mask.mask_feather_falloff = MaskFeatherFalloff.FFO_LINEAR
        out = tmp_path / "mask_feather_falloff_linear.aep"
        project.save(out)

        project2 = parse_aep(out).project
        mask2 = project2.compositions[0].layers[0].masks[0]
        assert isinstance(mask2, MaskPropertyGroup)
        assert mask2.mask_feather_falloff == MaskFeatherFalloff.FFO_LINEAR


class TestRoundtripFeatherPointRadius:
    """Roundtrip: modify FeatherPoint.radius and verify save/reload."""

    def test_modify_feather_radius(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "shape_feather.aep").project
        comp = get_comp(project, "shape_feather_points")
        layer = comp.layers[0]
        mask = layer.masks[0]
        shape = mask.properties[0].value
        assert len(shape.feather_points) == 2
        assert shape.feather_points[0].radius == 30.0

        shape.feather_points[0].radius = 55.0
        out = tmp_path / "modified_feather_radius.aep"
        project.save(out)

        project2 = parse_aep(out).project
        comp2 = get_comp(project2, "shape_feather_points")
        shape2 = comp2.layers[0].masks[0].properties[0].value
        assert shape2.feather_points[0].radius == 55.0
        # Second feather point unchanged
        assert shape2.feather_points[1].radius == 100.0

    def test_modify_feather_seg_loc(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "shape_feather.aep").project
        comp = get_comp(project, "shape_feather_points")
        layer = comp.layers[0]
        shape = layer.masks[0].properties[0].value
        assert shape.feather_points[0].seg_loc == 1

        shape.feather_points[0].seg_loc = 3
        out = tmp_path / "modified_feather_seg_loc.aep"
        project.save(out)

        project2 = parse_aep(out).project
        comp2 = get_comp(project2, "shape_feather_points")
        shape2 = comp2.layers[0].masks[0].properties[0].value
        assert shape2.feather_points[0].seg_loc == 3

    def test_modify_feather_tension(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "shape_feather.aep").project
        comp = get_comp(project, "shape_feather_inner_hold")
        layer = comp.layers[0]
        shape = layer.masks[0].properties[0].value
        assert shape.feather_points[1].tension == 0.5

        shape.feather_points[1].tension = 0.75
        out = tmp_path / "modified_feather_tension.aep"
        project.save(out)

        project2 = parse_aep(out).project
        comp2 = get_comp(project2, "shape_feather_inner_hold")
        shape2 = comp2.layers[0].masks[0].properties[0].value
        assert shape2.feather_points[1].tension == 0.75

    def test_feather_type_follows_radius_sign(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "shape_feather.aep").project
        comp = get_comp(project, "shape_feather_points")
        layer = comp.layers[0]
        shape = layer.masks[0].properties[0].value
        # Both are outer (positive radius)
        assert shape.feather_points[0].type == 0

        # Make it inner by setting negative radius
        shape.feather_points[0].radius = -30.0
        out = tmp_path / "modified_feather_type.aep"
        project.save(out)

        project2 = parse_aep(out).project
        comp2 = get_comp(project2, "shape_feather_points")
        shape2 = comp2.layers[0].masks[0].properties[0].value
        assert shape2.feather_points[0].type == 1
        assert shape2.feather_points[0].radius == -30.0


class TestValidateFeatherPoint:
    """Validation tests for FeatherPoint field constraints."""

    def test_seg_loc_rejects_negative(self) -> None:
        project = parse_aep(SAMPLES_DIR / "shape_feather.aep").project
        comp = get_comp(project, "shape_feather_points")
        fp = comp.layers[0].masks[0].properties[0].value
        with pytest.raises(ValueError, match="must be >= 0"):
            fp.feather_points[0].seg_loc = -1

    def test_seg_loc_rejects_float(self) -> None:
        project = parse_aep(SAMPLES_DIR / "shape_feather.aep").project
        comp = get_comp(project, "shape_feather_points")
        fp = comp.layers[0].masks[0].properties[0].value
        with pytest.raises(TypeError, match="expected an integer"):
            fp.feather_points[0].seg_loc = 1.5

    def test_rel_seg_loc_rejects_negative(self) -> None:
        project = parse_aep(SAMPLES_DIR / "shape_feather.aep").project
        comp = get_comp(project, "shape_feather_points")
        fp = comp.layers[0].masks[0].properties[0].value
        with pytest.raises(ValueError, match="must be >= 0"):
            fp.feather_points[0].rel_seg_loc = -0.1

    def test_rel_seg_loc_rejects_above_one(self) -> None:
        project = parse_aep(SAMPLES_DIR / "shape_feather.aep").project
        comp = get_comp(project, "shape_feather_points")
        fp = comp.layers[0].masks[0].properties[0].value
        with pytest.raises(ValueError, match="must be <= 1"):
            fp.feather_points[0].rel_seg_loc = 1.1

    def test_tension_rejects_negative(self) -> None:
        project = parse_aep(SAMPLES_DIR / "shape_feather.aep").project
        comp = get_comp(project, "shape_feather_inner_hold")
        fp = comp.layers[0].masks[0].properties[0].value
        with pytest.raises(ValueError, match="must be >= 0"):
            fp.feather_points[1].tension = -0.1

    def test_tension_rejects_above_one(self) -> None:
        project = parse_aep(SAMPLES_DIR / "shape_feather.aep").project
        comp = get_comp(project, "shape_feather_inner_hold")
        fp = comp.layers[0].masks[0].properties[0].value
        with pytest.raises(ValueError, match="must be <= 1"):
            fp.feather_points[1].tension = 1.1


class TestRoundtripKeyframeLabel:
    """Roundtrip: modify Keyframe.label and verify save/reload."""

    def test_modify_keyframe_label(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "keyframe_1D.aep").project
        comp = get_comp(project, "keyframe_bezier_ease_in_out_1D")
        layer = comp.layers[0]
        # Find the animated opacity property
        prop = _find_property(layer, "ADBE Opacity")
        assert len(prop.keyframes) >= 2
        original_label = prop.keyframes[0].label
        assert original_label != Label.RED

        prop.keyframes[0].label = Label.RED
        out = tmp_path / "modified_kf_label.aep"
        project.save(out)

        project2 = parse_aep(out).project
        comp2 = get_comp(project2, "keyframe_bezier_ease_in_out_1D")
        layer2 = comp2.layers[0]
        prop2 = _find_property(layer2, "ADBE Opacity")
        assert prop2.keyframes[0].label == Label.RED

    def test_label_bytes_match_after_effects(self, tmp_path: Path) -> None:
        """Labels written by py_aep store the same key-flag bytes as AE's
        `setLabelAtKey` on the same project (keyframe_labels.aep)."""
        project = parse_aep(SAMPLES_DIR / "keyframe_bezier_multi_ease_1D.aep").project
        opacity = _find_property(
            get_comp(project, "TestComp").layers[0], "ADBE Opacity"
        )
        for kf, label in zip(opacity.keyframes, (Label(1), Label(5), Label(16))):
            kf.label = label
        out = tmp_path / "labels.aep"
        project.save(out)

        def key_flag_bytes(path: Path) -> list[bytes]:
            proj = parse_aep(path).project
            prop = _find_property(get_comp(proj, "TestComp").layers[0], "ADBE Opacity")
            return [kf._ldat_item.tobytes()[6:8] for kf in prop.keyframes]

        assert key_flag_bytes(out) == key_flag_bytes(
            SAMPLES_DIR / "keyframe_labels.aep"
        )

    def test_modify_keyframe_roving(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "keyframe_1D.aep").project
        comp = get_comp(project, "keyframe_bezier_ease_in_out_1D")
        layer = comp.layers[0]
        prop = _find_property(layer, "ADBE Opacity")
        assert len(prop.keyframes) >= 2
        # Roving can only meaningfully be set on middle keyframes
        if len(prop.keyframes) >= 3:
            prop.keyframes[1].roving = True
            out = tmp_path / "modified_kf_roving.aep"
            project.save(out)

            project2 = parse_aep(out).project
            comp2 = get_comp(project2, "keyframe_bezier_ease_in_out_1D")
            prop2 = _find_property(comp2.layers[0], "ADBE Opacity")
            assert prop2.keyframes[1].roving is True


class TestRoundtripKeyframeInterpolationType:
    """Roundtrip: modify Keyframe interpolation type."""

    def test_change_interpolation_to_hold(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "keyframe_interpolation.aep").project
        comp = get_comp(project, "keyframe_LINEAR")
        layer = comp.layers[0]
        prop = _find_property(layer, "ADBE Position")
        assert len(prop.keyframes) >= 2
        assert (
            prop.keyframes[0].out_interpolation_type == KeyframeInterpolationType.LINEAR
        )

        prop.keyframes[0].out_interpolation_type = KeyframeInterpolationType.HOLD
        out = tmp_path / "modified_kf_interp.aep"
        project.save(out)

        project2 = parse_aep(out).project
        prop2 = _find_property(
            get_comp(project2, "keyframe_LINEAR").layers[0], "ADBE Position"
        )
        assert (
            prop2.keyframes[0].out_interpolation_type == KeyframeInterpolationType.HOLD
        )

    def test_change_in_interpolation(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "keyframe_interpolation.aep").project
        comp = get_comp(project, "keyframe_BEZIER")
        layer = comp.layers[0]
        prop = _find_property(layer, "ADBE Position")
        assert len(prop.keyframes) >= 2

        prop.keyframes[1].in_interpolation_type = KeyframeInterpolationType.LINEAR
        out = tmp_path / "modified_kf_in_interp.aep"
        project.save(out)

        project2 = parse_aep(out).project
        prop2 = _find_property(
            get_comp(project2, "keyframe_BEZIER").layers[0], "ADBE Position"
        )
        assert (
            prop2.keyframes[1].in_interpolation_type == KeyframeInterpolationType.LINEAR
        )


class TestRoundtripExpression:
    """Roundtrip: modify Property.expression and verify save/reload."""

    def test_change_expression(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "expression.aep").project
        comp = get_comp(project, "expression_enabled")
        layer = comp.layers[0]
        # Find any property with a non-empty expression
        prop = None
        for p in layer.transform:
            if p.expression:
                prop = p
                break
        assert prop is not None, "No property with expression found"
        match_name = prop.match_name

        prop.expression = "wiggle(5, 50)"
        out = tmp_path / "modified_expr.aep"
        project.save(out)

        project2 = parse_aep(out).project
        prop2 = _find_property(
            get_comp(project2, "expression_enabled").layers[0], match_name
        )
        assert prop2.expression == "wiggle(5, 50)"


class TestRoundtripShapeClosed:
    """Roundtrip: toggle Shape.closed and verify save/reload."""

    def test_open_closed_mask(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "mask.aep").project
        comp = get_comp(project, "is_mask_true")
        layer = comp.layers[0]
        mask = layer.masks[0]
        assert isinstance(mask, MaskPropertyGroup)
        mask_path = mask.property("ADBE Mask Shape")
        shape = mask_path.value
        assert shape.closed is True

        shape.closed = False
        out = tmp_path / "mask_opened.aep"
        project.save(out)

        project2 = parse_aep(out).project
        comp2 = get_comp(project2, "is_mask_true")
        mask2 = comp2.layers[0].masks[0]
        mask_path2 = mask2.property("ADBE Mask Shape")
        assert mask_path2.value.closed is False

    def test_close_open_mask(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "mask.aep").project
        comp = get_comp(project, "is_mask_true")
        layer = comp.layers[0]
        mask = layer.masks[0]
        mask_path = mask.property("ADBE Mask Shape")
        shape = mask_path.value

        # Open the mask
        shape.closed = False
        out = tmp_path / "step1.aep"
        project.save(out)

        # Re-close it
        project2 = parse_aep(out).project
        comp2 = get_comp(project2, "is_mask_true")
        mask2 = comp2.layers[0].masks[0]
        mask_path2 = mask2.property("ADBE Mask Shape")
        mask_path2.value.closed = True
        out2 = tmp_path / "step2.aep"
        project2.save(out2)

        project3 = parse_aep(out2).project
        comp3 = get_comp(project3, "is_mask_true")
        mask3 = comp3.layers[0].masks[0]
        mask_path3 = mask3.property("ADBE Mask Shape")
        assert mask_path3.value.closed is True


class TestRoundtripMaskShapeOnEachLayerKind:
    """A mask shape written on a source-less layer stays in pixels.

    `mask_shape_and_text_layers.aep` holds a solid, a shape layer and a text
    layer with a mask each. AE 2026 opens py-aep's save with the written
    vertices on all three; dividing a source-less layer's shape by the size
    AE reports for it (the comp's) read back as [-0.0156, -0.0278].
    """

    @pytest.mark.parametrize("layer_name", ["solid", "shape", "text"])
    def test_written_vertices_read_back(self, tmp_path: Path, layer_name: str) -> None:
        vertices = [[-10.0, -10.0], [30.0, -10.0], [30.0, 20.0], [-10.0, 20.0]]
        project = parse_project_fresh(SAMPLES_DIR / "mask_shape_and_text_layers.aep")
        layer = next(
            ly for c in project.compositions for ly in c.layers if ly.name == layer_name
        )
        assert layer.masks is not None
        layer.masks[0]["ADBE Mask Shape"].value = Shape(vertices=vertices)
        out = tmp_path / "masks.aep"
        project.save(out)

        reopened = next(
            ly
            for c in parse_aep(out).project.compositions
            for ly in c.layers
            if ly.name == layer_name
        )
        assert reopened.masks is not None
        shape = reopened.masks[0]["ADBE Mask Shape"].value
        for vertex, want in zip(shape.vertices, vertices):
            assert vertex == pytest.approx(want, abs=1e-4)


class TestRoundtripKeyframeEase:
    """Roundtrip: modify KeyframeEase speed/influence."""

    def test_change_bezier_ease(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "keyframe_interpolation.aep").project
        comp = get_comp(project, "keyframe_BEZIER")
        layer = comp.layers[0]
        prop = _find_property(layer, "ADBE Position")
        assert prop is not None
        assert len(prop.keyframes) >= 2

        kf = prop.keyframes[0]
        assert len(kf.out_temporal_ease) >= 1
        kf.out_temporal_ease[0].speed = 42.0
        kf.out_temporal_ease[0].influence = 75.0

        out = tmp_path / "modified_ease.aep"
        project.save(out)

        project2 = parse_aep(out).project
        prop2 = _find_property(
            get_comp(project2, "keyframe_BEZIER").layers[0], "ADBE Position"
        )
        assert prop2 is not None
        assert abs(prop2.keyframes[0].out_temporal_ease[0].speed - 42.0) < 0.01
        assert abs(prop2.keyframes[0].out_temporal_ease[0].influence - 75.0) < 0.01


class TestValidateKeyframeEaseInfluence:
    """Validation tests for KeyframeEase.influence bounds (0.0-100.0).

    The old lower bound of 0.1 was AE's *dialog* minimum, not the field's
    range. AE itself writes below it: separating a dimension-separated
    Position stores `1/dt` percent per side, which is 0.0833 for a 12 s
    segment (measured on AE 2026), and AE's files carry a plain 0.0 on the
    inert outer side of an endpoint keyframe. Bounding by the UI limit
    rejected values AE stores.
    """

    def test_influence_rejects_below_min(self) -> None:
        project = parse_aep(SAMPLES_DIR / "keyframe_interpolation.aep").project
        comp = get_comp(project, "keyframe_BEZIER")
        layer = comp.layers[0]
        prop = _find_property(layer, "ADBE Position")
        assert prop is not None
        kf = prop.keyframes[0]
        with pytest.raises(ValueError, match="must be"):
            kf.out_temporal_ease[0].influence = -0.1

    def test_influence_accepts_what_ae_writes_for_a_long_segment(self) -> None:
        """AE stores 1/12 percent when separating across a 12 s segment."""
        project = parse_aep(SAMPLES_DIR / "keyframe_interpolation.aep").project
        comp = get_comp(project, "keyframe_BEZIER")
        prop = _find_property(comp.layers[0], "ADBE Position")
        assert prop is not None
        prop.keyframes[0].out_temporal_ease[0].influence = 1.0 / 12.0
        assert prop.keyframes[0].out_temporal_ease[0].influence == pytest.approx(
            1.0 / 12.0
        )

    def test_influence_rejects_above_max(self) -> None:
        project = parse_aep(SAMPLES_DIR / "keyframe_interpolation.aep").project
        comp = get_comp(project, "keyframe_BEZIER")
        layer = comp.layers[0]
        prop = _find_property(layer, "ADBE Position")
        assert prop is not None
        kf = prop.keyframes[0]
        with pytest.raises(ValueError, match="must be"):
            kf.out_temporal_ease[0].influence = 100.1


class TestRoundtripPropertyValue:
    """Roundtrip: modify Property.value and verify save/reload."""

    def test_change_scalar_value(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "is_modified_false.aep").project
        layer = project.compositions[0].layers[0]
        prop = _find_property(layer, "ADBE Rotate X")
        assert prop is not None
        assert prop._cdat is not None

        prop.value = 45.0
        out = tmp_path / "modified_rotate.aep"
        project.save(out)

        project2 = parse_aep(out).project
        prop2 = _find_property(project2.compositions[0].layers[0], "ADBE Rotate X")
        assert abs(prop2.value - 45.0) < 0.01

    def test_change_multidim_value(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "is_modified_false.aep").project
        layer = project.compositions[0].layers[0]
        prop = _find_property(layer, "ADBE Orientation")
        assert prop is not None
        assert prop._cdat is not None

        prop.value = [10.0, 20.0, 30.0]
        out = tmp_path / "modified_orientation.aep"
        project.save(out)

        project2 = parse_aep(out).project
        prop2 = _find_property(project2.compositions[0].layers[0], "ADBE Orientation")
        assert abs(prop2.value[0] - 10.0) < 0.01
        assert abs(prop2.value[1] - 20.0) < 0.01
        assert abs(prop2.value[2] - 30.0) < 0.01


class TestRoundtripExpressionCreate:
    """Roundtrip: add an expression to a property that had none."""

    def test_create_expression_on_empty(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "is_modified_false.aep").project
        layer = project.compositions[0].layers[0]
        prop = _find_property(layer, "ADBE Rotate Z")
        assert prop is not None
        assert prop.expression == ""
        assert prop._expression_utf8 is None

        prop.expression = "time * 90"
        assert prop._expression_utf8 is not None
        out = tmp_path / "new_expression.aep"
        project.save(out)

        project2 = parse_aep(out).project
        prop2 = _find_property(project2.compositions[0].layers[0], "ADBE Rotate Z")
        assert prop2.expression == "time * 90"

    def test_create_expression_sets_tdb4_marker(self) -> None:
        """Setting an expression must set AE's tdb4 expression-present
        marker. Without it AE silently DROPS the expression on open
        (verified against AE 2026); the py-only round-trip cannot catch
        that because py reads the Utf8 regardless of the marker.
        """
        project = parse_aep(SAMPLES_DIR / "is_modified_false.aep").project
        prop = _find_property(project.compositions[0].layers[0], "ADBE Rotate Z")
        assert prop is not None
        assert prop._tdb4.has_expression is False

        prop.expression = "time * 90"
        assert prop._tdb4.has_expression is True

        # Clearing removes the chunk and the marker again.
        prop.expression = ""
        assert prop._expression_utf8 is None
        assert prop._tdb4.has_expression is False


class TestRoundtripExpressionEnabled:
    """Roundtrip: toggle Property.expression_enabled."""

    def test_disable_expression(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "expression.aep").project
        comp = get_comp(project, "expression_enabled")
        layer = comp.layers[0]
        prop = None
        for p in layer.transform:
            if p.expression and p.expression_enabled:
                prop = p
                break
        assert prop is not None
        match_name = prop.match_name

        prop.expression_enabled = False
        out = tmp_path / "disabled_expr.aep"
        project.save(out)

        project2 = parse_aep(out).project
        prop2 = _find_property(
            get_comp(project2, "expression_enabled").layers[0], match_name
        )
        assert prop2.expression_enabled is False
        assert prop2.expression != ""

    def test_enable_expression(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "expression.aep").project
        comp = get_comp(project, "expression_disabled")
        layer = comp.layers[0]
        prop = None
        for p in layer.transform:
            if p.expression and not p.expression_enabled:
                prop = p
                break
        assert prop is not None
        match_name = prop.match_name

        prop.expression_enabled = True
        out = tmp_path / "enabled_expr.aep"
        project.save(out)

        project2 = parse_aep(out).project
        prop2 = _find_property(
            get_comp(project2, "expression_disabled").layers[0], match_name
        )
        assert prop2.expression_enabled is True

    def test_set_expression_enables_disabled(self, tmp_path: Path) -> None:
        # Assigning an expression to a property whose expression was DISABLED
        # must enable it (AE semantics) and clear the tdb4 disabled bit, so it
        # never persists the contradictory "has expression + disabled" state.
        project = parse_aep(SAMPLES_DIR / "expression.aep").project
        comp = get_comp(project, "expression_disabled")
        layer = comp.layers[0]
        prop = None
        for p in layer.transform:
            if p.expression and not p.expression_enabled:
                prop = p
                break
        assert prop is not None
        match_name = prop.match_name

        prop.expression = "100"
        assert prop.expression_enabled is True
        assert prop._tdb4._expr_flags == 0

        out = tmp_path / "reenabled_expr.aep"
        project.save(out)
        prop2 = _find_property(
            get_comp(parse_aep(out).project, "expression_disabled").layers[0],
            match_name,
        )
        assert prop2.expression == "100"
        assert prop2.expression_enabled is True


class TestRoundtripRotoBezier:
    """Roundtrip: toggle MaskPropertyGroup.roto_bezier."""

    def test_disable_roto_bezier(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "mask_rotobezier_on.aep").project
        layer = project.compositions[0].layers[0]
        mask = layer.masks[0]
        assert isinstance(mask, MaskPropertyGroup)
        assert mask.roto_bezier is True

        mask.roto_bezier = False
        out = tmp_path / "modified_roto.aep"
        project.save(out)

        project2 = parse_aep(out).project
        mask2 = project2.compositions[0].layers[0].masks[0]
        assert isinstance(mask2, MaskPropertyGroup)
        assert mask2.roto_bezier is False


class TestKeyedEffectPointArcMetric:
    """Keying a point stored normalized to its layer stamps how AE measures
    its motion path - the layer's display aspect and the normalized-point
    accuracy - and AE plays the stored values, so a path keyed by py_aep has
    to equal AE's own keying (AE 2026: Gradient Ramp and Point Control on a
    3000x200 solid, effect_point_static.aep holding the never-keyed Ramp)."""

    AEP = SAMPLES_DIR / "effect_point_static.aep"
    KEYS = ((0.0, [100.0, 50.0]), (1.0, [2900.0, 150.0]), (2.0, [1500.0, 20.0]))
    # AE 2026 valueAtTime after setting the same three keys.
    AE_VALUES = {
        0.125: [450.000162621298, 62.5000058079035],
        0.375: [1149.99974230726, 87.4999907966879],
        1.25: [2549.99949578272, 117.499953179824],
        1.625: [2024.99987115363, 68.7499880356941],
    }

    @staticmethod
    def _effects(project: Project) -> PropertyGroup:
        comp = next(c for c in project.compositions if c.name == "MASK_LAYER_SPACE")
        layer = next(lyr for lyr in comp.layers if lyr.name == "solid_3000x200")
        return layer["ADBE Effect Parade"]

    @pytest.mark.parametrize("match_name", ["ADBE Ramp", "ADBE Point Control"])
    def test_keyed_point_plays_like_ae(self, match_name: str, tmp_path: Path) -> None:
        app = parse_aep(self.AEP)
        effects = self._effects(app.project)
        if match_name == "ADBE Point Control":
            effects.add_property(match_name)
        point = effects.properties[-1][f"{match_name}-0001"]
        assert point._tdb4.pixel_aspect == 1.0  # never keyed
        for time, value in self.KEYS:
            point.set_value_at_time(time, value)
        assert point._tdb4.pixel_aspect == 15.0
        assert point._tdb4._arc_accuracy == NORMALIZED_ARC_ACCURACY
        out = tmp_path / "keyed.aep"
        app.project.save(out)
        point = self._effects(parse_aep(out).project).properties[-1][
            f"{match_name}-0001"
        ]
        for time, expected in self.AE_VALUES.items():
            assert point.value_at_time(time) == pytest.approx(expected, abs=1e-9)


class TestRoundtripDimensionsSeparated:
    """Roundtrip: toggle Property.dimensions_separated and verify save/reload."""

    def test_separate_dimensions(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "transform_separated.aep").project
        layer = project.compositions[0].layers[0]
        prop = _find_property(layer, "ADBE Position")
        assert prop is not None
        assert prop.dimensions_separated is True

        prop.dimensions_separated = False
        out = tmp_path / "unseparated.aep"
        project.save(out)

        project2 = parse_aep(out).project
        prop2 = _find_property(project2.compositions[0].layers[0], "ADBE Position")
        assert prop2.dimensions_separated is False

    def test_unseparate_dimensions(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "transform_separated.aep").project
        layer = project.compositions[0].layers[0]
        prop = _find_property(layer, "ADBE Position")
        assert prop is not None
        assert prop.dimensions_separated is True

        prop.dimensions_separated = False
        out = tmp_path / "unseparated.aep"
        project.save(out)

        project2 = parse_aep(out).project
        prop2 = _find_property(project2.compositions[0].layers[0], "ADBE Position")
        assert prop2.dimensions_separated is False


class TestPropertyRemove:
    """Tests for PropertyBase.remove()."""

    AEP = SAMPLES_DIR / "2_gaussian.aep"

    def test_remove_effect(self) -> None:
        """Remove an effect and verify the model updates."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        assert len(layer.effects.properties) == 2
        first_name = layer.effects.properties[0].name
        layer.effects.properties[1].remove()
        assert len(layer.effects.properties) == 1
        assert layer.effects.properties[0].name == first_name

    def test_remove_roundtrip(self, tmp_path: Path) -> None:
        """Remove an effect, save, reload and verify."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        layer.effects.properties[0].remove()
        out = tmp_path / "out.aep"
        app.project.save(out)
        app2 = parse_aep(out)
        layer2 = app2.project.compositions[0].layers[0]
        assert layer2.effects is not None
        assert len(layer2.effects.properties) == 1
        assert layer2.effects.properties[0].name == "Gaussian Blur 2"

    def test_remove_non_indexed_raises(self) -> None:
        """Removing from a non-indexed group raises ValueError."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        transform = [
            p for p in layer.properties if p.match_name == "ADBE Transform Group"
        ][0]
        position = [p for p in transform.properties if p.match_name == "ADBE Position"][
            0
        ]
        with pytest.raises(ValueError, match="non-indexed"):
            position.remove()

    def test_remove_all_effects(self) -> None:
        """Remove all effects leaves an empty parade."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        effects = layer.effects
        assert effects is not None
        effects.properties[1].remove()
        effects.properties[0].remove()
        assert len(effects.properties) == 0
        # The parade stays reachable but empty (and falsy)
        assert layer.effects is effects
        assert not layer.effects

    def test_remove_all_roundtrip(self, tmp_path: Path) -> None:
        """Remove all effects, save, reload and verify."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        effects = layer.effects
        assert effects is not None
        effects.properties[1].remove()
        effects.properties[0].remove()
        out = tmp_path / "out.aep"
        app.project.save(out)
        app2 = parse_aep(out)
        layer2 = app2.project.compositions[0].layers[0]
        # After removing all, the parade is still reachable but empty
        assert layer2.effects is not None
        assert len(layer2.effects) == 0


class TestPropertyMoveTo:
    """Tests for PropertyBase.move_to()."""

    AEP = SAMPLES_DIR / "2_gaussian.aep"

    def test_move_to_basic(self) -> None:
        """Swap the order of two effects."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        first_name = layer.effects.properties[0].name
        second_name = layer.effects.properties[1].name
        # Move second to position 0
        layer.effects.properties[1].move_to(0)
        assert layer.effects.properties[0].name == second_name
        assert layer.effects.properties[1].name == first_name

    def test_move_to_roundtrip(self, tmp_path: Path) -> None:
        """Move effects around, save and reload."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        second_name = layer.effects.properties[1].name
        layer.effects.properties[1].move_to(0)
        out = tmp_path / "out.aep"
        app.project.save(out)
        app2 = parse_aep(out)
        layer2 = app2.project.compositions[0].layers[0]
        assert layer2.effects is not None
        assert layer2.effects.properties[0].name == second_name

    def test_move_to_same_index(self) -> None:
        """Moving to current position is a no-op."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        first_name = layer.effects.properties[0].name
        layer.effects.properties[0].move_to(0)
        assert layer.effects.properties[0].name == first_name

    def test_move_to_invalid_raises(self) -> None:
        """Invalid index raises IndexError."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        with pytest.raises(IndexError):
            layer.effects.properties[0].move_to(5)


class TestPropertyDuplicate:
    """Tests for PropertyBase.duplicate()."""

    AEP = SAMPLES_DIR / "2_gaussian.aep"

    def test_duplicate_effect(self) -> None:
        """Duplicate creates a new effect after the original."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        original = layer.effects.properties[0]
        new_prop = original.duplicate()
        assert len(layer.effects.properties) == 3
        assert layer.effects.properties[1] is new_prop
        assert new_prop.match_name == original.match_name

    def test_duplicate_roundtrip(self, tmp_path: Path) -> None:
        """Duplicate, save and reload."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        layer.effects.properties[0].duplicate()
        out = tmp_path / "out.aep"
        app.project.save(out)
        app2 = parse_aep(out)
        layer2 = app2.project.compositions[0].layers[0]
        assert layer2.effects is not None
        assert len(layer2.effects.properties) == 3
        # First and second should have same match name
        assert (
            layer2.effects.properties[0].match_name
            == layer2.effects.properties[1].match_name
        )

    def test_duplicate_non_indexed_raises(self) -> None:
        """Duplicating a non-indexed property raises ValueError."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        transform = [
            p for p in layer.properties if p.match_name == "ADBE Transform Group"
        ][0]
        position = [p for p in transform.properties if p.match_name == "ADBE Position"][
            0
        ]
        with pytest.raises(ValueError, match="non-indexed"):
            position.duplicate()

    def test_duplicate_preserves_values(self) -> None:
        """Duplicated effect has the same param values."""
        app = parse_aep(SAMPLES_DIR / "2_gaussian_20_30.aep")
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        original = layer.effects.properties[0]
        new_prop = original.duplicate()
        # Both should be PropertyGroups (effects)
        assert isinstance(new_prop, PropertyGroup)
        assert isinstance(original, PropertyGroup)
        # Check blurriness value matches
        orig_blur = [
            p for p in original.properties if p.match_name == "ADBE Gaussian Blur-0001"
        ]
        new_blur = [
            p for p in new_prop.properties if p.match_name == "ADBE Gaussian Blur-0001"
        ]
        if orig_blur and new_blur:
            assert orig_blur[0].value == new_blur[0].value

    def test_remove_then_duplicate(self, tmp_path: Path) -> None:
        """Remove all, duplicate last remaining, verify clean state."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        # Remove second
        layer.effects.properties[1].remove()
        assert len(layer.effects.properties) == 1
        # Duplicate remaining
        layer.effects.properties[0].duplicate()
        assert len(layer.effects.properties) == 2
        out = tmp_path / "out.aep"
        app.project.save(out)
        app2 = parse_aep(out)
        layer2 = app2.project.compositions[0].layers[0]
        assert layer2.effects is not None
        assert len(layer2.effects.properties) == 2


class TestMaskMutations:
    """Mutations on mask atoms, which span three chunks in the parade
    (`tdmn` + `mkif` + `tdgp`) instead of the usual `(tdmn, body)` pair."""

    AEP = SAMPLES_DIR / "mask.aep"

    @staticmethod
    def _parade_chunk_types(parade: PropertyGroup) -> list[str]:
        assert parade._tdgp is not None
        return [
            getattr(c, "list_type", None) or c.chunk_type for c in parade._tdgp.chunks
        ]

    def test_remove_mask_deletes_full_span(self) -> None:
        """remove() deletes tdmn, mkif and tdgp - no orphaned chunks."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        masks = layer.masks
        assert masks is not None
        assert len(masks.properties) == 2
        masks.properties[0].remove()
        assert len(masks.properties) == 1
        assert self._parade_chunk_types(masks) == [
            "tdsb",
            "tdsn",
            "tdmn",
            "mkif",
            "tdgp",
            "tdmn",
        ]

    def test_remove_mask_roundtrip(self, tmp_path: Path) -> None:
        """Remove a mask, save, reload and verify."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.masks is not None
        layer.masks.properties[0].remove()
        out = tmp_path / "out.aep"
        app.project.save(out)
        layer2 = parse_aep(out).project.compositions[0].layers[0]
        assert layer2.masks is not None
        assert len(layer2.masks.properties) == 1
        assert layer2.masks.properties[0].name == "Mask 2"

    def test_duplicate_mask(self) -> None:
        """Duplicate clones the mkif and rebuilds a MaskPropertyGroup."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        masks = layer.masks
        assert masks is not None
        original = masks.properties[0]
        assert isinstance(original, MaskPropertyGroup)
        new_prop = masks.properties[0].duplicate()
        assert len(masks.properties) == 3
        assert masks.properties[1] is new_prop
        assert isinstance(new_prop, MaskPropertyGroup)
        assert new_prop.is_mask
        assert new_prop.mask_mode == original.mask_mode
        assert new_prop.inverted == original.inverted
        # AE assigns the duplicate a fresh per-layer mask id (max+1) and the
        # matching "<base> <new_id>" name, not the source's id/name (verified
        # in AE 2026: duplicating "Mask 1" of ["Mask 1","Mask 2"] -> "Mask 3").
        assert original._mkif.mask_id == 1
        assert new_prop._mkif.mask_id == 3
        assert new_prop.name == "Mask 3"
        # The clone's mkif is an independent chunk.
        new_prop.inverted = not original.inverted
        assert new_prop.inverted != original.inverted

    def test_duplicate_mask_synthesizes_children(self) -> None:
        """The duplicate re-fills synthesized children like a fresh parse."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.masks is not None
        new_prop = layer.masks.properties[0].duplicate()
        assert isinstance(new_prop, MaskPropertyGroup)
        assert [c.name for c in new_prop.properties] == [
            "Mask Path",
            "Mask Feather",
            "Mask Opacity",
            "Mask Expansion",
        ]

    def test_duplicate_mask_roundtrip(self, tmp_path: Path) -> None:
        """Duplicate a mask, save, reload and verify."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.masks is not None
        layer.masks.properties[0].duplicate()
        out = tmp_path / "out.aep"
        app.project.save(out)
        layer2 = parse_aep(out).project.compositions[0].layers[0]
        assert layer2.masks is not None
        assert len(layer2.masks.properties) == 3
        assert all(isinstance(m, MaskPropertyGroup) for m in layer2.masks.properties)
        # AE inserts the copy after the source and names it "Mask 3" (max id
        # + 1), with a matching unique mask id - not a duplicate "Mask 1"/id 1.
        assert [m.name for m in layer2.masks.properties] == [
            "Mask 1",
            "Mask 3",
            "Mask 2",
        ]
        ids = [m._mkif.mask_id for m in layer2.masks.properties]
        assert ids == [1, 3, 2]
        assert len(set(ids)) == len(ids)

    def test_duplicate_renamed_mask(self) -> None:
        """A renamed mask's duplicate keeps the base name + a fresh number.

        AE 2026: duplicating "Eyes" (when ids [1, 2] exist) yields "Eyes 3"
        with mask id 3 - the source's base name plus the new max+1 id.
        """
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.masks is not None
        layer.masks.properties[0].name = "Eyes"
        new_prop = layer.masks.properties[0].duplicate()
        assert isinstance(new_prop, MaskPropertyGroup)
        assert new_prop.name == "Eyes 3"
        assert new_prop._mkif.mask_id == 3

    def test_move_mask_roundtrip(self, tmp_path: Path) -> None:
        """Move a mask, save, reload and verify the order."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.masks is not None
        layer.masks.properties[1].move_to(0)
        assert [m.name for m in layer.masks.properties] == ["Mask 2", "Mask 1"]
        out = tmp_path / "out.aep"
        app.project.save(out)
        layer2 = parse_aep(out).project.compositions[0].layers[0]
        assert layer2.masks is not None
        assert [m.name for m in layer2.masks.properties] == ["Mask 2", "Mask 1"]


class TestAddProperty:
    """Tests for PropertyGroup.add_property() (mask atoms)."""

    AEP = SAMPLES_DIR / "mask.aep"
    NO_MASK_AEP = (
        Path(__file__).parent.parent.parent
        / "samples"
        / "models"
        / "layer"
        / "gray_solid_1_above.aep"
    )

    def test_add_mask_to_existing_parade(self) -> None:
        """Adding a mask appends a default atom to the parade."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        masks = layer.masks
        assert masks is not None
        new_mask = masks.add_property("ADBE Mask Atom")
        assert isinstance(new_mask, MaskPropertyGroup)
        assert len(masks.properties) == 3
        assert masks.properties[2] is new_mask
        assert new_mask.name == "Mask 3"
        assert new_mask.is_mask
        assert new_mask.mask_mode == MaskMode.ADD
        assert new_mask.inverted is False
        assert new_mask._mkif.mask_id == 3

    def test_add_mask_names_past_the_highest_mask_number(self) -> None:
        """AE numbers a new mask's name past the highest "Mask N" name, not
        by its id (AE 2026)."""
        app = parse_aep(self.AEP)
        masks = app.project.compositions[0].layers[0].masks
        assert masks is not None
        masks.properties[1].name = "stored"
        new_mask = masks.add_property("ADBE Mask Atom")
        assert isinstance(new_mask, MaskPropertyGroup)
        assert (new_mask.name, new_mask._mkif.mask_id) == ("Mask 2", 3)

        app = parse_aep(self.AEP)
        masks = app.project.compositions[0].layers[0].masks
        assert masks is not None
        masks.properties[1].name = "Mask 3"
        new_mask = masks.add_property("ADBE Mask Atom")
        assert isinstance(new_mask, MaskPropertyGroup)
        assert (new_mask.name, new_mask._mkif.mask_id) == ("Mask 4", 3)

    def test_expression_on_path_less_mask_writes_default_path(
        self, tmp_path: Path
    ) -> None:
        """An expression on a fresh mask's path makes AE write the default
        full-frame path (`om-s` with its `omks`); a bare `tdbs` placeholder
        is "file is damaged" (AE 2026)."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.masks is not None
        mask = layer.masks.add_property("ADBE Mask Atom")
        mask["ADBE Mask Shape"].expression = "value"
        out = tmp_path / "out.aep"
        app.project.save(out)
        layer2 = parse_aep(out).project.compositions[0].layers[0]
        assert layer2.masks is not None
        mask2 = layer2.masks.properties[-1]
        assert mask2._tdgp is not None
        oms = next(
            c for c in mask2._tdgp.chunks if getattr(c, "list_type", None) == "om-s"
        )
        assert [getattr(c, "list_type", None) for c in oms.chunks] == ["tdbs", "omks"]
        path = mask2["ADBE Mask Shape"]
        assert path.expression == "value"
        w, h = layer2._mask_scale
        assert path.value.vertices == [[0.0, 0.0], [0.0, h], [w, h], [w, 0.0]]

    def test_add_mask_by_display_name(self) -> None:
        """The display name `Mask` resolves to the mask atom match name."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.masks is not None
        new_mask = layer.masks.add_property("Mask")
        assert new_mask.match_name == "ADBE Mask Atom"

    def test_add_mask_synthesizes_children(self) -> None:
        """A new mask exposes the four canonical children, like AE."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.masks is not None
        new_mask = layer.masks.add_property("ADBE Mask Atom")
        assert isinstance(new_mask, MaskPropertyGroup)
        assert [c.name for c in new_mask.properties] == [
            "Mask Path",
            "Mask Feather",
            "Mask Opacity",
            "Mask Expansion",
        ]

    def test_add_mask_writes_minimal_chunks(self) -> None:
        """AE writes no Mask Shape subtree for a fresh mask - just
        `tdmn + mkif + tdgp[tdsb, tdsn, group end]`."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.masks is not None
        new_mask = layer.masks.add_property("ADBE Mask Atom")
        assert isinstance(new_mask, MaskPropertyGroup)
        assert new_mask._tdgp is not None
        assert [
            getattr(c, "list_type", None) or c.chunk_type for c in new_mask._tdgp.chunks
        ] == ["tdsb", "tdsn", "tdmn"]
        assert not new_mask._tdgp.synthetic

    def test_add_mask_roundtrip(self, tmp_path: Path) -> None:
        """Add a mask, save, reload and verify."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.masks is not None
        layer.masks.add_property("ADBE Mask Atom")
        out = tmp_path / "out.aep"
        app.project.save(out)
        layer2 = parse_aep(out).project.compositions[0].layers[0]
        assert layer2.masks is not None
        assert [m.name for m in layer2.masks.properties] == [
            "Mask 1",
            "Mask 2",
            "Mask 3",
        ]
        mask3 = layer2.masks.properties[2]
        assert isinstance(mask3, MaskPropertyGroup)
        assert mask3.mask_mode == MaskMode.ADD
        assert mask3._mkif.mask_id == 3
        assert [c.name for c in mask3.properties] == [
            "Mask Path",
            "Mask Feather",
            "Mask Opacity",
            "Mask Expansion",
        ]

    def test_add_first_mask_materializes_parade(self, tmp_path: Path) -> None:
        """Adding to a layer with no masks materializes the synthetic
        parade at the canonical position (before Transform Group)."""
        app = parse_aep(self.NO_MASK_AEP)
        layer = app.project.compositions[0].layers[0]
        assert not layer.masks
        parade = layer["ADBE Mask Parade"]
        assert isinstance(parade, PropertyGroup)
        assert not parade._is_live()
        new_mask = parade.add_property("ADBE Mask Atom")
        assert parade._is_live()
        assert new_mask.name == "Mask 1"
        assert layer.masks is parade
        out = tmp_path / "out.aep"
        app.project.save(out)
        layer2 = parse_aep(out).project.compositions[0].layers[0]
        assert layer2.masks is not None
        assert [m.name for m in layer2.masks.properties] == ["Mask 1"]
        # Parade must be written before the Transform Group, as AE does.
        chunks = layer2._tdgp.chunks
        parade_idx = next(
            i
            for i, c in enumerate(chunks)
            if c.chunk_type == "tdmn"
            and getattr(c, "value", None) == "ADBE Mask Parade"
            and not c.synthetic
        )
        transform_idx = next(
            i
            for i, c in enumerate(chunks)
            if c.chunk_type == "tdmn"
            and getattr(c, "value", None) == "ADBE Transform Group"
        )
        assert parade_idx < transform_idx

    def test_add_mask_then_mutate(self, tmp_path: Path) -> None:
        """A new mask accepts attribute writes that survive a reload."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.masks is not None
        new_mask = layer.masks.add_property("ADBE Mask Atom")
        assert isinstance(new_mask, MaskPropertyGroup)
        new_mask.inverted = True
        new_mask.mask_mode = MaskMode.SUBTRACT
        out = tmp_path / "out.aep"
        app.project.save(out)
        layer2 = parse_aep(out).project.compositions[0].layers[0]
        assert layer2.masks is not None
        mask3 = layer2.masks.properties[2]
        assert isinstance(mask3, MaskPropertyGroup)
        assert mask3.inverted is True
        assert mask3.mask_mode == MaskMode.SUBTRACT

    def test_add_mask_color_cycles(self) -> None:
        """Outline colors cycle deterministically by creation index."""
        app = parse_aep(self.NO_MASK_AEP)
        layer = app.project.compositions[0].layers[0]
        parade = layer["ADBE Mask Parade"]
        assert isinstance(parade, PropertyGroup)
        colors = set()
        for _ in range(3):
            mask = parade.add_property("ADBE Mask Atom")
            assert isinstance(mask, MaskPropertyGroup)
            colors.add(tuple(mask.color))
        assert len(colors) == 3

    def test_add_mask_id_no_collision_after_remove(self) -> None:
        """A mask added after a mid-parade removal gets a fresh id and name
        (highest existing + 1), never colliding with a surviving mask."""
        app = parse_aep(self.AEP)  # mask.aep: Mask 1 (id 1), Mask 2 (id 2)
        masks = app.project.compositions[0].layers[0].masks
        assert masks is not None
        m3 = masks.add_property("ADBE Mask Atom")
        assert isinstance(m3, MaskPropertyGroup)
        assert m3._mkif.mask_id == 3
        # Remove the middle mask, then add another: count+1 would reuse id 3.
        masks.properties[1].remove()
        m_new = masks.add_property("ADBE Mask Atom")
        assert isinstance(m_new, MaskPropertyGroup)
        ids = [
            m._mkif.mask_id
            for m in masks.properties
            if isinstance(m, MaskPropertyGroup)
        ]
        names = [m.name for m in masks.properties]
        assert len(set(ids)) == len(ids), f"duplicate mask ids: {ids}"
        assert len(set(names)) == len(names), f"duplicate mask names: {names}"
        assert m_new._mkif.mask_id == 4  # max(1, 3) + 1, not count(2) + 1
        assert m_new.name == "Mask 4"

    def test_add_mask_roto_bezier_materializes(self, tmp_path: Path) -> None:
        """Enabling rotoBezier on a freshly added mask materializes the
        default full-frame Mask Shape AE writes (mirroring AE, which has
        no Mask Shape subtree until rotoBezier/path is set) and round-trips."""
        from py_aep.models.properties.shape import Shape

        app = parse_aep(self.NO_MASK_AEP)
        parade = app.project.compositions[0].layers[0]["ADBE Mask Parade"]
        assert isinstance(parade, PropertyGroup)
        mask = parade.add_property("ADBE Mask Atom")
        assert isinstance(mask, MaskPropertyGroup)
        assert mask.roto_bezier is False
        mask.roto_bezier = True
        assert mask.roto_bezier is True
        # The Mask Path now exposes the default full-frame rectangle (4
        # bezier vertices), not None, and exactly one Mask Shape is written.
        mask_path = next(
            p for p in mask.properties if p.match_name == "ADBE Mask Shape"
        )
        assert isinstance(mask_path, Property)
        assert isinstance(mask_path.value, Shape)
        assert len(mask_path.value.vertices) == 4
        assert (
            sum(
                1
                for c in mask._tdgp.chunks
                if getattr(c, "value", None) == "ADBE Mask Shape"
            )
            == 1
        )
        out = tmp_path / "out.aep"
        app.project.save(out)
        m2 = parse_aep(out).project.compositions[0].layers[0].masks.properties[-1]
        assert isinstance(m2, MaskPropertyGroup)
        assert m2.roto_bezier is True
        mp2 = next(p for p in m2.properties if p.match_name == "ADBE Mask Shape")
        assert isinstance(mp2, Property)
        assert isinstance(mp2.value, Shape)
        assert len(mp2.value.vertices) == 4

    def test_set_mask_path_keeps_roto_bezier_off(self, tmp_path: Path) -> None:
        """A plain bezier path write must NOT enable RotoBezier: the
        materialization template originates from an enable-rotoBezier
        capture, but AE writes the roto tdsb byte 0 for ordinary paths
        (psd_vector_mask fixtures). Validated through a disk round-trip -
        the flag lives in the written mask-shape tdsb."""
        from py_aep.models.properties.shape import Shape

        app = parse_aep(self.NO_MASK_AEP)
        parade = app.project.compositions[0].layers[0]["ADBE Mask Parade"]
        assert isinstance(parade, PropertyGroup)
        mask = parade.add_property("ADBE Mask Atom")
        assert isinstance(mask, MaskPropertyGroup)
        mask_path = mask.property("ADBE Mask Shape")
        assert isinstance(mask_path, Property)
        mask_path.value = Shape(
            vertices=[[10.0, 10.0], [50.0, 10.0], [50.0, 50.0], [10.0, 50.0]],
            closed=True,
        )
        assert mask.roto_bezier is False
        out = tmp_path / "plain_path.aep"
        app.project.save(out)
        m2 = parse_aep(out).project.compositions[0].layers[0].masks.properties[-1]
        assert isinstance(m2, MaskPropertyGroup)
        assert m2.roto_bezier is False
        assert m2._mask_shape_tdsb is not None
        assert m2._mask_shape_tdsb.roto_bezier is False

    def test_materialize_mask_shape_preserves_handle(self) -> None:
        """Materializing the Mask Shape keeps the existing child object.

        A handle fetched before enabling rotoBezier must stay valid (and
        keep writing to the live chunks) rather than being orphaned by a
        fresh-object swap.
        """
        from py_aep.models.properties.shape import Shape

        app = parse_aep(self.NO_MASK_AEP)
        parade = app.project.compositions[0].layers[0]["ADBE Mask Parade"]
        assert isinstance(parade, PropertyGroup)
        mask = parade.add_property("ADBE Mask Atom")
        assert isinstance(mask, MaskPropertyGroup)
        handle = mask.property("ADBE Mask Shape")
        mask.roto_bezier = True
        # The pre-fetched handle is still the live child (identity preserved).
        assert handle is mask.property("ADBE Mask Shape")
        assert handle in mask.properties
        assert isinstance(handle, Property)
        assert isinstance(handle.value, Shape)
        assert len(handle.value.vertices) == 4

    def test_add_mask_roto_bezier_false_is_noop(self) -> None:
        """Setting rotoBezier=False on a mask with no Mask Shape writes
        nothing (AE leaves a default mask without a Mask Shape subtree)."""
        app = parse_aep(self.NO_MASK_AEP)
        parade = app.project.compositions[0].layers[0]["ADBE Mask Parade"]
        assert isinstance(parade, PropertyGroup)
        mask = parade.add_property("ADBE Mask Atom")
        assert isinstance(mask, MaskPropertyGroup)
        mask.roto_bezier = False
        assert mask.roto_bezier is False
        assert not any(
            getattr(c, "value", None) == "ADBE Mask Shape" for c in mask._tdgp.chunks
        )

    def test_add_property_invalid_name_raises(self) -> None:
        """An unknown name raises ValueError."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.masks is not None
        with pytest.raises(ValueError, match="Cannot add property"):
            layer.masks.add_property("Not A Property")

    def test_add_property_non_indexed_raises(self) -> None:
        """Adding to a non-indexed group raises ValueError."""
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        transform = layer["ADBE Transform Group"]
        assert isinstance(transform, PropertyGroup)
        with pytest.raises(ValueError, match="Cannot add property"):
            transform.add_property("ADBE Mask Atom")

    def test_add_dropdown_control(self) -> None:
        """The Dropdown Menu Control adds with a generated pseudo match
        name and a Menu enum param carrying the default items."""
        app = parse_aep(SAMPLES_DIR / "2_gaussian.aep")
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        fx = layer.effects.add_property("ADBE Dropdown Control")
        assert isinstance(fx, PropertyGroup)
        assert fx.is_effect
        assert fx.name == "Dropdown Menu Control"
        assert fx.match_name.startswith("Pseudo/@@")
        assert len(fx.match_name) == len("Pseudo/@@") + 22
        assert [c.name for c in fx.properties] == ["Menu", "Compositing Options"]
        menu = fx.properties[0]
        assert isinstance(menu, Property)
        assert menu.value == 1
        assert menu.property_parameters == ["Item 1", "Item 2", "Item 3"]

    def test_add_dropdown_by_display_name(self) -> None:
        app = parse_aep(SAMPLES_DIR / "2_gaussian.aep")
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        fx = layer.effects.add_property("Dropdown Menu Control")
        assert fx.match_name.startswith("Pseudo/@@")

    def test_add_dropdowns_distinct_names(self) -> None:
        """Each dropdown gets a fresh per-instance match name; AE-style
        numbering counts dropdowns by the Pseudo namespace."""
        app = parse_aep(self.NO_MASK_AEP)
        parade = app.project.compositions[0].layers[0]["ADBE Effect Parade"]
        assert isinstance(parade, PropertyGroup)
        d1 = parade.add_property("ADBE Dropdown Control")
        d2 = parade.add_property("ADBE Dropdown Control")
        assert d1.match_name != d2.match_name
        assert d1.name == "Dropdown Menu Control"
        assert d2.name == "Dropdown Menu Control 2"

    def test_add_dropdown_roundtrip(self, tmp_path: Path) -> None:
        """A dropdown survives save/reload with its menu intact."""
        app = parse_aep(self.NO_MASK_AEP)
        parade = app.project.compositions[0].layers[0]["ADBE Effect Parade"]
        assert isinstance(parade, PropertyGroup)
        fx = parade.add_property("ADBE Dropdown Control")
        mn = fx.match_name
        out = tmp_path / "out.aep"
        app.project.save(out)
        layer2 = parse_aep(out).project.compositions[0].layers[0]
        assert layer2.effects is not None
        fx2 = layer2.effects.properties[0]
        assert isinstance(fx2, PropertyGroup)
        assert fx2.match_name == mn
        assert fx2.name == "Dropdown Menu Control"
        menu2 = fx2.properties[0]
        assert isinstance(menu2, Property)
        assert menu2.property_parameters == ["Item 1", "Item 2", "Item 3"]


class TestSetPropertyParameters:
    """Tests for the writable Property.property_parameters."""

    AEP = (
        Path(__file__).parent.parent.parent
        / "samples"
        / "models"
        / "property"
        / "2_gaussian.aep"
    )
    ITEMS = ["First Item", "Second Item", "(-", "Another Item", "Last Item"]

    def _menu(self, app):
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        fx = layer.effects.add_property("ADBE Dropdown Control")
        menu = fx.properties[0]
        assert isinstance(menu, Property)
        return fx, menu

    def test_set_items_roundtrip(self, tmp_path: Path) -> None:
        app = parse_aep(self.AEP)
        fx, menu = self._menu(app)
        menu.property_parameters = self.ITEMS
        assert menu.property_parameters == self.ITEMS
        assert menu.nb_options == 5
        assert menu.max_value == 5
        assert menu.value_text == "First Item"

        out = tmp_path / "dropdown_items.aep"
        app.project.save(out)
        layer2 = parse_aep(out).project.compositions[0].layers[0]
        assert layer2.effects is not None
        fx2 = next(
            e for e in layer2.effects.properties if e.match_name == fx.match_name
        )
        menu2 = fx2.properties[0]
        assert menu2.property_parameters == self.ITEMS
        assert menu2.nb_options == 5
        assert menu2.max_value == 5
        assert menu2.value_text == "First Item"

    def test_builtin_effect_dropdown_raises(self) -> None:
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        blur = layer.effects.properties[0]
        blur_dims = next(p for p in blur.properties if p.name == "Blur Dimensions")
        assert blur_dims.property_parameters is not None
        with pytest.raises(ValueError, match="Dropdown Menu Control"):
            blur_dims.property_parameters = ["A", "B"]

    def test_regular_property_raises(self) -> None:
        app = parse_aep(self.AEP)
        layer = app.project.compositions[0].layers[0]
        opacity = layer.transform.property("ADBE Opacity")
        with pytest.raises(ValueError, match="Dropdown Menu Control"):
            opacity.property_parameters = ["A", "B"]

    def test_invalid_items_raise(self) -> None:
        app = parse_aep(self.AEP)
        _, menu = self._menu(app)
        for bad in (
            [],
            ["ok", ""],
            ["dup", "dup"],
            ["back\\slash"],
            ["pi|pe"],
            "not a list",
        ):
            with pytest.raises(ValueError):
                menu.property_parameters = bad  # type: ignore[assignment]

    def test_separator_may_repeat(self) -> None:
        app = parse_aep(self.AEP)
        _, menu = self._menu(app)
        menu.property_parameters = ["A", "(-", "B", "(-", "C"]
        assert menu.nb_options == 5


class TestAddEffect:
    """Tests for PropertyGroup.add_property() (expression controls)."""

    NO_FX_AEP = (
        Path(__file__).parent.parent.parent
        / "samples"
        / "models"
        / "layer"
        / "gray_solid_1_above.aep"
    )

    def test_add_slider_to_existing_parade(self) -> None:
        """Adding a control appends a default effect to the parade."""
        app = parse_aep(SAMPLES_DIR / "2_gaussian.aep")
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        fx = layer.effects.add_property("ADBE Slider Control")
        assert isinstance(fx, PropertyGroup)
        assert fx.is_effect
        assert fx.name == "Slider Control"
        assert fx.match_name == "ADBE Slider Control"
        # An effect is a NAMED group in AE (its parameter list is fixed); the
        # Effect Parade that holds it is the indexed one.
        assert fx.property_type == PropertyType.NAMED_GROUP
        assert len(layer.effects.properties) == 3
        assert layer.effects.properties[2] is fx

    def test_add_slider_param_defaults(self) -> None:
        """The control's parameter carries the baked parT definition."""
        app = parse_aep(SAMPLES_DIR / "2_gaussian.aep")
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        fx = layer.effects.add_property("Slider Control")
        assert isinstance(fx, PropertyGroup)
        assert [c.name for c in fx.properties] == ["Slider", "Compositing Options"]
        slider = fx.properties[0]
        assert isinstance(slider, Property)
        assert slider.value == 0.0
        assert slider.min_value == -1000000
        assert slider.max_value == 1000000

    def test_add_all_controls(self) -> None:
        """Every baked control adds with its AE default name and param."""
        app = parse_aep(self.NO_FX_AEP)
        layer = app.project.compositions[0].layers[0]
        parade = layer["ADBE Effect Parade"]
        assert isinstance(parade, PropertyGroup)
        expected = {
            "ADBE Slider Control": ("Slider Control", "Slider"),
            "ADBE Color Control": ("Color Control", "Color"),
            "ADBE Checkbox Control": ("Checkbox Control", "Checkbox"),
            "ADBE Point Control": ("Point Control", "Point"),
            "ADBE Point3D Control": ("3D Point Control", "3D Point"),
            "ADBE Angle Control": ("Angle Control", "Angle"),
            "ADBE Layer Control": ("Layer Control", "Layer"),
        }
        for match_name, (fx_name, param_name) in expected.items():
            fx = parade.add_property(match_name)
            assert isinstance(fx, PropertyGroup)
            assert fx.name == fx_name
            assert fx.properties[0].name == param_name

    def test_add_first_effect_materializes_parade(self, tmp_path: Path) -> None:
        """The synthetic parade materializes at the canonical position."""
        app = parse_aep(self.NO_FX_AEP)
        layer = app.project.compositions[0].layers[0]
        assert not layer.effects
        parade = layer["ADBE Effect Parade"]
        assert isinstance(parade, PropertyGroup)
        assert not parade._is_live()
        parade.add_property("ADBE Slider Control")
        assert parade._is_live()
        assert layer.effects is parade
        out = tmp_path / "out.aep"
        app.project.save(out)
        layer2 = parse_aep(out).project.compositions[0].layers[0]
        assert layer2.effects is not None
        assert [e.name for e in layer2.effects.properties] == ["Slider Control"]
        chunks = layer2._tdgp.chunks
        parade_idx = next(
            i
            for i, c in enumerate(chunks)
            if c.chunk_type == "tdmn"
            and getattr(c, "value", None) == "ADBE Effect Parade"
            and not c.synthetic
        )
        transform_idx = next(
            i
            for i, c in enumerate(chunks)
            if c.chunk_type == "tdmn"
            and getattr(c, "value", None) == "ADBE Transform Group"
        )
        assert parade_idx < transform_idx

    def test_add_second_instance_naming(self) -> None:
        """A second instance of the same control gets a numbered name."""
        app = parse_aep(self.NO_FX_AEP)
        layer = app.project.compositions[0].layers[0]
        parade = layer["ADBE Effect Parade"]
        assert isinstance(parade, PropertyGroup)
        first = parade.add_property("ADBE Slider Control")
        second = parade.add_property("ADBE Slider Control")
        assert first.name == "Slider Control"
        assert second.name == "Slider Control 2"
        assert second.is_name_set

    def test_add_effect_roundtrip(self, tmp_path: Path) -> None:
        """Add controls, save, reload and verify values survive."""
        app = parse_aep(self.NO_FX_AEP)
        layer = app.project.compositions[0].layers[0]
        parade = layer["ADBE Effect Parade"]
        assert isinstance(parade, PropertyGroup)
        parade.add_property("ADBE Slider Control")
        parade.add_property("ADBE Color Control")
        out = tmp_path / "out.aep"
        app.project.save(out)
        layer2 = parse_aep(out).project.compositions[0].layers[0]
        assert layer2.effects is not None
        assert [e.name for e in layer2.effects.properties] == [
            "Slider Control",
            "Color Control",
        ]
        slider = layer2.effects.properties[0].properties[0]
        assert isinstance(slider, Property)
        assert slider.value == 0.0
        color = layer2.effects.properties[1].properties[0]
        assert isinstance(color, Property)
        assert color.value == [1.0, 0.0, 0.0, 1.0]

    def test_non_adjacent_same_type_order(self, tmp_path: Path) -> None:
        """Same-type effects separated by another effect keep their
        file order on reparse (match-name runs, not dict grouping)."""
        app = parse_aep(self.NO_FX_AEP)
        layer = app.project.compositions[0].layers[0]
        parade = layer["ADBE Effect Parade"]
        assert isinstance(parade, PropertyGroup)
        parade.add_property("ADBE Slider Control")
        parade.add_property("ADBE Color Control")
        parade.add_property("ADBE Slider Control")
        out = tmp_path / "out.aep"
        app.project.save(out)
        layer2 = parse_aep(out).project.compositions[0].layers[0]
        assert layer2.effects is not None
        assert [e.name for e in layer2.effects.properties] == [
            "Slider Control",
            "Color Control",
            "Slider Control 2",
        ]

    def test_add_effect_then_set_value(self, tmp_path: Path) -> None:
        """A new control's parameter accepts writes that survive reload."""
        app = parse_aep(self.NO_FX_AEP)
        layer = app.project.compositions[0].layers[0]
        parade = layer["ADBE Effect Parade"]
        assert isinstance(parade, PropertyGroup)
        fx = parade.add_property("ADBE Slider Control")
        assert isinstance(fx, PropertyGroup)
        slider = fx.properties[0]
        assert isinstance(slider, Property)
        slider.value = 42.5
        out = tmp_path / "out.aep"
        app.project.save(out)
        layer2 = parse_aep(out).project.compositions[0].layers[0]
        assert layer2.effects is not None
        slider2 = layer2.effects.properties[0].properties[0]
        assert isinstance(slider2, Property)
        assert slider2.value == 42.5

    def test_add_effect_name_no_collision_after_remove(self) -> None:
        """An effect added after a mid-parade removal gets a non-colliding
        name; count+1 alone would reuse a surviving instance's number."""
        app = parse_aep(self.NO_FX_AEP)
        parade = app.project.compositions[0].layers[0]["ADBE Effect Parade"]
        assert isinstance(parade, PropertyGroup)
        parade.add_property("ADBE Slider Control")  # Slider Control
        parade.add_property("ADBE Slider Control")  # Slider Control 2
        s3 = parade.add_property("ADBE Slider Control")  # Slider Control 3
        assert s3.name == "Slider Control 3"
        parade.properties[1].remove()  # remove Slider Control 2
        s_new = parade.add_property("ADBE Slider Control")
        names = [p.name for p in parade.properties]
        assert len(set(names)) == len(names), f"duplicate effect names: {names}"
        assert s_new.name != "Slider Control 3"

    def test_expression_control_pgui_is_zero(self) -> None:
        """AE writes an all-zero pgui GUID for expression controls; the
        builder must match deterministically, not emit a random GUID."""
        from py_aep.binary.mutations import build_expression_control
        from py_aep.data.effect_controls import EXPRESSION_CONTROLS

        skeleton = EXPRESSION_CONTROLS["ADBE Slider Control"]
        guids = []
        for _ in range(2):
            _, sspc = build_expression_control(
                "ADBE Slider Control",
                skeleton["name"],
                bytes.fromhex(skeleton["part"]),
                tdsn_name="-_0_/-",
                time_base=24576,
                layer_id=1,
            )
            pgui = next(c for c in sspc.chunks if c.chunk_type == "pgui")
            guids.append(pgui.guid)
        assert guids[0] == b"\x00" * 16
        assert guids[0] == guids[1]  # deterministic, not a random GUID


class TestBakedBuiltinEffects:
    """`add_property` of a built-in effect the project has never used,
    cloned from the baked templates in `data/effects/` instead of the
    project's EfdG (issue #215)."""

    def test_add_to_project_with_no_effect_definitions(self, tmp_path: Path) -> None:
        app = py_aep_new()
        assert app.project._effect_param_defs == {}
        comp = app.project.root_folder.add_comp("c", 1920, 1080, 1.0, 10.0, 24.0)
        layer = comp.add_null()
        parade = layer["ADBE Effect Parade"]

        assert parade.can_add_property("ADBE Geometry2") is True
        assert parade.can_add_property("Transform") is True  # display name
        assert parade.can_add_property("ADBE Gaussian Blur 2") is True
        assert parade.can_add_property("CC Ball Action") is False  # third party

        effect = parade.add_property("ADBE Geometry2")
        assert isinstance(effect, PropertyGroup)
        assert effect.match_name == "ADBE Geometry2"
        assert effect.name == "Transform"
        names = [child.name for child in effect.properties]
        assert "Position" in names
        assert "Anchor Point" in names
        assert effect["Scale Height"].value == 100.0
        assert effect["Rotation"].value == 0.0

        # A second instance gets AE's numbered name.
        assert parade.add_property("ADBE Geometry2").name == "Transform 2"

        effect["Position"].set_values_at_times([0.0, 1.0], [[0.0, 0.0], [10.0, 5.0]])
        effect["Anchor Point"].value = [0.0, 0.0]

        out = tmp_path / "out.aep"
        app.project.save(out)
        reparsed = parse_aep(out).project.compositions[0].layers[0]
        written = reparsed.effects.properties[0]
        assert written.match_name == "ADBE Geometry2"
        assert len(written["Position"].keyframes) == 2
        assert written["Anchor Point"].value == [0.0, 0.0]

    def test_builtin_ignores_project_definition(self) -> None:
        """A built-in the project already uses still starts from the baked
        template, since the project's definition mirrors its first instance,
        edits included. After Effects 2026 adds Block Dissolve with a Block
        Width of 1, away from its `pard` default of 0."""
        app = parse_aep(SAMPLES_DIR / "effect_param_writes.aep")
        comp = get_comp(app.project, "types")
        layer = comp.add_solid([0.5, 0.5, 0.5], "fx", 100, 100)
        assert layer.effects._installed_effect_def("ADBE Block Dissolve") == (
            "ADBE Block Dissolve",
            "Block Dissolve",
            None,
        )
        effect = layer.effects.add_property("ADBE Block Dissolve")
        assert effect["Block Width"].value == 1.0
        assert effect["Block Height"].value == 1.0

    def test_builtin_layer_param_names_own_layer_in_used_project(
        self, tmp_path: Path
    ) -> None:
        """`duplicate.aep` already uses Set Matte in DupSrc. After Effects
        2026 still points a new Set Matte's Take Matte From Layer at the
        layer the effect is on."""
        app = parse_aep(COMPOSITION_SAMPLES_DIR / "duplicate.aep")
        get_comp(app.project, "DupSrc").layer("B").effects.add_property(
            "ADBE Set Matte3"
        )
        out = tmp_path / "out.aep"
        app.project.save(out)

        written = get_comp(parse_aep(out).project, "DupSrc").layer("B")
        effect = written.effects.properties[-1]
        assert effect["Take Matte From Layer"].value == written.index + 1

    def test_every_builtin_matches_after_effects(self, tmp_path: Path) -> None:
        """Each added effect is byte-identical, once saved, to the instance
        After Effects 2026 writes for `addProperty`, with the template's
        layer id replaced by this layer's. Resetting the values to their
        `pard` defaults would change nine of them, such as Block Dissolve
        and Iris Wipe."""
        app = py_aep_new()
        comp = app.project.root_folder.add_comp("c", 1920, 1080, 1.0, 10.0, 24.0)
        for match_name in BUILTIN_EFFECTS:
            layer = comp.add_solid([0.5, 0.5, 0.5], match_name, 1920, 1080)
            layer.effects.add_property(match_name)
        out = tmp_path / "out.aep"
        app.project.save(out)

        layers = parse_aep(out).project.compositions[0].layers
        assert len(layers) == len(BUILTIN_EFFECTS)
        for layer in layers:
            written = layer.effects
            assert len(written.properties) == 1
            effect = written.properties[0]
            assert effect.match_name == layer.name
            sspc = effect._backing_list_chunk(written._tdgp)
            template = _baked_effect_def(effect.match_name)
            owner = rewrite_owner_tdpi(template, layer.id)
            remap_layer_ref_tdpi(template, {owner: layer.id})
            assert _chunk_bytes(sspc) == _chunk_bytes(template), effect.match_name

    def test_names_stored_in_another_language(self, tmp_path: Path) -> None:
        """After Effects names a built-in effect and its params after the
        installed plugin, whatever language saved the project. Measured on
        AE 2026 in English with a project saved by a French AE."""
        app = py_aep_new()
        comp = app.project.root_folder.add_comp("c", 1920, 1080, 1.0, 10.0, 24.0)
        layer = comp.add_solid([0.5, 0.5, 0.5], "fx", 1920, 1080)
        exposure = layer.effects.add_property("ADBE Exposure2")
        slider = layer.effects.add_property("ADBE Slider Control")
        exposure["ADBE Exposure2-0003"].value = 1.0
        slider["ADBE Slider Control-0001"].value = 5.0
        # The names a French AE stores.
        exposure._fnam_utf8.value = "Exposition"
        exposure["ADBE Exposure2-0003"]._name_utf8.value = "Exposition"
        exposure[
            "ADBE Effect Built In Params"
        ]._name_utf8.value = "Options de composition"
        slider._fnam_utf8.value = "Paramètre glissière"
        slider["ADBE Slider Control-0001"]._name_utf8.value = "Curseur"
        out = tmp_path / "out.aep"
        app.project.save(out)

        effects = parse_aep(out).project.compositions[0].layers[0].effects
        exposure, slider = effects.properties
        assert exposure._fnam_utf8.value == "Exposition"
        assert exposure.name == "Exposure"
        assert exposure.properties[2].name == "Exposure"
        assert exposure.properties[-1].name == "Compositing Options"
        assert slider.name == "Slider Control"
        assert slider.properties[0].name == "Slider"

    def test_param_without_a_definition_name_reads_the_stored_one(
        self, tmp_path: Path
    ) -> None:
        """A built-in param whose definition has no name reports the stored
        one, as Warp Stabilizer's analysis status (AE 2026, studio files),
        and a name the definition has wins over the stored one."""
        app = py_aep_new()
        comp = app.project.root_folder.add_comp("c", 1920, 1080, 1.0, 10.0, 24.0)
        layer = comp.add_solid([0.5, 0.5, 0.5], "fx", 1920, 1080)
        stabilizer = layer.effects.add_property("ADBE SubspaceStabilizer")
        transform = layer.effects.add_property("ADBE Geometry2")
        status = stabilizer["ADBE SubspaceStabilizer-0001"]
        assert status.name == ""
        status._ensure_materialized()
        status._name_utf8.value = "90 frames @ 00000"
        # The name the Scale param stores while its ratio is linked.
        transform["ADBE Geometry2-0003"]._ensure_materialized()
        transform["ADBE Geometry2-0003"]._name_utf8.value = "Scale"
        out = tmp_path / "out.aep"
        app.project.save(out)

        effects = parse_aep(out).project.compositions[0].layers[0].effects
        stabilizer, transform = effects.properties
        assert stabilizer["ADBE SubspaceStabilizer-0001"].name == "90 frames @ 00000"
        assert stabilizer["ADBE SubspaceStabilizer-0011"].name == ""
        assert transform["ADBE Geometry2-0003"].name == "Scale Height"

    def test_layer_param_defaults_to_own_layer(self, tmp_path: Path) -> None:
        """After Effects 2026 points a fresh Set Matte's Take Matte From
        Layer at the layer the effect is on."""
        app = py_aep_new()
        comp = app.project.root_folder.add_comp("c", 1920, 1080, 1.0, 10.0, 24.0)
        comp.add_null()
        layer = comp.add_solid([0.5, 0.5, 0.5], "fx", 1920, 1080)
        comp.add_null()
        layer.effects.add_property("ADBE Set Matte3")
        out = tmp_path / "out.aep"
        app.project.save(out)

        written = get_comp(parse_aep(out).project, "c").layer("fx")
        effect = written.effects.properties[0]
        # A layer parameter holds ExtendScript's 1-based layer index.
        assert effect["Take Matte From Layer"].value == written.index + 1

    def test_fixed_slider_keeps_display_flags(self, tmp_path: Path) -> None:
        """A fresh Drop Shadow keeps the display flags After Effects 2026
        writes. Opacity, 0 to 255, shows in percent, which expressions read
        as 0 to 100, and Distance and Softness show one decimal."""
        app = py_aep_new()
        comp = app.project.root_folder.add_comp("c", 1920, 1080, 1.0, 10.0, 24.0)
        layer = comp.add_solid([0.5, 0.5, 0.5], "fx", 1920, 1080)
        layer.effects.add_property("ADBE Drop Shadow")
        out = tmp_path / "out.aep"
        app.project.save(out)

        effect = parse_aep(out).project.compositions[0].layers[0].effects
        shadow = effect.properties[0]
        assert shadow["ADBE Drop Shadow-0002"]._displays_percent
        assert not shadow["ADBE Drop Shadow-0004"]._displays_percent
        part = find_by_list_type(
            shadow._backing_list_chunk(effect._tdgp).chunks, "parT"
        )
        precisions = {}
        current = None
        for chunk in part.chunks:
            if chunk.chunk_type == "tdmn":
                current = chunk.value
            elif isinstance(chunk, ScalarPardChunk):
                precisions[current] = chunk._precision
        assert precisions == {
            "ADBE Drop Shadow-0002": 0,
            "ADBE Drop Shadow-0004": 1,
            "ADBE Drop Shadow-0005": 1,
        }

    def test_display_name_resolves_like_after_effects(self) -> None:
        """A display name two effects share adds the one After Effects 2026
        picks, the first in its effect list, obsolete or not. AE numbers
        the instances of both effects together."""
        app = py_aep_new()
        comp = app.project.root_folder.add_comp("c", 1920, 1080, 1.0, 10.0, 24.0)
        parade = comp.add_null().effects
        added = [
            parade.add_property(name)
            for name in ("ADBE Geometry2", "Transform", "Transform")
        ]
        assert [(e.match_name, e.name) for e in added] == [
            ("ADBE Geometry2", "Transform"),
            ("ADBE Geometry", "Transform 2"),
            ("ADBE Geometry", "Transform 3"),
        ]
        added = [
            parade.add_property(name)
            for name in ("ADBE Easy Levels2", "Levels", "ADBE Easy Levels2")
        ]
        assert [(e.match_name, e.name) for e in added] == [
            ("ADBE Easy Levels2", "Levels"),
            ("ADBE Easy Levels", "Levels 2"),
            ("ADBE Easy Levels2", "Levels 3"),
        ]
        assert parade.add_property("Noise").match_name == "ADBE Noise2"

    @pytest.mark.parametrize(("comp_width", "expected"), [(801, 801), (100, 256)])
    def test_vr_output_frame_width_follows_comp(
        self, tmp_path: Path, comp_width: int, expected: int
    ) -> None:
        """After Effects 2026 starts VR Converter's and VR Sphere To Plane's
        Output Frame Width at the composition width, whatever the layer's,
        clamped to 256 - 16384. A bound written for an integer parameter is
        its slider range, 256 and 16384 here, as AE writes it."""
        app = py_aep_new()
        comp = app.project.root_folder.add_comp("c", comp_width, 500, 1.0, 10.0, 24.0)
        layer = comp.add_solid([0.5, 0.5, 0.5], "s", 640, 360)
        layer.effects.add_property("Mettle SkyBox Converter")
        layer.effects.add_property("Mettle SkyBox Viewer")
        out = tmp_path / "out.aep"
        app.project.save(out)

        effects = get_comp(parse_aep(out).project, "c").layers[0].effects.properties
        converter = effects[0]["Mettle SkyBox Converter-0004"]
        viewer = effects[1]["Mettle SkyBox Viewer-0003"]
        assert converter.value == expected
        assert viewer.value == expected
        assert viewer._tdum.values == [256.0]
        assert viewer._tduM.values == [16384.0]

    @pytest.mark.parametrize(
        ("version", "allowed"), [("25.6x101", False), ("26.0x67", True)]
    )
    def test_effect_newer_than_project_is_rejected(
        self, version: str, allowed: bool
    ) -> None:
        """Unmult is first listed by After Effects 2026. AE 2018 and 2022 to
        2025 do not have it."""
        app = py_aep_new(version)
        comp = app.project.root_folder.add_comp("c", 1920, 1080, 1.0, 10.0, 24.0)
        parade = comp.add_null().effects
        assert parade.can_add_property("ADBE Unmult") is allowed
        if allowed:
            assert parade.add_property("Unmult").match_name == "ADBE Unmult"
        else:
            with pytest.raises(ValueError, match="Unmult"):
                parade.add_property("Unmult")


class TestSynthesizedEffectParamWrites:
    """A synthesized effect parameter (one AE omits from binary because it
    sits at its default) must become a parameter AE actually reads once a
    value is written to it.

    AE gates that on `tdb4._spatial_static_flags` bit 1: without it the
    written `tdbs` is ignored and AE falls back to the `parT` default,
    silently discarding the value. Bisected one bit at a time against AE
    2026; the flag values per control type were measured by setting one
    parameter of each type in AE and decoding the result.
    """

    AEP = SAMPLES_DIR / "effects.aep"

    def test_synthesized_flags_match_ae(self) -> None:
        """Multi-dimensional effect params carry AE's flags; 1-D keep 1."""
        app = parse_aep(self.AEP)
        seen = {}
        for comp in app.project.compositions:
            for layer in comp.layers:
                if not layer.effects:
                    continue
                for effect in layer.effects.properties:
                    for prop in effect.properties:
                        tdb4 = getattr(prop, "_tdb4", None)
                        control = getattr(prop, "_property_control_type", None)
                        if tdb4 is None or control is None:
                            continue
                        seen.setdefault(control, set()).add(tdb4._spatial_static_flags)
        assert seen[PropertyControlType.TWO_D] == {0x0F}
        assert seen[PropertyControlType.COLOR] == {0x07}
        for control, flags in seen.items():
            if control in (
                PropertyControlType.TWO_D,
                PropertyControlType.THREE_D,
                PropertyControlType.COLOR,
            ):
                continue
            assert flags <= {0x00, 0x01}, (control, flags)

    def test_point_write_survives_roundtrip(self, tmp_path: Path) -> None:
        app = parse_aep(self.AEP)
        layer = get_layer(app.project, "effect_2dPoint")
        prop = layer.effects.properties[0]["Flare Center"]
        assert not prop._is_live()
        prop.value = [10.0, 20.0]

        out = tmp_path / "out.aep"
        app.project.save(out)
        reloaded = get_layer(parse_aep(out).project, "effect_2dPoint")
        written = reloaded.effects.properties[0]["Flare Center"]
        assert written._is_live()
        assert written.value == [10.0, 20.0]
        # Bit 1 is what makes AE read the value instead of the parT default.
        assert written._tdb4._spatial_static_flags & 0x02

    def test_color_write_survives_roundtrip(self, tmp_path: Path) -> None:
        app = parse_aep(self.AEP)
        layer = get_layer(app.project, "effect_3dPoint")
        effect = next(e for e in layer.effects.properties if e.name == "CC Sphere")
        prop = effect["Light Color"]
        assert not prop._is_live()
        prop.value = [1.0, 0.0, 0.0, 1.0]

        out = tmp_path / "out.aep"
        app.project.save(out)
        reloaded = get_layer(parse_aep(out).project, "effect_3dPoint")
        written = next(e for e in reloaded.effects.properties if e.name == "CC Sphere")[
            "Light Color"
        ]
        assert written._is_live()
        assert written.value == [1.0, 0.0, 0.0, 1.0]
        assert written._tdb4._spatial_static_flags & 0x02

    def test_color_reports_spatial_like_extendscript(self) -> None:
        """AE leaves the tdb4 spatial bit clear on colors (flags 0x07) but
        ExtendScript reports them as spatial."""
        app = parse_aep(self.AEP)
        layer = get_layer(app.project, "effect_3dPoint")
        effect = next(e for e in layer.effects.properties if e.name == "CC Sphere")
        prop = effect["Light Color"]
        assert prop._tdb4._spatial_static_flags == 0x07
        assert prop.is_spatial is True

    def test_deanimating_a_color_effect_param_writes_aes_static_byte(
        self, tmp_path: Path
    ) -> None:
        """Clearing a colour effect param's keyframes must land on 0x07.

        Verified against AE 2026: opening `all_animated.aep`, removing the
        Fill colour's keys and saving gives `_spatial_static_flags` 0x07.
        The generic static template writes the layer-property byte (6),
        leaving bit 0 (`static`) clear.
        """
        project = parse_project_fresh(SAMPLES_DIR / "all_animated.aep")
        prop = next(
            p
            for layer in project.compositions[0].layers
            for p in layer._leaf_properties()
            if p._is_in_effect()
            and p._property_control_type == PropertyControlType.COLOR
            and p.keyframes
        )
        prop.remove_all_keys()
        assert prop._tdb4._spatial_static_flags == 0x07

        out = tmp_path / "deanimated.aep"
        project.save(out)
        written = next(
            p
            for layer in parse_aep(out).project.compositions[0].layers
            for p in layer._leaf_properties()
            if p._is_in_effect()
            and p._property_control_type == PropertyControlType.COLOR
        )
        assert written._tdb4._spatial_static_flags == 0x07

    def test_written_param_matches_template(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each param a baked template stores, left out and written back,
        comes out as After Effects stored it, name and tdb4 included."""
        app = py_aep_new()
        comp = app.project.root_folder.add_comp("c", 1920, 1080, 1.0, 10.0, 24.0)
        cases = []
        for match_name in BUILTIN_EFFECTS:
            sspc = _baked_effect_def(match_name)
            tdgp = find_by_list_type(sspc.chunks, "tdgp")
            source = None
            for index, chunk in enumerate(tdgp.chunks[:-1]):
                body = tdgp.chunks[index + 1]
                if chunk.chunk_type != "tdmn" or chunk.value.endswith("-0000"):
                    continue
                if not isinstance(body, ListChunk) or body.list_type != "tdbs":
                    continue
                if source is None:
                    layer = comp.add_solid([0.5, 0.5, 0.5], match_name, 1920, 1080)
                    source = layer.effects.add_property(match_name)
                stored = source[chunk.value]
                # Groups, buttons and arbitrary data take no value, and AE
                # stores them all.
                if stored.property_value_type in (
                    PropertyValueType.NO_VALUE,
                    PropertyValueType.CUSTOM_VALUE,
                ):
                    continue
                variant = clone_chunk_tree(sspc)
                del find_by_list_type(variant.chunks, "tdgp").chunks[index : index + 2]
                layer = comp.add_solid([0.5, 0.5, 0.5], str(len(cases)), 1920, 1080)
                monkeypatch.setattr(
                    "py_aep.models.properties.property_group._baked_effect_def",
                    lambda _, variant=variant: variant,
                )
                effect = layer.effects.add_property(match_name)
                monkeypatch.undo()
                if stored.property_value_type == PropertyValueType.LAYER_INDEX:
                    # AE points a fresh layer param at its own layer.
                    effect[chunk.value].value = layer.index + 1
                else:
                    effect[chunk.value].value = stored.value
                cases.append((match_name, chunk.value))
        assert len(cases) > 100
        out = tmp_path / "out.aep"
        app.project.save(out)

        written = get_comp(parse_aep(out).project, "c")
        for number, (match_name, param) in enumerate(cases):
            theirs = written.layer(match_name).effects.properties[0][param]
            layer = written.layer(str(number))
            ours = layer.effects.properties[0][param]
            # A layer param names its own layer on both sides.
            assert [
                _chunk_bytes(c) for c in ours._tdbs.chunks if c.chunk_type != "tdpi"
            ] == [
                _chunk_bytes(c) for c in theirs._tdbs.chunks if c.chunk_type != "tdpi"
            ], param
            if ours._tdpi is not None:
                assert ours._tdpi.value == layer.id, param

    def test_written_params_match_after_effects(self, tmp_path: Path) -> None:
        """A left-out param py sets or keys is stored byte for byte as After
        Effects stores it, keys included. `effect_param_writes.aep` holds AE
        2026 setting, and on a twin layer keying, one left-out param of each
        control type, plus Set Matte pointed at another layer."""
        cases = [
            ("int", "Mettle SkyBox Viewer", "-0003", 1000, 2000),
            ("scalar", "ADBE Block Dissolve", "-0002", 20, 40),
            ("angle", "ADBE Angle Control", "-0001", 45, 90),
            ("checkbox", "ADBE Checkbox Control", "-0001", 1, 0),
            (
                "color",
                "ADBE Color Control",
                "-0001",
                [0.2, 0.4, 0.6, 1],
                [0.8, 0.6, 0.4, 1],
            ),
            ("point", "ADBE Point Control", "-0001", [10, 20], [30, 40]),
            ("popup", "ADBE Gaussian Blur 2", "-0002", 2, 3),
            ("slider", "ADBE Slider Control", "-0001", 12.5, 50),
            ("point3d", "ADBE Point3D Control", "-0001", [10, 20, 30], [40, 50, 60]),
        ]
        app = py_aep_new()
        comp = app.project.root_folder.add_comp("types", 1920, 1080, 1.0, 10.0, 24.0)
        target = comp.add_solid([0.5, 0.5, 0.5], "target", 640, 360)
        for name, effect, suffix, first, second in cases:
            still = comp.add_solid([0.5, 0.5, 0.5], name, 640, 360)
            still.effects.add_property(effect)[effect + suffix].value = first
            keyed = comp.add_solid([0.5, 0.5, 0.5], name + " keyed", 640, 360)
            prop = keyed.effects.add_property(effect)[effect + suffix]
            prop.set_value_at_time(0.0, first)
            prop.set_value_at_time(1.0, second)
        matte = comp.add_solid([0.5, 0.5, 0.5], "layer", 640, 360)
        matte.effects.add_property("ADBE Set Matte3")["Take Matte From Layer"].value = (
            target.index + 1
        )
        out = tmp_path / "out.aep"
        app.project.save(out)

        theirs = get_comp(
            parse_aep(SAMPLES_DIR / "effect_param_writes.aep").project, "types"
        )
        ours = get_comp(parse_aep(out).project, "types")
        params = {name: effect + suffix for name, effect, suffix, _, _ in cases}
        params["layer"] = "ADBE Set Matte3-0001"
        for name, param in params.items():
            for layer_name in (name, name + " keyed"):
                if layer_name == "layer keyed":
                    continue
                prop_a = theirs.layer(layer_name).effects.properties[0][param]
                prop_b = ours.layer(layer_name).effects.properties[0][param]
                for keyframe in prop_a.keyframes:
                    data = keyframe._ldat_item.kf_data
                    if isinstance(data, KfPosition):
                        # AE caches the length of the segment it measured
                        # while the second key still held the first's value,
                        # a zero length with float residue (7e-16). py stores 0.
                        data._unknown_header = 0.0
                # The layer ids in tdpi differ, compared as layers below.
                assert [
                    _chunk_bytes(c)
                    for c in prop_b._tdbs.chunks
                    if c.chunk_type != "tdpi"
                ] == [
                    _chunk_bytes(c)
                    for c in prop_a._tdbs.chunks
                    if c.chunk_type != "tdpi"
                ], layer_name
        assert ours.layer("layer").effects.properties[0][params["layer"]].value == (
            theirs.layer("layer").effects.properties[0][params["layer"]].value
        )

    def test_layer_param_write_names_the_layer(self, tmp_path: Path) -> None:
        """`duplicate.aep`'s Set Matte takes its matte from layer B. Pointed
        at Inner, it reads Inner back, the layer's id being what AE reads."""
        app = parse_aep(COMPOSITION_SAMPLES_DIR / "duplicate.aep")
        comp = get_comp(app.project, "DupSrc")
        prop = comp.layer("A").effects.properties[0]["Take Matte From Layer"]
        inner = comp.layer("Inner").index + 1
        with pytest.raises(ValueError):
            prop.value = len(comp.layers) + 1
        prop.value = inner
        out = tmp_path / "out.aep"
        app.project.save(out)

        written = get_comp(parse_aep(out).project, "DupSrc").layer("A")
        assert written.effects.properties[0]["Take Matte From Layer"].value == inner


class TestAddInstalledEffect:
    """Tests for add_property() of effects already defined in the
    project's EfdG (cloned from the stored definition)."""

    @staticmethod
    def _add_from_definition(layer: AVLayer, match_name: str) -> PropertyGroup:
        """Clone the project's EfdG definition of `match_name`, the path an
        effect outside the baked table takes."""
        project = layer.containing_comp._project
        match, display, sspc = next(
            entry for entry in project._effect_definitions() if entry[0] == match_name
        )
        assert layer.effects is not None
        return layer.effects._add_installed_effect(match, display, sspc)

    def test_can_add_installed_effect(self) -> None:
        """The Effect Parade accepts effects present in the project's
        EfdG by match name or display name, and rejects absent ones."""
        app = parse_aep(SAMPLES_DIR / "effects.aep")
        layer = get_layer(app.project, "effect_2dPoint")
        fx = layer.effects
        assert fx is not None
        # effects.aep defines ADBE Lens Flare / CC Sphere / ADBE FreePin3.
        assert fx.can_add_property("ADBE Lens Flare") is True
        assert fx.can_add_property("Lens Flare") is True  # display name
        assert fx.can_add_property("CC Sphere") is True
        # A third-party effect absent from this project, and pure nonsense:
        # both rejected.
        assert fx.can_add_property("CC Ball Action") is False
        assert fx.can_add_property("Some Custom Effect") is False
        # Expression controls are unaffected.
        assert fx.can_add_property("ADBE Slider Control") is True

    def test_clone_resets_point_params_to_default(self) -> None:
        """A cloned effect's 2D/3D points reset like every other value type.

        A point `pard` has no `default` field; its plugin default is the
        `last_value` AE stamps into the `parT`, in a 0-512 range relative
        to the LAYER. Before that was resolved, a cloned point silently
        inherited the source instance's edited coordinates.
        """
        app = parse_aep(SAMPLES_DIR / "effects.aep")
        source = get_layer(app.project, "effect_2dPoint")
        flare = source.effects.properties[0]
        origin = flare["Flare Center"]
        assert origin.default_value is not None
        origin.value = [1.0, 2.0]

        comp = source.containing_comp
        target = comp.add_solid([0.5, 0.5, 0.5], "target")
        clone = self._add_from_definition(target, "ADBE Lens Flare")
        point = clone["Flare Center"]
        assert point.default_value is not None
        assert point.value == point.default_value
        assert point.value != [1.0, 2.0]

    def test_clone_restamps_timebase_of_target_comp(self, tmp_path: Path) -> None:
        """An EfdG definition mirrors the timebase of the comp its first
        instance lived in. Cloning it into a comp with a different frame
        rate must restamp every stamped tdb4, or the parameter's keyframe
        times are read against the source comp's base."""
        app = parse_aep(SAMPLES_DIR / "2_gaussian_20_30.aep")
        source_comp = app.project.compositions[0]
        assert source_comp.frame_rate == 24.0

        target = app.project.root_folder.add_comp("60fps", 640, 480, 1.0, 5.0, 60.0)
        target_base = target._cdta.internal_timebase
        assert target_base != source_comp._cdta.internal_timebase
        layer = target.add_solid([0.5, 0.5, 0.5], "s")

        effect = self._add_from_definition(layer, "ADBE Gaussian Blur 2")
        stamped = [
            child
            for child in effect.properties
            if getattr(child, "_tdb4", None) is not None and child._tdb4._time_base
        ]
        assert stamped, "expected at least one stamped tdb4 in the clone"
        for child in stamped:
            assert child._tdb4._time_base == target_base

        out = tmp_path / "out.aep"
        app.project.save(out)
        reparsed = parse_aep(out)
        comp2 = next(c for c in reparsed.project.compositions if c.name == "60fps")
        effect2 = comp2.layers[0].effects.properties[0]
        for child in effect2.properties:
            tdb4 = getattr(child, "_tdb4", None)
            if tdb4 is not None and tdb4._time_base:
                assert tdb4._time_base == target_base

    def test_can_add_installed_effect_only_on_effect_parade(self) -> None:
        """A non-Effect-Parade group never reports installed effects."""
        app = parse_aep(SAMPLES_DIR / "effects.aep")
        layer = get_layer(app.project, "effect_2dPoint")
        assert layer.transform.can_add_property("ADBE Lens Flare") is False

    def test_add_installed_effect_appends_default_instance(self) -> None:
        """Adding clones the EfdG definition and appends it."""
        app = parse_aep(SAMPLES_DIR / "effects.aep")
        layer = get_layer(app.project, "effect_3dPoint")
        fx = layer.effects
        assert fx is not None
        before = len(fx.properties)
        added = fx.add_property("CC Sphere")
        assert isinstance(added, PropertyGroup)
        assert added.is_effect
        assert added.match_name == "CC Sphere"
        assert added.property_type == PropertyType.NAMED_GROUP
        assert len(fx.properties) == before + 1
        assert fx.properties[-1] is added
        # Second instance of an existing effect is numbered.
        assert added.name == "CC Sphere 2"

    def test_add_installed_effect_roundtrip(self, tmp_path: Path) -> None:
        """A cloned effect survives save + reparse intact."""
        app = parse_aep(SAMPLES_DIR / "effects.aep")
        layer = get_layer(app.project, "effect_3dPoint")
        assert layer.effects is not None
        layer.effects.add_property("CC Sphere")
        out = tmp_path / "out.aep"
        app.project.save(out)
        layer2 = get_layer(parse_aep(out).project, "effect_3dPoint")
        assert layer2.effects is not None
        assert [e.match_name for e in layer2.effects] == ["CC Sphere", "CC Sphere"]

    @staticmethod
    def _parade_layout(layer: AVLayer) -> list[str]:
        """The Effect Parade's direct chunks, `engv` with its value."""
        assert layer.effects is not None
        list(layer.effects.properties)
        tdgp = layer.effects._tdgp
        assert tdgp is not None
        return [
            f"engv {int.from_bytes(c.data, 'big')}"
            if c.chunk_type == "engv"
            else getattr(c, "value", None) or c.chunk_type
            for c in tdgp.chunks
            if c.chunk_type in ("tdmn", "engv")
        ]

    def test_added_puppet_stores_its_engine_version(self, tmp_path: Path) -> None:
        """AE 2026 stores `engv` 2 between every Puppet's `tdmn` and its
        `sspc`; without it, AE loads the instance with the Legacy engine
        (Puppet Engine reads 1 and its Advanced parameters are hidden)."""
        app = parse_aep(SAMPLES_DIR / "effects.aep")
        layer = get_layer(app.project, "effect_puppet")
        assert layer.effects is not None
        layer.effects.add_property("ADBE FreePin3")
        out = tmp_path / "out.aep"
        app.project.save(out)

        layer2 = get_layer(parse_aep(out).project, "effect_puppet")
        assert self._parade_layout(layer2) == [
            "ADBE FreePin3",
            "engv 2",
            "ADBE FreePin3",
            "engv 2",
            "ADBE Group End",
        ]

    def test_removed_puppet_takes_its_engine_version(self) -> None:
        app = parse_aep(SAMPLES_DIR / "effects.aep")
        layer = get_layer(app.project, "effect_puppet")
        assert layer.effects is not None
        layer.effects.add_property("ADBE FreePin3").remove()
        assert self._parade_layout(layer) == [
            "ADBE FreePin3",
            "engv 2",
            "ADBE Group End",
        ]

    def test_add_installed_effect_uses_pard_defaults_not_def_values(self) -> None:
        """AE's EfdG entry mirrors the first applied instance, but a
        freshly added instance is default-valued (value params dropped
        and re-synthesized).

        `2_gaussian_20_30.aep` has two Gaussian Blur 2 instances
        (Blurriness 20 and 30); the shared EfdG def carries the first
        (20), yet the added instance must use the pard default 25.
        """
        app = parse_aep(SAMPLES_DIR / "2_gaussian_20_30.aep")
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        added = self._add_from_definition(layer, "ADBE Gaussian Blur 2")
        blur = next(
            p for p in added.properties if p.match_name == "ADBE Gaussian Blur 2-0001"
        )
        assert blur.value == blur.default_value == 25.0

    def test_add_installed_effect_drops_source_animation(self) -> None:
        """A cloned effect must be STATIC even when the EfdG definition
        mirrors an animated first instance.

        In `2_gaussian_animated.aep` the Gaussian Blur 2 Blurriness is
        keyframed, so the EfdG def carries keyframes; the added instance
        must come out static at the pard default (no keyframes).
        """
        app = parse_aep(SAMPLES_DIR / "2_gaussian_animated.aep")
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        added = self._add_from_definition(layer, "ADBE Gaussian Blur 2")
        blur = next(
            p for p in added.properties if p.match_name == "ADBE Gaussian Blur 2-0001"
        )
        assert len(blur.keyframes) == 0
        assert blur.value == blur.default_value == 25.0

    def test_add_installed_effect_drops_source_expression(self) -> None:
        """A cloned effect must carry no expression even when the EfdG
        definition mirrors an expression.

        In `2_gaussian_expr.aep` the first Gaussian Blur 2 Blurriness has
        the expression `42`, so the EfdG def carries it; the added
        instance must come out static at the default with no expression
        (and must leave the existing instance's expression intact).
        """
        app = parse_aep(SAMPLES_DIR / "2_gaussian_expr.aep")
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        existing = [e for e in layer.effects if e.match_name == "ADBE Gaussian Blur 2"]
        added = self._add_from_definition(layer, "ADBE Gaussian Blur 2")
        blur = next(
            p for p in added.properties if p.match_name == "ADBE Gaussian Blur 2-0001"
        )
        assert blur.expression == ""
        assert blur.expression_enabled is False
        assert len(blur.keyframes) == 0
        assert blur.value == blur.default_value == 25.0
        # The pre-existing expression-bearing instance is untouched.
        first_blur = next(
            p
            for p in existing[0].properties
            if p.match_name == "ADBE Gaussian Blur 2-0001"
        )
        assert first_blur.expression == "42"

    def test_add_installed_effect_defaults_survive_roundtrip(
        self, tmp_path: Path
    ) -> None:
        """The default value persists through save + reparse."""
        app = parse_aep(SAMPLES_DIR / "2_gaussian_20_30.aep")
        layer = app.project.compositions[0].layers[0]
        assert layer.effects is not None
        self._add_from_definition(layer, "ADBE Gaussian Blur 2")
        out = tmp_path / "out.aep"
        app.project.save(out)
        layer2 = parse_aep(out).project.compositions[0].layers[0]
        assert layer2.effects is not None
        added = [e for e in layer2.effects if e.match_name == "ADBE Gaussian Blur 2"][
            -1
        ]
        blur = next(
            p for p in added.properties if p.match_name == "ADBE Gaussian Blur 2-0001"
        )
        assert blur.value == 25.0

    def test_clone_into_another_comp_clears_foreign_layer_ref(
        self, tmp_path: Path
    ) -> None:
        """`duplicate.aep`'s Set Matte takes its matte from layer B of
        DupSrc. A clone on a TestComp layer must not keep B's id, since After
        Effects refuses a file whose effect names a layer the composition
        does not contain."""
        app = parse_aep(COMPOSITION_SAMPLES_DIR / "duplicate.aep")
        layer = get_layer(app.project, "TestComp")
        self._add_from_definition(layer, "ADBE Set Matte3")
        out = tmp_path / "out.aep"
        app.project.save(out)

        written = get_layer(parse_aep(out).project, "TestComp").effects
        sspc = written.properties[-1]._backing_list_chunk(written._tdgp)
        assert collect_layer_ref_tdpi_ids(sspc) == set()

    """Tests for PropertyGroup.add_property() (text animator selectors)."""

    AEP = SAMPLES_DIR / "text_animator.aep"

    def _selectors(self, app: object) -> PropertyGroup:
        comp = app.project.compositions[0]
        layer = next(lyr for lyr in comp.layers if lyr.name == "Animate Me")
        animator = layer["ADBE Text Properties"]["ADBE Text Animators"].properties[0]
        sel = animator["ADBE Text Selectors"]
        assert isinstance(sel, PropertyGroup)
        return sel

    def test_selectors_group_is_indexed(self) -> None:
        sel = self._selectors(parse_aep(self.AEP))
        assert sel.property_type == PropertyType.INDEXED_GROUP
        assert sel.can_add_property("ADBE Text Wiggly Selector")
        assert sel.can_add_property("Range Selector")  # display name

    def test_add_each_selector_type(self) -> None:
        sel = self._selectors(parse_aep(self.AEP))
        expected = {
            "ADBE Text Selector": "Range Selector 2",  # sample already has 1
            "ADBE Text Wiggly Selector": "Wiggly Selector 1",
            "ADBE Text Expressible Selector": "Expression Selector 1",
        }
        for match_name, name in expected.items():
            s = sel.add_property(match_name)
            assert isinstance(s, PropertyGroup)
            assert s.match_name == match_name
            assert s.name == name
            assert s.can_set_enabled is True

    def test_range_selector_children(self) -> None:
        sel = self._selectors(parse_aep(self.AEP))
        rng = sel.add_property("ADBE Text Selector")
        assert isinstance(rng, PropertyGroup)
        assert [c.name for c in rng.properties] == [
            "Start",
            "End",
            "Offset",
            "Start",
            "End",
            "Offset",
            "Advanced",
        ]
        advanced = rng["ADBE Text Range Advanced"]
        assert isinstance(advanced, PropertyGroup)
        assert [c.name for c in advanced.properties] == [
            "Units",
            "Based On",
            "Mode",
            "Amount",
            "Shape",
            "Smoothness",
            "Ease High",
            "Ease Low",
            "Randomize Order",
            "Random Seed",
        ]

    def test_wiggly_and_expression_children(self) -> None:
        sel = self._selectors(parse_aep(self.AEP))
        wiggly = sel.add_property("ADBE Text Wiggly Selector")
        assert isinstance(wiggly, PropertyGroup)
        assert [c.name for c in wiggly.properties] == [
            "Mode",
            "Max Amount",
            "Min Amount",
            "Based On",
            "Wiggles/Second",
            "Correlation",
            "Temporal Phase",
            "Spatial Phase",
            "Lock Dimensions",
            "Random Seed",
        ]
        expr = sel.add_property("ADBE Text Expressible Selector")
        assert isinstance(expr, PropertyGroup)
        assert [c.name for c in expr.properties] == ["Based On", "Amount"]
        amount = expr.properties[1]
        assert isinstance(amount, Property)
        assert amount.value == [100.0, 100.0, 100.0]

    def test_selector_child_bounds_and_units(self) -> None:
        sel = self._selectors(parse_aep(self.AEP))
        rng = sel.add_property("ADBE Text Selector")
        assert isinstance(rng, PropertyGroup)
        start = rng.properties[0]  # ADBE Text Percent Start
        assert isinstance(start, Property)
        assert start.match_name == "ADBE Text Percent Start"
        assert start.min_value == -100
        assert start.max_value == 100
        assert start.units_text == "percent"

    def test_add_selectors_roundtrip(self, tmp_path: Path) -> None:
        app = parse_aep(self.AEP)
        sel = self._selectors(app)
        sel.add_property("ADBE Text Wiggly Selector")
        sel.add_property("ADBE Text Expressible Selector")
        sel.add_property("ADBE Text Selector")
        out = tmp_path / "out.aep"
        app.project.save(out)
        sel2 = self._selectors(parse_aep(out))
        assert [(s.name, s.match_name) for s in sel2.properties] == [
            ("Range Selector 1", "ADBE Text Selector"),
            ("Wiggly Selector 1", "ADBE Text Wiggly Selector"),
            ("Expression Selector 1", "ADBE Text Expressible Selector"),
            ("Range Selector 2", "ADBE Text Selector"),
        ]

    def test_selectors_removable(self) -> None:
        """Selectors are children of an indexed group, so removable."""
        sel = self._selectors(parse_aep(self.AEP))
        sel.add_property("ADBE Text Wiggly Selector")
        assert len(sel.properties) == 2
        sel.properties[1].remove()
        assert [s.match_name for s in sel.properties] == ["ADBE Text Selector"]


class TestAddTextAnimator:
    """Tests for PropertyGroup.add_property('ADBE Text Animator')."""

    AEP = (
        Path(__file__).parent.parent.parent
        / "samples"
        / "models"
        / "selection"
        / "selection_text_source_text.aep"
    )

    def _animators(self, app: object) -> PropertyGroup:
        comp = app.project.compositions[0]
        layer = next(lyr for lyr in comp.layers if isinstance(lyr, TextLayer))
        anims = layer["ADBE Text Properties"]["ADBE Text Animators"]
        assert isinstance(anims, PropertyGroup)
        return anims

    def test_animators_group_can_add(self) -> None:
        anims = self._animators(parse_aep(self.AEP))
        assert anims.property_type == PropertyType.INDEXED_GROUP
        assert anims.can_add_property("ADBE Text Animator")
        assert anims.can_add_property("Animator")  # display name

    def test_add_pristine_animator(self) -> None:
        """A fresh animator has an empty Selectors group + the 103-prop
        pool, matching AE; it is not yet modified."""
        anims = self._animators(parse_aep(self.AEP))
        a1 = anims.add_property("ADBE Text Animator")
        assert isinstance(a1, PropertyGroup)
        assert a1.name == "Animator 1"
        assert a1.can_set_enabled is True
        assert a1.is_modified is False
        assert [(c.name, c.match_name) for c in a1.properties] == [
            ("Selectors", "ADBE Text Selectors"),
            ("Properties", "ADBE Text Animator Properties"),
        ]
        sel = a1["ADBE Text Selectors"]
        assert isinstance(sel, PropertyGroup)
        assert sel.property_type == PropertyType.INDEXED_GROUP
        assert len(sel.properties) == 0
        assert len(a1["ADBE Text Animator Properties"].properties) == 103

    def test_animator_numbering(self) -> None:
        anims = self._animators(parse_aep(self.AEP))
        a1 = anims.add_property("ADBE Text Animator")
        a2 = anims.add_property("ADBE Text Animator")
        assert a1.name == "Animator 1"
        assert a2.name == "Animator 2"

    def test_animator_modified_after_adding_selector(self) -> None:
        anims = self._animators(parse_aep(self.AEP))
        a1 = anims.add_property("ADBE Text Animator")
        assert a1.is_modified is False
        a1["ADBE Text Selectors"].add_property("ADBE Text Selector")
        assert a1.is_modified is True

    def test_add_animator_roundtrip(self, tmp_path: Path) -> None:
        app = parse_aep(self.AEP)
        anims = self._animators(app)
        a1 = anims.add_property("ADBE Text Animator")
        a1["ADBE Text Selectors"].add_property("ADBE Text Wiggly Selector")
        anims.add_property("ADBE Text Animator")
        out = tmp_path / "out.aep"
        app.project.save(out)
        anims2 = self._animators(parse_aep(out))
        summary = [
            (
                a.name,
                len(a["ADBE Text Selectors"].properties),
                len(a["ADBE Text Animator Properties"].properties),
            )
            for a in anims2.properties
        ]
        assert summary == [("Animator 1", 1, 103), ("Animator 2", 0, 103)]


class TestAddAnimatorProperty:
    """add_property on ADBE Text Animator Properties (named-group
    exception: materialize a fixed-pool member in place)."""

    AEP = (
        Path(__file__).parent.parent.parent
        / "samples"
        / "models"
        / "selection"
        / "selection_text_source_text.aep"
    )

    def _props(self, app: object) -> PropertyGroup:
        comp = app.project.compositions[0]
        layer = next(lyr for lyr in comp.layers if isinstance(lyr, TextLayer))
        anims = layer["ADBE Text Properties"]["ADBE Text Animators"]
        pg = anims.add_property("ADBE Text Animator")["ADBE Text Animator Properties"]
        assert isinstance(pg, PropertyGroup)
        return pg

    def test_named_group_can_add(self) -> None:
        pg = self._props(parse_aep(self.AEP))
        assert pg.property_type == PropertyType.NAMED_GROUP
        assert pg.can_add_property("ADBE Text Position 3D")
        assert pg.can_add_property("Position")  # display name
        # The 8 variable-font axes are not addable.
        assert not pg.can_add_property("ADBE Text VF Axis 1")
        assert not pg.can_add_property("Not A Property")

    def test_add_materializes_in_place(self) -> None:
        """Adding keeps the pool position and count (103); idempotent."""
        pg = self._props(parse_aep(self.AEP))
        pos = pg.add_property("ADBE Text Position 3D")
        assert isinstance(pos, Property)
        assert pos.name == "Position"
        assert pos.property_index == 1  # Anchor Point is 0
        assert len(pg.properties) == 103
        # Idempotent: re-adding returns the same member, no new child.
        again = pg.add_property("ADBE Text Position 3D")
        assert again is pos
        assert len(pg.properties) == 103

    def test_added_property_parity(self) -> None:
        """An applied animator property carries units / isSpatial /
        canSetExpression matching AE (unlike the unapplied pool)."""
        pg = self._props(parse_aep(self.AEP))
        opacity = pg.add_property("ADBE Text Opacity")
        assert isinstance(opacity, Property)
        assert opacity.units_text == "percent"
        assert opacity.can_set_expression is True
        fill = pg.add_property("ADBE Text Fill Color")
        assert isinstance(fill, Property)
        assert fill.is_spatial is True
        assert fill.can_set_expression is True

    def test_add_by_display_name(self) -> None:
        pg = self._props(parse_aep(self.AEP))
        scale = pg.add_property("Scale")
        assert scale.match_name == "ADBE Text Scale 3D"

    def test_add_property_value_roundtrip(self, tmp_path: Path) -> None:
        app = parse_aep(self.AEP)
        pg = self._props(app)
        op = pg.add_property("ADBE Text Opacity")
        assert isinstance(op, Property)
        op.value = 40.0
        fill = pg.add_property("ADBE Text Fill Color")
        assert isinstance(fill, Property)
        fill.value = [0.0, 1.0, 0.0, 1.0]
        out = tmp_path / "out.aep"
        app.project.save(out)
        layer2 = next(
            lyr
            for lyr in parse_aep(out).project.compositions[0].layers
            if isinstance(lyr, TextLayer)
        )
        pg2 = layer2["ADBE Text Properties"]["ADBE Text Animators"].properties[0][
            "ADBE Text Animator Properties"
        ]
        assert len(pg2.properties) == 103
        op2 = next(p for p in pg2.properties if p.match_name == "ADBE Text Opacity")
        assert isinstance(op2, Property)
        assert op2.value == 40.0
        fill2 = next(
            p for p in pg2.properties if p.match_name == "ADBE Text Fill Color"
        )
        assert isinstance(fill2, Property)
        assert fill2.value == [0.0, 1.0, 0.0, 1.0]


class TestAddShapeElement:
    """Tests for PropertyGroup.add_property() (shape elements)."""

    BASE_AEP = (
        Path(__file__).parent.parent.parent
        / "samples"
        / "models"
        / "layer"
        / "gray_solid_1_above.aep"
    )

    # AE 2026 creation names per element type (ground truth).
    EXPECTED_NAMES = {
        "ADBE Vector Group": "Group 1",
        "ADBE Vector Shape - Rect": "Rectangle Path 1",
        "ADBE Vector Shape - Ellipse": "Ellipse Path 1",
        "ADBE Vector Shape - Star": "Polystar Path 1",
        "ADBE Vector Shape - Group": "Path 1",
        "ADBE Vector Graphic - Fill": "Fill 1",
        "ADBE Vector Graphic - Stroke": "Stroke 1",
        "ADBE Vector Graphic - G-Fill": "Gradient Fill 1",
        "ADBE Vector Graphic - G-Stroke": "Gradient Stroke 1",
        "ADBE Vector Filter - Merge": "Merge Paths 1",
        "ADBE Vector Filter - Offset": "Offset Paths 1",
        "ADBE Vector Filter - PB": "Pucker & Bloat 1",
        "ADBE Vector Filter - Repeater": "Repeater 1",
        "ADBE Vector Filter - RC": "Round Corners 1",
        "ADBE Vector Filter - Trim": "Trim Paths 1",
        "ADBE Vector Filter - Twist": "Twist 1",
        "ADBE Vector Filter - Roughen": "Wiggle Paths 1",
        "ADBE Vector Filter - Wiggler": "Wiggle Transform 1",
        "ADBE Vector Filter - Zigzag": "Zig Zag 1",
    }

    def _new_contents(self) -> tuple[object, PropertyGroup]:
        app = parse_aep(self.BASE_AEP)
        layer = app.project.compositions[0].add_shape()
        contents = layer["ADBE Root Vectors Group"]
        assert isinstance(contents, PropertyGroup)
        return app, contents

    def test_add_every_element_type(self) -> None:
        """Every addable element creates with AE's creation name."""
        _app, contents = self._new_contents()
        for match_name, expected_name in self.EXPECTED_NAMES.items():
            el = contents.add_property(match_name)
            assert isinstance(el, PropertyGroup)
            assert el.match_name == match_name
            assert el.name == expected_name
        assert len(contents.properties) == len(self.EXPECTED_NAMES)

    def test_add_rect_minimal_chunks(self) -> None:
        """A new element is a named empty group; children stay AE-side
        defaults (synthesized, not written to binary)."""
        _app, contents = self._new_contents()
        rect = contents.add_property("ADBE Vector Shape - Rect")
        assert isinstance(rect, PropertyGroup)
        assert rect._tdgp is not None
        assert [
            getattr(c, "list_type", None) or c.chunk_type for c in rect._tdgp.chunks
        ] == ["tdsb", "tdsn", "tdmn"]
        assert [c.name for c in rect.properties] == [
            "Shape Direction",
            "Size",
            "Position",
            "Roundness",
        ]

    def test_add_group_carries_mandatory_subgroups(self) -> None:
        """A Vector Group is created with contents, transform and
        material subgroups; its contents accepts nested adds."""
        _app, contents = self._new_contents()
        group = contents.add_property("ADBE Vector Group")
        assert isinstance(group, PropertyGroup)
        inner = group["ADBE Vectors Group"]
        assert isinstance(inner, PropertyGroup)
        assert inner.property_type == PropertyType.INDEXED_GROUP
        assert inner.can_add_property("ADBE Vector Shape - Ellipse")
        nested = inner.add_property("ADBE Vector Shape - Ellipse")
        # Numbering is per container: this is the first ellipse here.
        assert nested.name == "Ellipse Path 1"

    def test_numbering_per_type_and_container(self) -> None:
        _app, contents = self._new_contents()
        contents.add_property("ADBE Vector Shape - Rect")
        contents.add_property("ADBE Vector Graphic - Fill")
        second = contents.add_property("ADBE Vector Shape - Rect")
        assert second.name == "Rectangle Path 2"

    def test_add_elements_roundtrip(self, tmp_path: Path) -> None:
        """Elements (incl. nested and non-adjacent same-type) survive
        save/reload in order."""
        app, contents = self._new_contents()
        group = contents.add_property("ADBE Vector Group")
        assert isinstance(group, PropertyGroup)
        group["ADBE Vectors Group"].add_property("ADBE Vector Shape - Star")
        contents.add_property("ADBE Vector Shape - Rect")
        contents.add_property("ADBE Vector Graphic - Fill")
        contents.add_property("ADBE Vector Shape - Rect")
        out = tmp_path / "out.aep"
        app.project.save(out)
        comp2 = parse_aep(out).project.compositions[0]
        layer2 = next(lyr for lyr in comp2.layers if isinstance(lyr, ShapeLayer))
        contents2 = layer2["ADBE Root Vectors Group"]
        assert isinstance(contents2, PropertyGroup)
        assert [e.name for e in contents2.properties] == [
            "Group 1",
            "Rectangle Path 1",
            "Fill 1",
            "Rectangle Path 2",
        ]
        group2 = contents2.properties[0]
        assert isinstance(group2, PropertyGroup)
        inner2 = group2["ADBE Vectors Group"]
        assert isinstance(inner2, PropertyGroup)
        assert [e.name for e in inner2.properties] == ["Polystar Path 1"]

    def test_add_fill_then_set_color(self, tmp_path: Path) -> None:
        """A new element's synthesized child accepts writes that
        survive reload."""
        app, contents = self._new_contents()
        fill = contents.add_property("ADBE Vector Graphic - Fill")
        assert isinstance(fill, PropertyGroup)
        color = next(p for p in fill.properties if p.name == "Color")
        assert isinstance(color, Property)
        color.value = [0.0, 1.0, 0.0, 1.0]
        out = tmp_path / "out.aep"
        app.project.save(out)
        comp2 = parse_aep(out).project.compositions[0]
        layer2 = next(lyr for lyr in comp2.layers if isinstance(lyr, ShapeLayer))
        contents2 = layer2["ADBE Root Vectors Group"]
        assert isinstance(contents2, PropertyGroup)
        fill2 = contents2.properties[0]
        assert isinstance(fill2, PropertyGroup)
        color2 = next(p for p in fill2.properties if p.name == "Color")
        assert isinstance(color2, Property)
        assert color2.value == [0.0, 1.0, 0.0, 1.0]

    def test_add_to_contents_rejects_non_shape_names(self) -> None:
        _app, contents = self._new_contents()
        with pytest.raises(ValueError, match="Cannot add property"):
            contents.add_property("ADBE Mask Atom")
        with pytest.raises(ValueError, match="Cannot add property"):
            contents.add_property("ADBE Slider Control")

    def test_filter_children_synthesized(self) -> None:
        """Shape filters report their full child sets (from specs),
        matching ExtendScript - including the nested Wiggle Transform."""
        _app, contents = self._new_contents()
        expected = {
            "ADBE Vector Filter - Merge": ["Mode"],
            "ADBE Vector Filter - Trim": [
                "Start",
                "End",
                "Offset",
                "Trim Multiple Shapes",
            ],
            "ADBE Vector Filter - Twist": ["Angle", "Center"],
            "ADBE Vector Filter - Zigzag": ["Size", "Ridges per segment", "Points"],
        }
        for match_name, child_names in expected.items():
            el = contents.add_property(match_name)
            assert isinstance(el, PropertyGroup)
            assert [c.name for c in el.properties] == child_names

        wiggler = contents.add_property("ADBE Vector Filter - Wiggler")
        assert isinstance(wiggler, PropertyGroup)
        transform = wiggler["ADBE Vector Wiggler Transform"]
        assert isinstance(transform, PropertyGroup)
        assert [c.name for c in transform.properties] == [
            "Anchor Point",
            "Position",
            "Scale",
            "Rotation",
        ]
        assert transform.can_set_enabled is False

    def test_filter_child_bounds_and_units(self) -> None:
        """Synthesized filter children carry the min/max and units
        ExtendScript reports."""
        _app, contents = self._new_contents()
        trim = contents.add_property("ADBE Vector Filter - Trim")
        assert isinstance(trim, PropertyGroup)
        start = trim.properties[0]
        assert isinstance(start, Property)
        assert start.name == "Start"
        assert start.min_value == 0
        assert start.max_value == 100
        assert start.units_text == "percent"

    def test_path_element_has_shape_direction(self) -> None:
        """The Path element exposes Shape Direction + Path (the path
        property is spatial), matching ExtendScript."""
        _app, contents = self._new_contents()
        path = contents.add_property("ADBE Vector Shape - Group")
        assert isinstance(path, PropertyGroup)
        assert [c.name for c in path.properties] == ["Shape Direction", "Path"]
        path_prop = path.properties[1]
        assert isinstance(path_prop, Property)
        assert path_prop.is_spatial is True

    def test_add_path_value_is_empty_shape(self) -> None:
        """A fresh Path element's value is an empty Shape, not None
        (the empty bezier path carries no ldat chunk)."""
        from py_aep.models.properties.shape import Shape

        _app, contents = self._new_contents()
        path = contents.add_property("ADBE Vector Shape - Group")
        assert isinstance(path, PropertyGroup)
        path_prop = path["ADBE Vector Shape"]
        assert isinstance(path_prop, Property)
        assert path_prop.name == "Path"
        value = path_prop.value
        assert isinstance(value, Shape)
        assert value.vertices == []

    def test_set_path_geometry_marks_normalized_and_roundtrips(
        self, tmp_path: Path
    ) -> None:
        """Setting a from-scratch Shape writes a `normalized` shph (bit 0)
        and the absolute vertices survive reload. Without bit 0 AE reads
        the normalized points as literal coordinates (AE 2026 verified)."""
        from py_aep.binary.utils import find_by_type, recursive_find
        from py_aep.models.properties.shape import Shape

        app, contents = self._new_contents()
        path = contents.add_property("ADBE Vector Shape - Group")
        assert isinstance(path, PropertyGroup)
        path_prop = path["ADBE Vector Shape"]
        assert isinstance(path_prop, Property)
        tri = [[100.0, 100.0], [300.0, 100.0], [200.0, 280.0]]
        path_prop.value = Shape(tri, closed=True)

        out = tmp_path / "path.aep"
        app.project.save(out)
        reparsed = parse_aep(out).project
        rifx = reparsed._rifx
        shph = find_by_type(
            chunks=recursive_find(rifx.chunks, list_type="shap")[0].chunks,
            chunk_type="shph",
        )
        assert shph.normalized is True
        assert shph.open is False

        comp2 = reparsed.compositions[0]
        layer2 = next(lyr for lyr in comp2.layers if isinstance(lyr, ShapeLayer))
        contents2 = layer2["ADBE Root Vectors Group"]
        assert isinstance(contents2, PropertyGroup)
        path2 = contents2.properties[0]
        assert isinstance(path2, PropertyGroup)
        verts2 = path2["ADBE Vector Shape"].value.vertices
        for got, want in zip(verts2, tri):
            assert got == pytest.approx(want, abs=1e-3)

    def test_set_vector_position_survives_reload(self, tmp_path: Path) -> None:
        """Setting a shape group's Vector Position writes the canonical
        tdb4 flags AE honours (else AE silently shows 0,0; AE 2026
        verified) and the value survives reload."""
        app, contents = self._new_contents()
        group = contents.add_property("ADBE Vector Group")
        assert isinstance(group, PropertyGroup)
        transform = group["ADBE Vector Transform Group"]
        assert isinstance(transform, PropertyGroup)
        pos = next(p for p in transform.properties if p.name == "Position")
        assert isinstance(pos, Property)
        pos.value = [200.0, 160.0]
        assert pos._tdb4 is not None
        assert pos._tdb4._spatial_static_flags == 0x0F
        assert pos._tdb4._pad2a == 3
        assert pos._tdb4._value_hint_type == 0xFFFF
        assert pos._tdb4._property_category == 0x09

        out = tmp_path / "vpos.aep"
        app.project.save(out)
        comp2 = parse_aep(out).project.compositions[0]
        layer2 = next(lyr for lyr in comp2.layers if isinstance(lyr, ShapeLayer))
        group2 = layer2["ADBE Root Vectors Group"].properties[0]
        assert isinstance(group2, PropertyGroup)
        pos2 = next(
            p
            for p in group2["ADBE Vector Transform Group"].properties
            if p.name == "Position"
        )
        assert pos2.value == [200.0, 160.0]


class TestRoundtripName:
    """Roundtrip: modify PropertyBase.name and verify save/reload."""

    def test_modify_effect_group_name(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "2_gaussian.aep").project
        layer = get_first_layer(project)
        effect = layer.effects.properties[0]
        assert effect.name == "Gaussian Blur"

        effect.name = "My Blur"
        out = tmp_path / "renamed_effect.aep"
        project.save(out)

        project2 = parse_aep(out).project
        layer2 = get_first_layer(project2)
        assert layer2.effects.properties[0].name == "My Blur"

    def test_modify_mask_name(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "mask_add.aep").project
        layer = get_first_layer(project)
        mask = layer.masks.properties[0]
        assert isinstance(mask, MaskPropertyGroup)

        mask.name = "Custom Mask"
        out = tmp_path / "renamed_mask.aep"
        project.save(out)

        project2 = parse_aep(out).project
        layer2 = get_first_layer(project2)
        mask2 = layer2.masks.properties[0]
        assert mask2.name == "Custom Mask"


class TestRoundtripProxyBody:
    """Roundtrip: modify synthesized (ProxyBody-backed) property attributes."""

    @staticmethod
    def _find_synthesized_effect_prop(
        layer: Layer, effect_index: int, match_name: str
    ) -> Property:
        """Find a synthesized effect property by match name."""
        effect = layer.effects.properties[effect_index]
        assert isinstance(effect, PropertyGroup)
        for prop in effect.properties:
            if isinstance(prop, Property) and prop.match_name == match_name:
                return prop
        raise AssertionError(f"Property {match_name} not found in effect")

    def test_synthesized_effect_property_is_attached(self) -> None:
        """Synthesized effect properties are attached before user code sees them."""
        project = parse_aep(SAMPLES_DIR / "2_gaussian.aep").project
        layer = get_first_layer(project)
        effect = layer.effects.properties[0]
        blur = self._find_synthesized_effect_prop(layer, 0, "ADBE Gaussian Blur 2-0001")

        assert isinstance(effect, PropertyGroup)
        assert blur.parent_property is effect

    def test_modify_synthesized_value(self, tmp_path: Path) -> None:
        """Modify the value of a synthesized (default) effect property."""
        project = parse_aep(SAMPLES_DIR / "2_gaussian.aep").project
        layer = get_first_layer(project)
        blur = self._find_synthesized_effect_prop(layer, 0, "ADBE Gaussian Blur 2-0001")
        original = blur.value
        blur.value = 42.0
        out = tmp_path / "proxy_value.aep"
        project.save(out)

        project2 = parse_aep(out).project
        layer2 = get_first_layer(project2)
        blur2 = self._find_synthesized_effect_prop(
            layer2, 0, "ADBE Gaussian Blur 2-0001"
        )
        assert blur2.value == 42.0
        assert blur2.value != original

    def test_synthesized_enabled_read_only(self) -> None:
        """Effect-parameter `enabled` is read-only (AE `canSetEnabled` is False)."""
        project = parse_aep(SAMPLES_DIR / "2_gaussian.aep").project
        layer = get_first_layer(project)
        blur = self._find_synthesized_effect_prop(layer, 0, "ADBE Gaussian Blur 2-0001")
        assert blur.enabled is True
        assert blur.can_set_enabled is False
        with pytest.raises(AttributeError):
            blur.enabled = False

    def test_synthesized_effect_param_name_rejected(self) -> None:
        """An effect parameter cannot be renamed: its parent is a NAMED group.

        AE 2026: `param.name = "x"` throws "Can not 'set name' this property,
        because parent is not an INDEXED_GROUP" for a Gaussian Blur param and
        for a Slider Control param alike; only the effect itself, whose parent
        is the indexed Effect Parade, can be renamed.
        """
        project = parse_aep(SAMPLES_DIR / "2_gaussian.aep").project
        layer = get_first_layer(project)
        blur = self._find_synthesized_effect_prop(layer, 0, "ADBE Gaussian Blur 2-0001")
        with pytest.raises(ValueError, match="not an indexed group"):
            blur.name = "Custom Blur Name"

    def test_effect_group_name_is_writable(self, tmp_path: Path) -> None:
        """The effect itself renames and round-trips."""
        project = parse_aep(SAMPLES_DIR / "2_gaussian.aep").project
        layer = get_first_layer(project)
        assert layer.effects is not None
        effect = layer.effects.properties[0]
        effect.name = "Custom Blur Name"
        out = tmp_path / "proxy_name.aep"
        project.save(out)

        project2 = parse_aep(out).project
        layer2 = get_first_layer(project2)
        assert layer2.effects is not None
        assert layer2.effects.properties[0].name == "Custom Blur Name"


class TestValueValidation:
    """Tests for Property.value setter min/max validation."""

    def test_scalar_below_min_raises(self) -> None:
        """Setting a scalar value below min_value raises ValueError."""
        # Fresh parse (not the cached parse_project_fresh): _deanimate mutates the
        # property, which would corrupt the session-shared cached Project.
        project = parse_aep(SAMPLES_DIR / "property_types.aep").project
        layer = get_layer(project, "property_1D_opacity")
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        _deanimate(opacity)
        assert opacity.has_min
        assert opacity.min_value == 0
        with pytest.raises(ValueError, match="must be >= 0"):
            opacity.value = -10.0

    def test_scalar_above_max_raises(self) -> None:
        """Setting a scalar value above max_value raises ValueError."""
        project = parse_aep(SAMPLES_DIR / "property_types.aep").project
        layer = get_layer(project, "property_1D_opacity")
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        _deanimate(opacity)
        assert opacity.has_max
        assert opacity.max_value == 100
        with pytest.raises(ValueError, match="must be <= 100"):
            opacity.value = 150.0

    def test_valid_value_accepted(self) -> None:
        """Setting a value within bounds does not raise."""
        project = parse_aep(SAMPLES_DIR / "property_types.aep").project
        layer = get_layer(project, "property_1D_opacity")
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        _deanimate(opacity)
        opacity.value = 50.0
        assert opacity.value == 50.0

    def test_wrong_list_length_raises(self) -> None:
        """Setting a list with wrong number of dimensions raises ValueError."""
        project = parse_aep(SAMPLES_DIR / "property_types.aep").project
        layer = get_layer(project, "property_3D_position")
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        _deanimate(position)
        assert position.dimensions == 3
        with pytest.raises(ValueError, match="expected 3 elements, got 2"):
            position.value = [100.0, 200.0]

    def test_list_on_scalar_raises(self) -> None:
        """Setting a list on a scalar (1D) property raises TypeError."""
        project = parse_aep(SAMPLES_DIR / "property_types.aep").project
        layer = get_layer(project, "property_1D_opacity")
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        _deanimate(opacity)
        assert opacity.dimensions == 1
        with pytest.raises(TypeError, match="expected a number, got list"):
            opacity.value = [50.0, 60.0]

    def test_scalar_on_multidim_raises(self) -> None:
        """Setting a scalar on a multi-dimensional property raises TypeError."""
        project = parse_aep(SAMPLES_DIR / "property_types.aep").project
        layer = get_layer(project, "property_3D_position")
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        _deanimate(position)
        assert position.dimensions == 3
        with pytest.raises(TypeError, match="expected a sequence of 3 elements"):
            position.value = 42.0


class TestValueInPlaceMutation:
    """Regression: re-assigning a mutated list value must write through.

    The value setter early-returns when re-assigning the identical object,
    which is correct only for complex write-through types. A plain list read,
    mutated in place, and re-assigned must still reach the cdat chunk.
    """

    def test_inplace_list_mutation_roundtrips(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "is_modified_false.aep").project
        layer = project.compositions[0].layers[0]
        pos = _find_property(layer, "ADBE Position")
        assert pos is not None
        original = list(pos.value)

        v = pos.value
        v[0] = original[0] + 123.0  # mutate in place
        pos.value = v  # re-assign the SAME object

        out = tmp_path / "out.aep"
        project.save(out)
        project2 = parse_aep(out).project
        pos2 = _find_property(project2.compositions[0].layers[0], "ADBE Position")
        assert pos2 is not None
        assert pos2.value[0] == pytest.approx(original[0] + 123.0)


def _find_descendant(node: Layer | PropertyGroup, match_name: str) -> Property | None:
    """Recursively find a leaf Property by match name under a layer/group."""
    for child in node:
        if isinstance(child, Property) and child.match_name == match_name:
            return child
        if isinstance(child, PropertyGroup):
            found = _find_descendant(child, match_name)
            if found is not None:
                return found
    return None


class TestPlaceholderBoundsValueSetter:
    """Setting a value on properties carrying AE's `[0.0]` placeholder bounds.

    AE writes a `[0.0]` tdum/tduM placeholder for Scale, the separated
    Position followers, and Time Remapping. py_aep used to read this as a
    real `max=0` and reject any non-zero value on the static `.value` setter.
    The placeholder is now suppressed for the value setter, and for Scale /
    separated Position on the read API too, matching ExtendScript. Time
    Remapping keeps its read bounds (ExtendScript reports `hasMax=True`/
    `maxValue=0`) while the setter no longer enforces them.
    """

    SAMPLE = PROPERTY_SAMPLES_DIR / "transform_separated.aep"

    def _layer(self) -> Layer:
        return parse_aep(self.SAMPLE).project.compositions[0].layers[0]

    def test_set_time_remapping_value(self) -> None:
        tr = _find_descendant(self._layer(), "ADBE Time Remapping")
        assert tr is not None and not tr.keyframes
        tr.value = 5.0  # used to raise "must be <= 0.0"
        assert tr.value == pytest.approx(5.0)
        # Read bounds still match ExtendScript (hasMax True, maxValue 0).
        assert tr.has_max is True
        assert tr.max_value == 0

    def test_set_separated_position_dimension(self) -> None:
        px = _find_descendant(self._layer(), "ADBE Position_0")
        assert px is not None and not px.keyframes
        px.value = -50.0  # used to raise; only 0.0 was accepted
        assert px.value == pytest.approx(-50.0)
        # ExtendScript reports no bounds for separated Position dimensions.
        assert px.has_min is False
        assert px.has_max is False

    def test_set_scale_value(self) -> None:
        scale = _find_descendant(self._layer(), "ADBE Scale")
        assert scale is not None and not scale.keyframes
        scale.value = [150.0, 150.0, 150.0]
        # A 2-D layer reports Scale Z as 100 whatever was written.
        assert scale.value == pytest.approx([150.0, 150.0, 100.0])
        assert scale.has_max is False

    def test_real_bounds_still_enforced(self) -> None:
        op = _find_descendant(self._layer(), "ADBE Opacity")
        assert op is not None
        assert (op.min_value, op.max_value) == (0, 100)
        with pytest.raises(ValueError):
            op.value = 150.0

    def test_min_zero_bound_still_enforced(self) -> None:
        # Regression guard: a property with a real min=0 but a placeholder
        # (all-zero) max must still reject negatives. A prior fix wrongly
        # dropped the min whenever the max was absent, letting AE-invalid
        # negatives through for ~24 props (stroke width, light/camera, etc.).
        project = parse_aep(VERSIONS_DIR / "ae2026" / "complete.aep").project
        falloff = None
        for comp in project.compositions:
            for layer in comp.layers:
                p = _find_descendant(layer, "ADBE Light Falloff Distance")
                if p is not None and not p.keyframes:
                    falloff = p
                    break
            if falloff is not None:
                break
        assert falloff is not None
        assert falloff.min_value == 0
        with pytest.raises(ValueError):
            falloff.value = -5.0
        falloff.value = 50.0  # positive accepted (placeholder max not enforced)
        assert falloff.value == pytest.approx(50.0)

    def test_roundtrip_is_byte_identical(self, tmp_path: Path) -> None:
        # Parsing (which reads the suppressed bounds) must not mutate chunks.
        raw = self.SAMPLE.read_bytes()
        out = tmp_path / "rt.aep"
        parse_aep(self.SAMPLE).project.save(out)
        assert out.read_bytes() == raw

    def test_unbounded_props_match_extendscript(self) -> None:
        # Properties ExtendScript reports as unbounded must not over-report
        # bounds: fully-unbounded (channel blend, given a UI-range fallback)
        # and placeholder-max (light props with an all-zero [0.0] tduM).
        project = parse_aep(VERSIONS_DIR / "ae2026" / "complete.aep").project
        found: dict[str, Property] = {}

        def collect(node: Layer | PropertyGroup) -> None:
            for p in node:
                if isinstance(p, Property):
                    found.setdefault(p.match_name, p)
                elif isinstance(p, PropertyGroup):
                    collect(p)

        for comp in project.compositions:
            for layer in comp.layers:
                collect(layer)

        # Fully unbounded in ExtendScript (hasMin=False, hasMax=False):
        rb = found["ADBE R Channel Blend"]
        assert (rb.has_min, rb.has_max) == (False, False)
        # Light Falloff Distance: ES hasMin=True, hasMax=False (placeholder max).
        lf = found["ADBE Light Falloff Distance"]
        assert (lf.has_min, lf.has_max) == (True, False)
        # Light Intensity: ES hasMin=False, hasMax=False.
        li = found["ADBE Light Intensity"]
        assert (li.has_min, li.has_max) == (False, False)

    @staticmethod
    def _first(sample: Path, match_name: str) -> Property:
        for comp in parse_aep(sample).project.compositions:
            for layer in comp.layers:
                prop = _find_descendant(layer, match_name)
                if prop is not None:
                    return prop
        raise AssertionError(match_name)

    @pytest.mark.parametrize(
        ("sample", "match_name"),
        [
            (SAMPLES_DIR / "gradient.aep", "ADBE Vector Rect Size"),
            (LAYER_SAMPLES_DIR / "shape_source_rect.aep", "ADBE Vector Ellipse Size"),
            (SAMPLES_DIR.parent / "view" / "draft3d_false.aep", "ADBE Camera Aperture"),
        ],
    )
    def test_stored_max_is_not_a_bound(self, sample: Path, match_name: str) -> None:
        # The file stores a max of 32000 or 0, AE 2026 reports none.
        prop = self._first(sample, match_name)
        assert (prop.has_min, prop.min_value, prop.has_max) == (True, 0, False)

    def test_size_above_stored_max(self) -> None:
        # AE 2026 accepts a Size above the stored 32000.
        size = self._first(SAMPLES_DIR / "gradient.aep", "ADBE Vector Rect Size")
        size.value = [40000.0, 100.0]
        assert size.value == pytest.approx([40000.0, 100.0])


class TestIsInterpolationTypeValid:
    """Truth table probed against AE 2026 (2026-07-14 probe run): every type
    is valid for normal properties; marker / source text / checkbox /
    dropdown are HOLD-only; a property that cannot vary over time (Layer
    Control) rejects all three; integer sliders interpolate fully; an
    out-of-enum argument raises instead of returning False."""

    ALL = (
        KeyframeInterpolationType.LINEAR,
        KeyframeInterpolationType.BEZIER,
        KeyframeInterpolationType.HOLD,
    )

    def _table(self, prop: Property) -> tuple[bool, ...]:
        return tuple(prop.is_interpolation_type_valid(t) for t in self.ALL)

    def test_transform_properties_accept_all(self) -> None:
        project = parse_aep(SAMPLES_DIR / "is_modified_false.aep").project
        layer = project.compositions[0].layers[0]
        for match in (
            "ADBE Position",
            "ADBE Scale",
            "ADBE Rotate Z",
            "ADBE Opacity",
            "ADBE Anchor Point",
        ):
            prop = layer.transform[match]
            assert isinstance(prop, Property)
            assert self._table(prop) == (True, True, True), match

    def test_marker_is_hold_only(self) -> None:
        project = parse_aep(SAMPLES_DIR.parent / "marker" / "layer_marker.aep").project
        layer = project.compositions[0].layers[0]
        marker = layer.marker
        assert marker is not None
        assert self._table(marker) == (False, False, True)

    def test_source_text_is_hold_only(self) -> None:
        project = parse_aep(SAMPLES_DIR.parent / "text" / "text_ranges.aep").project
        layer = next(
            ly
            for comp in project.compositions
            for ly in comp.layers
            if isinstance(ly, TextLayer)
        )
        prop = layer["ADBE Text Properties"]["ADBE Text Document"]
        assert isinstance(prop, Property)
        assert self._table(prop) == (False, False, True)

    def test_mask_shape_accepts_all(self) -> None:
        project = parse_aep(SAMPLES_DIR / "mask_add.aep").project
        layer = project.compositions[0].layers[0]
        mask = layer.masks[0]
        shape = mask["ADBE Mask Shape"]
        assert isinstance(shape, Property)
        assert self._table(shape) == (True, True, True)

    def test_effect_controls(self) -> None:
        project = parse_aep(SAMPLES_DIR / "is_modified_false.aep").project
        layer = project.compositions[0].layers[0]
        parade = layer.effects
        assert parade is not None

        slider = parade.add_property("ADBE Slider Control").properties[0]
        assert self._table(slider) == (True, True, True)

        checkbox = parade.add_property("ADBE Checkbox Control").properties[0]
        assert self._table(checkbox) == (False, False, True)

        dropdown = parade.add_property("ADBE Dropdown Control").properties[0]
        assert self._table(dropdown) == (False, False, True)

        layer_ctl = parade.add_property("ADBE Layer Control").properties[0]
        assert self._table(layer_ctl) == (False, False, False)

    def test_invalid_type_raises(self) -> None:
        project = parse_aep(SAMPLES_DIR / "is_modified_false.aep").project
        prop = project.compositions[0].layers[0].transform["ADBE Position"]
        assert isinstance(prop, Property)
        with pytest.raises(ValueError):
            prop.is_interpolation_type_valid(9999)
        with pytest.raises(TypeError):
            prop.is_interpolation_type_valid("hold")  # type: ignore[arg-type]


class TestHoldOnlyStreams:
    """`hold_only_streams.aep` holds After Effects 2026 setting and keying a
    light's Falloff, a camera's Iris Shape and its Depth of Field. These
    streams vary over time but take HOLD keys only."""

    AEP = SAMPLES_DIR / "hold_only_streams.aep"
    STREAMS = (
        ("light", "ADBE Light Options Group", "ADBE Light Falloff Type", 2, 3),
        ("camera", "ADBE Camera Options Group", "ADBE Iris Shape", 3, 5),
        ("camera", "ADBE Camera Options Group", "ADBE Camera Depth of Field", 1, 0),
    )
    ALL = TestIsInterpolationTypeValid.ALL

    def test_vary_with_hold_keys_only(self) -> None:
        """Stored by AE or synthesized, a Layer Styles menu included."""
        comp = parse_aep(self.AEP).project.compositions[0]
        props = []
        for _, group, name, _, _ in self.STREAMS:
            for mode in ("static", "keyed"):
                props.append(comp.layer(f"{mode} {name}")[group][name])
        layer = comp.add_solid([0.5, 0.5, 0.5], "s", 100, 100)
        props.append(
            next(
                p
                for p in layer._leaf_properties()
                if p.match_name == "dropShadow/mode2"
            )
        )
        for prop in props:
            assert prop.can_vary_over_time, prop.match_name
            valid = tuple(prop.is_interpolation_type_valid(t) for t in self.ALL)
            assert valid == (False, False, True), prop.match_name
            for key in prop.keyframes:
                assert key.in_interpolation_type == KeyframeInterpolationType.HOLD

    def test_written_like_after_effects(self, tmp_path: Path) -> None:
        """Each stream py sets or keys is stored byte for byte as After
        Effects stores it, HOLD keys included."""
        app = py_aep_new()
        comp = app.project.root_folder.add_comp("c", 1920, 1080, 1.0, 10.0, 24.0)
        for kind, group, name, first, second in self.STREAMS:
            for mode in ("static", "keyed"):
                label = f"{mode} {name}"
                if kind == "light":
                    layer = comp.add_light(label, [960, 540])
                    layer.light_type = LightType.POINT
                else:
                    layer = comp.add_camera(label, [960, 540])
                prop = layer[group][name]
                if mode == "static":
                    prop.value = first
                else:
                    prop.set_value_at_time(0.0, first)
                    prop.set_value_at_time(1.0, second)
        out = tmp_path / "out.aep"
        app.project.save(out)

        theirs = parse_aep(self.AEP).project.compositions[0]
        ours = parse_aep(out).project.compositions[0]
        for _, group, name, _, _ in self.STREAMS:
            for mode in ("static", "keyed"):
                label = f"{mode} {name}"
                expected = theirs.layer(label)[group][name]._tdbs
                written = ours.layer(label)[group][name]._tdbs
                assert [_chunk_bytes(c) for c in written.chunks] == [
                    _chunk_bytes(c) for c in expected.chunks
                ], label


class TestKeyframeInterpolationTypeGuard:
    """The in/out interpolation setters are gated on
    `is_interpolation_type_valid`, so a hold-only property cannot be given
    a LINEAR/BEZIER byte AE never writes."""

    SIDES = ("in_interpolation_type", "out_interpolation_type")

    def _marker_keyframe(self) -> Keyframe:
        project = parse_aep(SAMPLES_DIR.parent / "marker" / "layer_marker.aep").project
        marker = project.compositions[0].layers[0].marker
        assert marker is not None
        return marker.keyframes[0]

    @pytest.mark.parametrize("side", SIDES)
    @pytest.mark.parametrize(
        "interp",
        [KeyframeInterpolationType.LINEAR, KeyframeInterpolationType.BEZIER],
    )
    def test_hold_only_property_rejects_non_hold(
        self, side: str, interp: KeyframeInterpolationType
    ) -> None:
        kf = self._marker_keyframe()
        with pytest.raises(ValueError, match="not a valid interpolation type"):
            setattr(kf, side, interp)
        assert getattr(kf, side) == KeyframeInterpolationType.HOLD

    @pytest.mark.parametrize("side", SIDES)
    def test_hold_only_property_accepts_hold(self, side: str) -> None:
        # A no-op rewrite of an AE-written marker keyframe must not raise.
        kf = self._marker_keyframe()
        setattr(kf, side, KeyframeInterpolationType.HOLD)
        assert getattr(kf, side) == KeyframeInterpolationType.HOLD

    @pytest.mark.parametrize("side", SIDES)
    @pytest.mark.parametrize(
        "interp",
        [
            KeyframeInterpolationType.LINEAR,
            KeyframeInterpolationType.BEZIER,
            KeyframeInterpolationType.HOLD,
        ],
    )
    def test_normal_property_accepts_every_type(
        self, side: str, interp: KeyframeInterpolationType
    ) -> None:
        project = parse_aep(SAMPLES_DIR / "keyframe_interpolation.aep").project
        layer = get_comp(project, "keyframe_LINEAR").layers[0]
        prop = _find_property(layer, "ADBE Position")
        setattr(prop.keyframes[0], side, interp)
        assert getattr(prop.keyframes[0], side) == interp

    @pytest.mark.parametrize("side", SIDES)
    def test_out_of_enum_value_rejected(self, side: str) -> None:
        kf = self._marker_keyframe()
        with pytest.raises(ValueError):
            setattr(kf, side, 9999)
        with pytest.raises(TypeError):
            setattr(kf, side, "hold")


class TestRoundtripAnimatedTdb4Stamps:
    """Animating a property must stamp the comp-derived tdb4 fields.

    AE writes `cdta.internal_timebase` into every property tdb4 and the comp
    pixel aspect into spatial ones. The animated-tdb4 template used to
    hard-code 24576, so animating anything in a non-24 fps comp wrote a 24 fps
    timebase - the field AE rejects a file over ("zero denominator converting
    ratio denominators"). Measured on AE 2026.
    """

    SAMPLE = (
        Path(__file__).parent.parent.parent
        / "samples"
        / "models"
        / "property"
        / "effect_point_speed.aep"
    )

    def test_animate_stamps_comp_timebase(self, tmp_path: Path) -> None:
        project = parse_project_fresh(self.SAMPLE)
        comp = project.compositions[0]
        assert comp.frame_rate == 25.0
        assert comp._cdta.internal_timebase == 25600

        prop = comp.layers[0].transform["ADBE Scale"]
        prop.add_key(1.0)
        out = tmp_path / "modified.aep"
        project.save(out)

        comp2 = parse_aep(out).project.compositions[0]
        prop2 = comp2.layers[0].transform["ADBE Scale"]
        assert prop2.keyframes
        assert prop2._tdb4._time_base == 25600

    def test_set_value_at_time_stamps_comp_timebase(self, tmp_path: Path) -> None:
        project = parse_project_fresh(self.SAMPLE)
        comp = project.compositions[0]
        prop = comp.layers[0].transform["ADBE Rotate Z"]
        prop.set_value_at_time(1.0, 45.0)
        out = tmp_path / "modified.aep"
        project.save(out)

        comp2 = parse_aep(out).project.compositions[0]
        prop2 = comp2.layers[0].transform["ADBE Rotate Z"]
        assert prop2._tdb4._time_base == 25600

    def test_animate_stamps_pixel_aspect_on_spatial(self, tmp_path: Path) -> None:
        """AE writes the comp pixel aspect into a spatial property tdb4, but
        the layer display aspect into a footage layer's Anchor Point, which
        it stores normalized (AE 2026 keying both on this 400x300 layer in a
        1.5 comp: 1.5 / 1e-4 and 4/3 / 6.25e-12)."""
        project = parse_project_fresh(self.SAMPLE)
        comp = project.compositions[0]
        comp.pixel_aspect = 1.5

        comp.layers[0].transform["ADBE Anchor Point"].add_key(1.0)
        comp.layers[0].transform["ADBE Position"].add_key(1.0)
        out = tmp_path / "modified.aep"
        project.save(out)

        comp2 = parse_aep(out).project.compositions[0]
        anchor = comp2.layers[0].transform["ADBE Anchor Point"]
        assert anchor.is_spatial
        assert anchor._tdb4.pixel_aspect == pytest.approx(400 / 300)
        assert anchor._tdb4._arc_accuracy == NORMALIZED_ARC_ACCURACY
        assert anchor._tdb4._time_base == 25600
        position = comp2.layers[0].transform["ADBE Position"]
        assert position._tdb4.pixel_aspect == pytest.approx(1.5)
        assert position._tdb4._arc_accuracy == pytest.approx(1e-4)

    def test_animate_leaves_pixel_aspect_alone_on_scalar(self, tmp_path: Path) -> None:
        """Non-spatial properties keep 1.0 even in a non-square-pixel comp -
        the predicate is narrower than `is_spatial`, so a scalar must not
        pick the comp aspect up."""
        project = parse_project_fresh(self.SAMPLE)
        comp = project.compositions[0]
        comp.pixel_aspect = 1.5

        comp.layers[0].transform["ADBE Opacity"].add_key(1.0)
        out = tmp_path / "modified.aep"
        project.save(out)

        comp2 = parse_aep(out).project.compositions[0]
        opacity = comp2.layers[0].transform["ADBE Opacity"]
        assert not opacity.is_spatial
        assert opacity._tdb4.pixel_aspect == pytest.approx(1.0)


class TestDeanimateMatchesAe:
    """Removing the last keyframe reproduces AE 2026's static stream.

    AE only sets the static bit, clears the animated flag and stores the
    removed keyframe's record (in/out interpolation, spatial flags); every
    other `tdb4` byte keeps its animated value, and the `cdat` holds 3
    doubles per dimension for a colour or spatial stream, 5 otherwise. The
    expected bytes are AE 2026's output for `removeKey(1)` until no key is
    left, on the same sample. Restoring a never-animated stream's bytes
    instead made AE ignore the static value: Position read back at its
    default, a shape Fill Color failed to evaluate.
    """

    _AE_STATIC = {
        ("ADBE Transform Group", "ADBE Position"): (
            (
                "db990003000f0003ffffffff000060003f1a36e2eb1c432d3ff0000000000000"
                "3ff00000000000003ff00000000000003ff00000000000000000000809000000"
                "0000000000000000000000000101000100000001000000000000000000000000"
                "00000000000000000000000000000000000000000000000000000000"
            ),
            (
                "407f4000000000004072c0000000000040490000000000000000000000000000"
                "0000000000000000000000000000000000000000000000000000000000000000"
                "0000000000000000"
            ),
        ),
        ("ADBE Transform Group", "ADBE Scale"): (
            (
                "db990003000100000001ffff000060003f1a36e2eb1c432d3ff0000000000000"
                "3ff00000000000003ff00000000000003ff00000000000000000000809000000"
                "0000000000000000000000000101000000000000000000000000000000000000"
                "00000000000000000000000000000000000000000000000000000000"
            ),
            (
                "3ff80000000000003ff80000000000003ff00000000000000000000000000000"
                "0000000000000000000000000000000000000000000000000000000000000000"
                "0000000000000000000000000000000000000000000000000000000000000000"
                "000000000000000000000000000000000000000000000000"
            ),
        ),
        ("ADBE Transform Group", "ADBE Opacity"): (
            (
                "db990001000100000001ffff000060003f1a36e2eb1c432d3ff0000000000000"
                "3ff00000000000003ff00000000000003ff00000000000000000000809000000"
                "0000000000000000000000000101000000000000000000000000000000000000"
                "00000000000000000000000000000000000000000000000000000000"
            ),
            (
                "3fe999999999999a000000000000000000000000000000000000000000000000"
                "0000000000000000"
            ),
        ),
        ("ADBE Effect Parade", "ADBE Fill", "ADBE Fill-0002"): (
            (
                "db990004000700010002ffff000060003f1a36e2eb1c432d3ff0000000000000"
                "3ff00000000000003ff00000000000003ff00000000000000000000101000000"
                "0000000000000000000000000101000100000000000000000000000000000000"
                "00000000000000000000000000000000000000000000000000000000"
            ),
            (
                "406fe0000000000000000000000000000000000000000000406fe00000000000"
                "0000000000000000000000000000000000000000000000000000000000000000"
                "0000000000000000000000000000000000000000000000000000000000000000"
            ),
        ),
    }

    def _prop(self, project: Project, path: tuple[str, ...]) -> Property:
        layer = next(
            lyr for lyr in get_comp(project, "type_camera").layers if lyr.name == "XF"
        )
        prop = layer
        for match_name in path:
            prop = prop[match_name]
        assert isinstance(prop, Property)
        return prop

    @pytest.mark.parametrize("path", list(_AE_STATIC))
    def test_remove_keys_bytes(self, path: tuple[str, ...], tmp_path: Path) -> None:
        project = parse_project_fresh(SAMPLES_DIR / "all_animated.aep")
        prop = self._prop(project, path)
        _deanimate(prop)
        out = tmp_path / "deanimated.aep"
        project.save(out)
        prop2 = self._prop(parse_aep(out).project, path)
        tdb4_hex, cdat_hex = self._AE_STATIC[path]
        assert prop2._tdb4.tobytes().hex() == tdb4_hex
        assert prop2._cdat is not None
        assert prop2._cdat.tobytes().hex() == cdat_hex

    def test_shape_props_keep_animated_flags(self, tmp_path: Path) -> None:
        """A shape group's Position and Fill Color animated by py and
        de-animated again keep the value-bearing flags AE writes (static
        bit, value-hint/cvot bytes and category of the animated state)."""
        project = parse_project_fresh(LAYER_SAMPLES_DIR / "shape_source_rect.aep")
        layer = next(
            lyr
            for lyr in get_comp(project, "SHAPE_RECTS").layers
            if lyr.name == "animated_rect"
        )
        group = layer["ADBE Root Vectors Group"]["ADBE Vector Group"]
        pos = group["ADBE Vector Transform Group"]["ADBE Vector Position"]
        fill = group["ADBE Vectors Group"]["ADBE Vector Graphic - Fill"][
            "ADBE Vector Fill Color"
        ]
        for prop, first, last in (
            (pos, [10.0, 20.0], [30.0, 40.0]),
            (fill, [0.0, 1.0, 0.0, 1.0], [0.0, 0.0, 1.0, 1.0]),
        ):
            prop.set_value_at_time(0.0, first)
            prop.set_value_at_time(1.0, last)
            _deanimate(prop)
        out = tmp_path / "shape_deanimated.aep"
        project.save(out)
        layer2 = next(
            lyr
            for lyr in get_comp(parse_aep(out).project, "SHAPE_RECTS").layers
            if lyr.name == "animated_rect"
        )
        group2 = layer2["ADBE Root Vectors Group"]["ADBE Vector Group"]
        pos2 = group2["ADBE Vector Transform Group"]["ADBE Vector Position"]
        fill2 = group2["ADBE Vectors Group"]["ADBE Vector Graphic - Fill"][
            "ADBE Vector Fill Color"
        ]
        # AE 2026 de-animating the same streams: 0x05-0x0B, the category
        # and the record's interpolation bytes.
        assert pos2._tdb4.tobytes()[0x04:0x0C].hex() == "000f0003ffffffff"
        assert pos2._tdb4.tobytes()[0x3C] == 0x09
        assert pos2._tdb4.tobytes()[0x4C:0x50].hex() == "01010001"
        assert fill2._tdb4.tobytes()[0x04:0x06].hex() == "0007"
        assert fill2._tdb4.tobytes()[0x08:0x0C].hex() == "0002ffff"
        assert fill2._tdb4.tobytes()[0x3C] == 0x01
        assert fill2._tdb4.tobytes()[0x4C:0x50].hex() == "01010001"
        assert pos2._cdat is not None and fill2._cdat is not None
        assert pos2._cdat.values == [30.0, 40.0, 0.0, 0.0, 0.0, 0.0]
        assert len(fill2._cdat.values) == 12
        assert pos2.value == [30.0, 40.0]
        assert fill2.value == [0.0, 0.0, 1.0, 1.0]

    def test_shape_color_stored_as_float32(self, tmp_path: Path) -> None:
        """A shape Fill Color component is stored as its float32 value
        times 255, as After Effects stores every non-whole colour
        component, alpha first."""
        project = parse_project_fresh(LAYER_SAMPLES_DIR / "shape_source_rect.aep")
        layer = get_comp(project, "SHAPE_RECTS").layer("animated_rect")
        group = layer["ADBE Root Vectors Group"]["ADBE Vector Group"]
        fill = group["ADBE Vectors Group"]["ADBE Vector Graphic - Fill"][
            "ADBE Vector Fill Color"
        ]
        fill.value = [0.1, 0.2, 0.3, 1.0]
        out = tmp_path / "out.aep"
        project.save(out)

        layer2 = get_comp(parse_aep(out).project, "SHAPE_RECTS").layer("animated_rect")
        group2 = layer2["ADBE Root Vectors Group"]["ADBE Vector Group"]
        fill = group2["ADBE Vectors Group"]["ADBE Vector Graphic - Fill"][
            "ADBE Vector Fill Color"
        ]
        assert fill._read_cdat_raw()[:4] == [
            to_f4(c) * 255.0 for c in (1.0, 0.1, 0.2, 0.3)
        ]


class TestEffectParamDefaults:
    """`is_modified` of an effect parameter stored in the instance compares
    against its pard default: popup s2 at 0x3E, point percent at 0x44/0x48
    (or the 3D point doubles), scaled to the layer.

    `effect_param_defaults.aep` is AE 2026 output (2_gaussian.aep plus two
    Gradient Ramps): `blur_changed` stores Blur Dimensions = 3 and
    `ramp_changed` Start of Ramp = [100, 200]. ExtendScript reports a
    parameter holding its default (Blur Dimensions 1, Start of Ramp
    [960, 0] on the 1920 x 1080 layer) as unmodified.
    """

    SAMPLE = SAMPLES_DIR / "effect_param_defaults.aep"

    def _effect(self, project: Project, name: str) -> PropertyGroup:
        layer = get_first_layer(project)
        assert layer.effects is not None
        effect = next(e for e in layer.effects if e.name == name)
        assert isinstance(effect, PropertyGroup)
        return effect

    def test_stored_popup_back_to_default(self) -> None:
        project = parse_project_fresh(self.SAMPLE)
        dims = self._effect(project, "blur_changed")["ADBE Gaussian Blur 2-0002"]
        assert dims.value == 3
        assert dims.default_value == 1
        assert dims.is_modified is True
        dims.value = 1
        assert dims.is_modified is False

    def test_stored_point_back_to_default(self) -> None:
        project = parse_project_fresh(self.SAMPLE)
        start = self._effect(project, "ramp_changed")["ADBE Ramp-0001"]
        assert start.value == [100.0, 200.0]
        assert start.default_value == [960.0, 0.0]
        assert start.is_modified is True
        start.value = [960.0, 0.0]
        assert start.is_modified is False


class TestExpressionEnabledGuard:
    """`expression_enabled = True` needs an expression to enable.

    AE silently no-ops this. py-aep raises instead: mirroring the no-op
    would clear the tdb4 disabled bit for an expression that does not
    exist - a byte AE never writes, and one the getter then masks behind
    `bool(self.expression)`, so nothing would surface the mistake.
    """

    SAMPLE = (
        Path(__file__).parent.parent.parent
        / "samples"
        / "models"
        / "property"
        / "keyframe_1D.aep"
    )

    def test_enabling_without_an_expression_raises(self) -> None:
        project = parse_project_fresh(self.SAMPLE)
        prop = project.compositions[0].layers[0].transform["ADBE Opacity"]
        assert prop.expression == ""

        with pytest.raises(ValueError, match="no expression to enable"):
            prop.expression_enabled = True

    def test_the_rejected_write_leaves_the_byte_alone(self) -> None:
        project = parse_project_fresh(self.SAMPLE)
        prop = project.compositions[0].layers[0].transform["ADBE Opacity"]
        before = prop._tdb4.expression_disabled

        with pytest.raises(ValueError):
            prop.expression_enabled = True

        assert prop._tdb4.expression_disabled == before

    def test_enabling_with_an_expression_still_works(self, tmp_path: Path) -> None:
        project = parse_project_fresh(self.SAMPLE)
        prop = project.compositions[0].layers[0].transform["ADBE Opacity"]
        prop.expression = "value * 2"
        prop.expression_enabled = False
        prop.expression_enabled = True

        out = tmp_path / "modified.aep"
        project.save(out)
        prop2 = (
            parse_aep(out).project.compositions[0].layers[0].transform["ADBE Opacity"]
        )
        assert prop2.expression == "value * 2"
        assert prop2.expression_enabled is True

    def test_disabling_without_an_expression_is_allowed(self) -> None:
        """Only enabling is guarded; clearing the flag stays a no-op write."""
        project = parse_project_fresh(self.SAMPLE)
        prop = project.compositions[0].layers[0].transform["ADBE Opacity"]
        prop.expression_enabled = False
        assert prop.expression_enabled is False


class TestCanSetExpressionAfterLayerEdits:
    """What the Timeline hides follows a py-side edit, and still does once
    saved: AE recomputes the stored `tdsb` hidden flags when it opens the
    file, so they are not read for a layer property."""

    def test_three_d_switch(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "property_2D_position.aep").project
        layer = project.compositions[0].layers[0]
        orientation = layer.transform.property("ADBE Orientation")
        assert orientation.can_set_expression is False
        layer.three_d_layer = True
        assert orientation.can_set_expression is True
        out = tmp_path / "three_d.aep"
        project.save(out)
        reloaded = parse_aep(out).project.compositions[0].layers[0]
        orientation = reloaded.transform.property("ADBE Orientation")
        assert orientation.can_set_expression is True

    def test_renderer_switch(self, tmp_path: Path) -> None:
        project = parse_aep(SAMPLES_DIR / "property_2D_position.aep").project
        comp = project.compositions[0]
        comp.layers[0].three_d_layer = True
        comp.renderer = "ADBE Ernst"
        out = tmp_path / "cinema_4d.aep"
        project.save(out)
        reloaded = parse_aep(out).project.compositions[0].layers[0]
        materials = reloaded.property("ADBE Material Options Group")
        reflection = materials.property("ADBE Reflection Coefficient")
        assert reflection.can_set_expression is True
        transmission = materials.property("ADBE Light Transmission")
        assert transmission.can_set_expression is False


class TestLockedRatio:
    """`locked_ratio` reads the X/Y link AE saves with a Scale or Mask Feather
    (clear on a new layer, set once its dimensions are unlinked)."""

    def test_new_layer_is_linked(self) -> None:
        project = parse_aep(SAMPLES_DIR / "property_2D_position.aep").project
        scale = project.compositions[0].layers[0].transform.property("ADBE Scale")
        assert scale.locked_ratio is True

    def test_unlinked_in_after_effects(self) -> None:
        # Scale's proportions unlinked in the AE 2026 UI, then saved.
        project = parse_aep(SAMPLES_DIR / "scale_unlinked.aep").project
        scale = project.compositions[0].layers[0].transform.property("ADBE Scale")
        assert scale._tdsb.ratio_unlinked is True
        assert scale.locked_ratio is False


class TestKeyPathlessMask:
    """A mask with no stored path keys the default full-frame rectangle,
    as After Effects does (`maskShape.addKey()` on the same mask, AE 2026)."""

    AEP = (
        Path(__file__).parent.parent.parent
        / "samples"
        / "models"
        / "essential_graphics"
        / "indexed_group_controllers.aep"
    )

    @staticmethod
    def _mask_path(project):  # type: ignore[no-untyped-def]
        comp = get_comp(project, "Comp 1")
        layer = next(layer for layer in comp.layers if layer.name == "Gray Solid 1")
        return layer.masks.properties[0].property("ADBE Mask Shape")

    def test_add_key_stores_the_default_rectangle(self, tmp_path: Path) -> None:
        project = parse_aep(self.AEP).project
        mask_path = self._mask_path(project)
        assert not mask_path.keyframes
        assert mask_path.add_key(0.0) == 0
        mask_path.add_key(1.0)
        out = tmp_path / "keyed_mask.aep"
        project.save(out)
        reparsed = self._mask_path(parse_project_fresh(out))
        assert len(reparsed.keyframes) == 2
        for keyframe in reparsed.keyframes:
            assert keyframe.value.vertices == [
                [0.0, 0.0],
                [0.0, 1080.0],
                [1920.0, 1080.0],
                [1920.0, 0.0],
            ]
            assert keyframe.value.closed is True


def _mask_shape_bytes(mask: MaskPropertyGroup) -> bytes:
    """The serialized `LIST:om-s` of a mask's stored Mask Shape."""
    assert mask._tdgp is not None
    chunks = mask._tdgp.chunks
    index = next(
        i
        for i, c in enumerate(chunks)
        if c.chunk_type == "tdmn" and getattr(c, "value", None) == "ADBE Mask Shape"
    )
    return chunks[index + 1].tobytes()


class TestMaskLayerSpaceWrites:
    """Mask Path writes in each layer's mask space, against the paths AE 2026
    stored for the same input (`mask_layer_space.aep`)."""

    AEP = SAMPLES_DIR / "mask_layer_space.aep"
    _PATH = [[10.0, 20.0], [300.0, 20.0], [300.0, 200.0], [10.0, 200.0]]

    @staticmethod
    def _masks(project, layer_name: str) -> dict[str, MaskPropertyGroup]:  # type: ignore[no-untyped-def]
        comp = get_comp(project, "MASK_LAYER_SPACE")
        layer = next(lay for lay in comp.layers if lay.name == layer_name)
        return {m.name: m for m in layer.masks.properties}

    def test_reading_unstored_paths_writes_nothing(self, tmp_path: Path) -> None:
        project = parse_aep(self.AEP).project
        for name in ("solid_640x360", "text", "footage"):
            mask_path = self._masks(project, name)["Mask 1"].property("ADBE Mask Shape")
            assert mask_path.value.vertices
            assert mask_path.value_at_time(1.0).vertices
        out = tmp_path / "read.aep"
        project.save(out)
        assert out.read_bytes() == self.AEP.read_bytes()

    def test_edited_unstored_path_is_written(self, tmp_path: Path) -> None:
        """The value of a path-less mask is built per read: editing it and
        assigning it back stores the edit."""
        project = parse_aep(self.AEP).project
        mask_path = self._masks(project, "solid_640x360")["Mask 1"].property(
            "ADBE Mask Shape"
        )
        shape = mask_path.value
        assert mask_path.value is not shape
        shape.vertices = [[10.0, 20.0], [0.0, 360.0], [640.0, 360.0], [640.0, 0.0]]
        mask_path.value = shape
        out = tmp_path / "edited.aep"
        project.save(out)
        reparsed = self._masks(parse_project_fresh(out), "solid_640x360")["Mask 1"]
        vertices = reparsed.property("ADBE Mask Shape").value.vertices
        assert [c for point in vertices for c in point] == pytest.approx(
            [10.0, 20.0, 0.0, 360.0, 640.0, 360.0, 640.0, 0.0], abs=1e-4
        )

    @pytest.mark.parametrize("layer_name", ["solid_640x360", "text", "shape"])
    def test_set_path_is_stored_as_ae_stores_it(
        self, tmp_path: Path, layer_name: str
    ) -> None:
        """Setting a path on a path-less mask writes the Mask Shape AE wrote
        for the same path: normalized to the source on a solid, in layer
        pixels on a text or shape layer."""
        project = parse_aep(self.AEP).project
        mask_path = self._masks(project, layer_name)["Mask 1"].property(
            "ADBE Mask Shape"
        )
        mask_path.value = Shape(self._PATH)
        out = tmp_path / "set.aep"
        project.save(out)
        masks = self._masks(parse_project_fresh(out), layer_name)
        assert _mask_shape_bytes(masks["Mask 1"]) == _mask_shape_bytes(masks["stored"])


class TestRotoBezierWrites:
    """Reporting a RotoBezier mask's derived tangents changes nothing that is
    written (`mask_rotobezier_tensions.aep`)."""

    AEP = SAMPLES_DIR / "mask_rotobezier_tensions.aep"

    @staticmethod
    def _keyed(project) -> Property:  # type: ignore[no-untyped-def]
        comp = get_comp(project, "ROTO")
        return next(
            m.property("ADBE Mask Shape")
            for layer in comp.layers
            for m in layer.masks.properties
            if m.name == "keyed"
        )

    def test_reading_derived_tangents_writes_nothing(self, tmp_path: Path) -> None:
        project = parse_aep(self.AEP).project
        comp = get_comp(project, "ROTO")
        for layer in comp.layers:
            for mask in layer.masks.properties:
                mask_path = mask.property("ADBE Mask Shape")
                for time in (0.0, 0.5, 1.0):
                    shape = mask_path.value_at_time(time)
                    assert len(shape.in_tangents) == len(shape.vertices)
        out = tmp_path / "read.aep"
        project.save(out)
        assert out.read_bytes() == self.AEP.read_bytes()

    def test_interpolated_value_stores_the_blended_stored_handles(
        self, tmp_path: Path
    ) -> None:
        # The first key stores handles on vertex 0 only, the second none.
        # Halfway, the value reports the derived RotoBezier tangents, but
        # writing it back stores half of the stored handles, as before.
        project = parse_aep(self.AEP).project
        mask_path = self._keyed(project)
        halfway = mask_path.value_at_time(0.5)
        assert halfway.in_tangents[0] != pytest.approx([-15.0, 5.0], abs=1e-3)
        mask_path.set_value_at_time(0.5, halfway)
        out = tmp_path / "keyed.aep"
        project.save(out)
        reparsed = self._keyed(parse_project_fresh(out))
        value = next(kf.value for kf in reparsed.keyframes if kf.time == 0.5)
        assert value.vertices[0] == pytest.approx([200.0, 150.0], abs=1e-3)
        assert value._stored_tangents(-1)[0] == pytest.approx([-15.0, 5.0], abs=1e-3)
        assert value._stored_tangents(1)[0] == pytest.approx([20.0, -10.0], abs=1e-3)


class TestSyntheticValuesAreOwned:
    """Default properties a file leaves out are built from shared spec values;
    each must own its value, as AE hands out a fresh array on every read."""

    AEP = VERSIONS_DIR / "ae2025" / "complete.aep"

    @staticmethod
    def _audio_levels(project: Project, comp_name: str) -> Property:
        layer = get_layer(project, comp_name)
        prop = layer.property("ADBE Audio Group").property("ADBE Audio Levels")
        assert isinstance(prop, Property)
        return prop

    def test_read_modify_write_touches_one_property(self) -> None:
        project = parse_project_fresh(self.AEP)
        levels = self._audio_levels(project, "DropFrame_Comp")
        other = self._audio_levels(project, "HighFPS_Comp")
        assert levels._tdsb.synthetic and other._tdsb.synthetic
        value = levels.value
        value[0] = 3.0
        levels.value = value
        assert levels.value == [3.0, 0.0]
        assert other.value == [0.0, 0.0]
        assert other.default_value == [0.0, 0.0]
        # Nor does it reach a later parse in the same process.
        fresh = self._audio_levels(parse_project_fresh(self.AEP), "HighFPS_Comp")
        assert fresh.value == [0.0, 0.0]

    def test_item_assignment_writes_the_property(self, tmp_path: Path) -> None:
        project = parse_project_fresh(self.AEP)
        levels = self._audio_levels(project, "DropFrame_Comp")
        assert levels._tdsb.synthetic
        levels.value[0] = 3.0
        assert levels.value == [3.0, 0.0]
        assert not levels._tdsb.synthetic
        value = levels.value
        value[1] += 1.5
        assert value == [3.0, 1.5]
        levels.value[:] = [4.0, 5.0]
        levels.default_value[0] = 3.0
        assert self._audio_levels(project, "HighFPS_Comp").value == [0.0, 0.0]
        assert self._audio_levels(project, "HighFPS_Comp").default_value == [0.0, 0.0]
        out = tmp_path / "levels.aep"
        project.save(out)
        saved = self._audio_levels(parse_project_fresh(out), "DropFrame_Comp")
        assert saved.value == [4.0, 5.0]

    def test_item_assignment_starts_from_the_current_value(self) -> None:
        """A list read earlier only sets the item it is given."""
        project = parse_project_fresh(self.AEP)
        levels = self._audio_levels(project, "DropFrame_Comp")
        stale = levels.value
        levels.value = [1.0, 2.0]
        stale[0] = 3.0
        assert levels.value == [3.0, 2.0]
        assert stale == [3.0, 2.0]

    def test_item_assignment_keeps_a_2d_layers_stored_z(self) -> None:
        """A 2-D layer reads Position Z as 0 but keeps the stored one."""
        project = parse_project_fresh(self.AEP)
        layer = get_layer(project, "DropFrame_Comp")
        assert layer.three_d_layer is False
        position = layer.property("ADBE Transform Group").property("ADBE Position")
        position.value = [10.0, 20.0, 40.0]
        position.value[0] = 5.0
        assert position.value == [5.0, 20.0, 0.0]
        assert position._stored_static_value()[2] == 40.0

    def test_item_assignment_follows_the_setter_rules(self) -> None:
        project = parse_project_fresh(self.AEP)
        levels = self._audio_levels(project, "DropFrame_Comp")
        levels.add_key(0.0)
        with pytest.raises(ValueError, match="keyframes"):
            levels.value[0] = 3.0

    def test_keyframe_values_are_detached(self) -> None:
        """A keyframe keeps a copy of the list it is given and hands out a
        copy: editing either never reaches another property."""
        project = parse_project_fresh(self.AEP)
        levels = self._audio_levels(project, "DropFrame_Comp")
        other = self._audio_levels(project, "HighFPS_Comp")
        levels.set_value_at_time(0.0, other.value)
        levels.keyframes[0].value[0] = 9.0
        assert levels.keyframes[0].value == [0.0, 0.0]
        assert other.value == [0.0, 0.0]
        assert other._tdsb.synthetic

    def test_a_kept_value_does_not_keep_its_project(self) -> None:
        project = parse_project_fresh(self.AEP)
        value = self._audio_levels(project, "DropFrame_Comp").value
        ref = weakref.ref(project)
        del project
        gc.collect()
        assert ref() is None
        value[0] = 3.0  # the property is gone: a plain list
        assert value == [3.0, 0.0]

    def test_copies_are_plain_lists(self) -> None:
        project = parse_project_fresh(self.AEP)
        levels = self._audio_levels(project, "DropFrame_Comp")
        for duplicate in (copy.copy(levels.value), copy.deepcopy(levels.value)):
            assert type(duplicate) is list
            duplicate[0] = 3.0
        assert levels.value == [0.0, 0.0]
        assert levels._tdsb.synthetic


class TestTextPathWrite:
    @staticmethod
    def _text_layer(project: Project) -> TextLayer:
        comp = get_comp(project, "type_text")
        layer = next(ly for ly in comp.layers if ly.name == "TextLayer")
        assert isinstance(layer, TextLayer)
        return layer

    def test_path_set_to_a_mask(self, tmp_path: Path) -> None:
        """A text layer's Path set to a mask is written as AE 2026 writes it
        (and reads back py_aep's file): a mask index in a `tdli`."""
        project = parse_project_fresh(SAMPLES_DIR / "all_animated.aep")
        layer = self._text_layer(project)
        assert layer.masks is not None
        layer.masks.add_property("ADBE Mask Atom")
        path = layer.text.property("ADBE Text Path Options").property("ADBE Text Path")
        path.value = 1
        out = tmp_path / "text_path.aep"
        project.save(out)

        path = (
            self._text_layer(parse_project_fresh(out))
            .text.property("ADBE Text Path Options")
            .property("ADBE Text Path")
        )
        assert path._tdsb.synthetic is False
        assert path.property_value_type == PropertyValueType.MASK_INDEX
        assert path.value == 1
        tdb4 = path._tdb4
        assert (
            tdb4._spatial_static_flags,
            tdb4._value_hint_type,
            tdb4._cvot_flags,
            tdb4._type_flags,
            tdb4._property_category,
        ) == (0x01, 1, 0x00, 0x04, 0x04)

    def test_path_value_is_validated(self) -> None:
        """AE 2026 refuses a mask the layer lacks ("Value 2 out of range 0
        to 1") and -1 / 1.6 / true ("is not an unsigned integer")."""
        project = parse_project_fresh(SAMPLES_DIR / "all_animated.aep")
        layer = self._text_layer(project)
        assert layer.masks is not None
        layer.masks.add_property("ADBE Mask Atom")
        path = layer.text.property("ADBE Text Path Options").property("ADBE Text Path")
        for bad in (2, -1, 1.6, True, "1"):
            with pytest.raises((TypeError, ValueError)):
                path.value = bad
        path.value = 0
        assert path.value == 0


class TestMaskReferences:
    """A text Path or an effect's mask parameter stores the id (`mkif`) of
    the mask it names in a `tdli`, so it follows the mask (AE 2026)."""

    @staticmethod
    def _text_path(project: Project) -> tuple[TextLayer, Property]:
        layer = TestTextPathWrite._text_layer(project)
        path = layer.text.property("ADBE Text Path Options").property("ADBE Text Path")
        return layer, path

    @staticmethod
    def _fill_mask(project: Project) -> tuple[AVLayer, Property]:
        layer = next(
            ly for ly in get_comp(project, "coverage").layers if ly.name == "normal"
        )
        assert isinstance(layer, AVLayer) and layer.effects is not None
        fill = layer.effects["ADBE Fill"]
        return layer, fill.property("ADBE Fill-0001")

    def test_reads_the_moved_mask_position(self) -> None:
        """AE moved the Fill Mask's mask (id 2) first and kept the id."""
        layer, fill_mask = self._fill_mask(
            parse_project_fresh(SAMPLES_DIR / "mask_reference_moved.aep")
        )
        masks = cast("PropertyGroup", layer.masks).properties
        assert [cast("MaskPropertyGroup", m)._mkif.mask_id for m in masks] == [2, 1]
        assert fill_mask._tdli_chunk().value == 2
        assert fill_mask.value == 1

    def test_follows_a_moved_mask(self, tmp_path: Path) -> None:
        project = parse_project_fresh(SAMPLES_DIR / "mask_reference_moved.aep")
        layer, fill_mask = self._fill_mask(project)
        masks = cast("PropertyGroup", layer.masks)
        masks.properties[0].move_to(1)
        assert fill_mask.value == 2
        out = tmp_path / "moved.aep"
        project.save(out)
        assert self._fill_mask(parse_project_fresh(out))[1].value == 2

    def test_follows_masks_removed_or_duplicated_around_it(self) -> None:
        project = parse_project_fresh(SAMPLES_DIR / "all_animated.aep")
        layer, path = self._text_path(project)
        masks = cast("PropertyGroup", layer.masks)
        for _ in range(3):
            masks.add_property("ADBE Mask Atom")
        path.value = 2
        masks.properties[0].duplicate()  # the copy goes before the path's
        assert path.value == 3
        masks.properties[2].duplicate()  # a copy of the path's mask, after it
        assert path.value == 3
        masks.properties[0].remove()
        assert path.value == 2
        masks.properties[3].remove()
        assert path.value == 2

    def test_removing_the_named_mask_resets_it(self, tmp_path: Path) -> None:
        """AE 2026 leaves the reset reference out of the file, and a mask
        that later takes the removed mask's id is not picked up."""
        project = parse_project_fresh(SAMPLES_DIR / "all_animated.aep")
        layer, path = self._text_path(project)
        masks = cast("PropertyGroup", layer.masks)
        masks.add_property("ADBE Mask Atom")
        masks.add_property("ADBE Mask Atom")
        path.value = 2
        masks.properties[1].remove()
        assert path.value == 0
        assert path._tdsb.synthetic is True
        masks.add_property("ADBE Mask Atom")  # takes id 2 again
        assert path.value == 0
        out = tmp_path / "reset.aep"
        project.save(out)
        assert self._text_path(parse_project_fresh(out))[1].value == 0


class TestRoundedControls:
    """AE 2026 stores a checkbox or popup value as given and reports it
    rounded half up, statically and on keys."""

    def test_popup_value_reported_rounded(self, tmp_path: Path) -> None:
        project = parse_project_fresh(SAMPLES_DIR / "2_gaussian.aep")
        effects = get_first_layer(project).effects
        assert effects is not None
        dims = effects.properties[0].property("ADBE Gaussian Blur 2-0002")
        for written, reported in ((1.4, 1), (1.5, 2), (2.5, 3)):
            dims.value = written
            assert dims.value == reported
        out = tmp_path / "rounded.aep"
        project.save(out)
        effects = get_first_layer(parse_project_fresh(out)).effects
        assert effects is not None
        dims = effects.properties[0].property("ADBE Gaussian Blur 2-0002")
        assert dims._read_cdat_raw() == 2.5
        assert dims.value == 3

    def test_non_effect_scalar_not_rounded(self) -> None:
        """A shape's Star Points infers a BOOLEAN control type, yet 5.5
        reports 5.5."""
        project = parse_project_fresh(LAYER_SAMPLES_DIR / "shape_source_rect.aep")
        layer = next(
            ly
            for ly in get_comp(project, "SHAPE_RECTS").layers
            if ly.name == "ps_k2_p5.5_r50"
        )
        points = next(
            p
            for p in cast("PropertyGroup", layer)._leaf_properties()
            if p.match_name == "ADBE Vector Star Points"
        )
        assert points.value == 5.5


class TestEffectPointBasis:
    """Effect points are stored normalized to the layer (the comp for an
    adjustment layer), and AE 2026 re-reads values and pard defaults
    against the current basis."""

    @staticmethod
    def _layer(project: Project) -> AVLayer:
        layer = next(
            ly for ly in get_comp(project, "coverage").layers if ly.name == "normal"
        )
        assert isinstance(layer, AVLayer)
        return layer

    @staticmethod
    def _point(layer: AVLayer) -> Property:
        assert layer.effects is not None
        effect = layer.effects["ADBE Point Control"]
        return effect.property("ADBE Point Control-0001")

    def test_untouched_point_follows_an_adjustment_toggle(self, tmp_path: Path) -> None:
        project = parse_project_fresh(SAMPLES_DIR / "effect_point_adjustment.aep")
        layer = self._layer(project)
        assert layer.effects is not None
        layer.effects.add_property("ADBE Point Control")
        point = self._point(layer)
        # A 200 x 100 solid in a 1920 x 1080 comp.
        assert point.value == point.default_value == [100.0, 50.0]
        layer.adjustment_layer = True
        assert point.value == point.default_value == [960.0, 540.0]
        assert point.is_modified is False
        out = tmp_path / "toggled.aep"
        project.save(out)
        assert self._point(self._layer(parse_project_fresh(out))).value == [
            960.0,
            540.0,
        ]

    def test_written_point_follows_a_resize(self) -> None:
        project = parse_project_fresh(SAMPLES_DIR / "effect_point_adjustment.aep")
        layer = self._layer(project)
        assert layer.effects is not None
        layer.effects.add_property("ADBE Point Control")
        point = self._point(layer)
        point.value = [30.0, 40.0]
        source = layer.source
        assert isinstance(source, FootageItem)
        source.replace_with_solid([1.0, 0.0, 0.0], "wide", 400, 100)
        assert point.value == [60.0, 40.0]
        assert point.default_value == [200.0, 50.0]


class TestAudioLayerMasks:
    """An audio-only layer's mask space is 0 x 0: AE 2026 reports its
    default path as four points at the origin and hangs writing one."""

    @staticmethod
    def _mask_path(project: Project) -> Property:
        layer = get_layer(project, "audioEnabled_true")
        assert layer.masks is not None
        mask = layer.masks.add_property("ADBE Mask Atom")
        return cast("Property", mask.property("ADBE Mask Shape"))

    def test_value_write_refused(self) -> None:
        path = self._mask_path(
            parse_project_fresh(LAYER_SAMPLES_DIR / "audioEnabled.aep")
        )
        assert path.value.vertices == [[0.0, 0.0]] * 4
        with pytest.raises(ValueError, match="audio-only"):
            path.value = Shape([[0, 0], [0, 10], [10, 10], [10, 0]])

    def test_expression_write_saves(self, tmp_path: Path) -> None:
        """AE 2026 opens py_aep's file and reads the same."""
        project = parse_project_fresh(LAYER_SAMPLES_DIR / "audioEnabled.aep")
        self._mask_path(project).expression = "value"
        out = tmp_path / "audio_mask.aep"
        project.save(out)
        layer = get_layer(parse_project_fresh(out), "audioEnabled_true")
        assert layer.masks is not None
        path = layer.masks.properties[0].property("ADBE Mask Shape")
        assert path.expression == "value"
        assert path.value.vertices == [[0.0, 0.0]] * 4
        assert path.value.closed is True
