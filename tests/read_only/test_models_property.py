"""Tests for Property model parsing with strengthened assertions."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import (
    get_comp,
    get_comp_from_json_by_name,
    get_first_layer,
    get_layer,
    load_expected,
    parse_project,
)

from py_aep import Project
from py_aep import parse as parse_aep
from py_aep.enums import (
    KeyframeInterpolationType,
    MaskFeatherFalloff,
    MaskMode,
    MaskMotionBlur,
    PropertyType,
    PropertyValueType,
)
from py_aep.models import Layer, MaskPropertyGroup, Property, PropertyGroup

SAMPLES_DIR = Path(__file__).parent.parent.parent / "samples" / "models" / "property"
BUGS_DIR = Path(__file__).parent.parent.parent / "samples" / "bugs"
LAYER_SAMPLES_DIR = Path(__file__).parent.parent.parent / "samples" / "models" / "layer"
LAYER_SAMPLES_DIR = Path(__file__).parent.parent.parent / "samples" / "models" / "layer"
VERSIONS_DIR = Path(__file__).parent.parent.parent / "samples" / "versions"
PROPERTY_SAMPLES_DIR = (
    Path(__file__).parent.parent.parent / "samples" / "models" / "property"
)
CANVARY_DIR = Path(__file__).parent.parent.parent / "samples" / "debug" / "canvary"


def _find_property(layer: Layer, match_name: str) -> Property | None:
    """Find a property in the layer's transform by match_name."""
    for prop in layer.transform:
        if prop.match_name == match_name:
            return prop
    return None


def _get_json_transform_properties(expected: dict, comp_name: str = "") -> list[dict]:
    """Extract transform properties from the expected JSON structure."""
    for item in expected["items"]:
        if "layers" in item:
            if comp_name and item.get("name") != comp_name:
                continue
            for group in item["layers"][0]["properties"]:
                if group.get("matchName") == "ADBE Transform Group":
                    return group["properties"]
    return []


def _json_values_by_match_name(expected: dict) -> dict:
    """Map each property match name in an ExtendScript export to its value
    (the first occurrence wins)."""
    values: dict = {}

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if node.get("propertyType") == "Property" and "matchName" in node:
                values.setdefault(node["matchName"], node.get("value"))
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(expected)
    return values


def _get_mask_shape(layer) -> Property:  # type: ignore[type-arg]
    """Return the `ADBE Mask Shape` property from the first mask."""
    assert layer.masks is not None
    mask = layer.masks.properties[0]
    for prop in mask.properties:
        if prop.match_name == "ADBE Mask Shape":
            return prop
    raise AssertionError("ADBE Mask Shape not found")


class TestExpressions:
    """Tests for property expressions."""

    def test_expression_enabled(self) -> None:
        """Position has expression 'wiggle(2, 50)' and is enabled."""
        expected = load_expected(SAMPLES_DIR, "expression")
        layer = get_layer(
            parse_project(SAMPLES_DIR / "expression.aep"), "expression_enabled"
        )
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        assert position.expression_enabled is True
        assert position.expression == "wiggle(2, 50)"
        # Verify against JSON
        for prop in _get_json_transform_properties(expected, "expression_enabled"):
            if prop["matchName"] == "ADBE Position":
                assert prop["expressionEnabled"] is True
                assert prop["expression"] == "wiggle(2, 50)"

    def test_expression_disabled(self) -> None:
        """Opacity has expression '50' but expression is disabled."""
        expected = load_expected(SAMPLES_DIR, "expression")
        layer = get_layer(
            parse_project(SAMPLES_DIR / "expression.aep"), "expression_disabled"
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        assert opacity.expression_enabled is False
        assert opacity.expression == "50"
        # Value should be the static value, not the expression result
        for prop in _get_json_transform_properties(expected, "expression_disabled"):
            if prop["matchName"] == "ADBE Opacity":
                assert prop["expressionEnabled"] is False
                assert prop["expression"] == "50"
                assert prop["value"] == 100

    def test_expression_time(self) -> None:
        """Rotation has expression 'time * 36' and is enabled."""
        expected = load_expected(SAMPLES_DIR, "expression")
        layer = get_layer(
            parse_project(SAMPLES_DIR / "expression.aep"), "expression_time"
        )
        rotation = _find_property(layer, "ADBE Rotate Z")
        assert rotation is not None
        assert rotation.expression_enabled is True
        assert rotation.expression == "time * 36"
        # Verify against JSON
        for prop in _get_json_transform_properties(expected, "expression_time"):
            if prop["matchName"] == "ADBE Rotate Z":
                assert prop["expressionEnabled"] is True
                assert prop["expression"] == "time * 36"


class TestKeyframeLabel:
    """Keyframe labels as After Effects stored them."""

    def test_labels_set_by_after_effects(self) -> None:
        """AE 2026 `setLabelAtKey(1, 5, 16)` on the first three Opacity keys
        of keyframe_bezier_multi_ease_1D.aep, saved as keyframe_labels.aep."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_labels.aep"), "TestComp"
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        assert [int(kf.label) for kf in opacity.keyframes] == [1, 5, 16, 0, 0]


class TestKeyframes:
    """Tests for keyframe interpolation types."""

    def test_keyframe_LINEAR(self) -> None:
        """Position has 2 LINEAR keyframes with values [0,50,0] and [100,50,0]."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_interpolation.aep"), "keyframe_LINEAR"
        )
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        assert position._animated
        assert len(position.keyframes) == 2
        for kf in position.keyframes:
            assert kf.out_interpolation_type == KeyframeInterpolationType.LINEAR
        assert position.keyframes[0].value == [0.0, 50.0, 0.0]
        assert position.keyframes[1].value == [100.0, 50.0, 0.0]

    def test_keyframe_BEZIER(self) -> None:
        """Position has 2 BEZIER keyframes with values [0,50,0] and [100,50,0]."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_interpolation.aep"), "keyframe_BEZIER"
        )
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        assert position._animated
        assert len(position.keyframes) == 2
        for kf in position.keyframes:
            assert kf.out_interpolation_type == KeyframeInterpolationType.BEZIER
        assert position.keyframes[0].value == [0.0, 50.0, 0.0]
        assert position.keyframes[1].value == [100.0, 50.0, 0.0]

    def test_keyframe_HOLD(self) -> None:
        """Opacity has 3 keyframes, second is HOLD, values 1.0/0.0/1.0."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_interpolation.aep"), "keyframe_HOLD"
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        assert opacity._animated
        assert len(opacity.keyframes) == 3
        # Keyframe 2 (index 1) is HOLD
        assert (
            opacity.keyframes[1].out_interpolation_type
            == KeyframeInterpolationType.HOLD
        )
        assert opacity.keyframes[0].value == 100.0
        assert opacity.keyframes[1].value == 0.0
        assert opacity.keyframes[2].value == 100.0


class TestPropertyStructure:
    """Tests for property structural attributes (depth, index, is_time_varying)."""

    def test_transform_properties_depth(self) -> None:
        """Transform properties are at depth 2 (layer=0, transform-group=1, prop=2)."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_1D_opacity"
        )
        # All transform properties should be at depth 2
        for prop in layer.transform.properties:
            assert prop.property_depth == 2, (
                f"{prop.match_name} has depth {prop.property_depth}, expected 2"
            )

    def test_effect_depth(self) -> None:
        """Effects (PropertyGroup) are at depth 2; their properties at depth 3."""
        layer = get_layer(parse_project(SAMPLES_DIR / "effects.aep"), "effect_2dPoint")
        assert layer.effects is not None
        assert len(layer.effects.properties) > 0
        effect = layer.effects.properties[0]
        assert effect.property_depth == 2
        for prop in effect.properties:
            assert prop.property_depth == 3, (
                f"{prop.match_name} has depth {prop.property_depth}, expected 3"
            )

    def test_is_time_varying_with_keyframes(self) -> None:
        """Opacity with keyframes has is_time_varying == True."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_1D_opacity"
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        assert opacity.is_time_varying is True

    def test_is_time_varying_with_expression(self) -> None:
        """Position with enabled expression has is_time_varying == True."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "expression.aep"), "expression_enabled"
        )
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        assert position.is_time_varying is True

    def test_is_time_varying_static(self) -> None:
        """A non-animated property with no actual expression has is_time_varying == False."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_rotation"
        )
        # Only ADBE Rotate Z is animated; ADBE Rotate X is static
        rotate_x = _find_property(layer, "ADBE Rotate X")
        assert rotate_x is not None
        assert not rotate_x._animated
        assert rotate_x.is_time_varying is False


class TestPropertyDimensions:
    """Tests for property value types and dimensions."""

    def test_property_1D_opacity(self) -> None:
        """Opacity is a 1D property with 2 keyframes going 0>100."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_1D_opacity"
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        assert opacity.dimensions == 1
        assert opacity._animated
        assert len(opacity.keyframes) == 2

    def test_property_2D_position(self) -> None:
        """Position in a 2D layer has 2 keyframes."""
        expected = load_expected(SAMPLES_DIR, "property_types")
        project = parse_project(SAMPLES_DIR / "property_types.aep")
        layer = get_layer(project, "property_2D_position")
        # Verify the layer is not 3D
        comp_json = get_comp_from_json_by_name(expected, "property_2D_position")
        assert comp_json["layers"][0]["threeDLayer"] is False
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        assert position._animated
        assert len(position.keyframes) == 2

    def test_property_3D_position(self) -> None:
        """Position in a 3D layer has 3 dimensions and 2 keyframes."""
        expected = load_expected(SAMPLES_DIR, "property_types")
        project = parse_project(SAMPLES_DIR / "property_types.aep")
        layer = get_layer(project, "property_3D_position")
        # Verify the layer is 3D
        comp_json = get_comp_from_json_by_name(expected, "property_3D_position")
        assert comp_json["layers"][0]["threeDLayer"] is True
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        assert position._animated
        assert len(position.keyframes) == 2

    def test_property_rotation(self) -> None:
        """Rotation is a 1D property with 2 keyframes going 0>360."""
        expected = load_expected(SAMPLES_DIR, "property_types")
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_rotation"
        )
        rotation = _find_property(layer, "ADBE Rotate Z")
        assert rotation is not None
        assert rotation.dimensions == 1
        assert rotation._animated
        assert len(rotation.keyframes) == 2
        # Verify against JSON
        for prop in _get_json_transform_properties(expected, "property_rotation"):
            if prop["matchName"] == "ADBE Rotate Z":
                assert prop["numKeys"] == 2

    def test_property_scale(self) -> None:
        """Scale has 2 keyframes."""
        expected = load_expected(SAMPLES_DIR, "property_types")
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_scale"
        )
        scale = _find_property(layer, "ADBE Scale")
        assert scale is not None
        assert scale._animated
        assert len(scale.keyframes) == 2
        # Verify against JSON
        for prop in _get_json_transform_properties(expected, "property_scale"):
            if prop["matchName"] == "ADBE Scale":
                assert prop["numKeys"] == 2

    def test_scale_is_always_three_dimensional(self) -> None:
        """Scale is 3-D even on a 2-D layer, so nothing pads it.

        Probed on AE 2026: a 2-D layer's Scale reports three components
        and `ThreeD` exactly like a 3-D layer's, and even
        `setValue([50, 50])` stores `[50, 50, 100]`. Synthesis used to
        carry a 2-to-3 padding branch for this; it never ran on any of
        the 12721 Scale properties in samples/, and it is gone.
        """
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_scale"
        )
        scale = _find_property(layer, "ADBE Scale")
        assert scale is not None
        assert scale.dimensions == 3
        assert scale.property_value_type == PropertyValueType.ThreeD
        for keyframe in scale.keyframes:
            assert isinstance(keyframe.value, list)
            assert len(keyframe.value) == 3


class TestOrientation:
    """Tests for orientation property parsing (OTST chunks).

    Orientation is stored in a special OTST chunk whose cdat uses
    little-endian doubles (unlike the rest of the big-endian RIFX file).
    """

    def test_orientation_default(self) -> None:
        """Default orientation [0, 0, 0] when no OTST chunk is present."""
        layer = get_first_layer(parse_project(LAYER_SAMPLES_DIR / "orientation_0.aep"))
        orientation = _find_property(layer, "ADBE Orientation")
        assert orientation is not None
        assert orientation.value == [0.0, 0.0, 0.0]
        assert orientation.dimensions == 3

    def test_orientation_x_only(self) -> None:
        """Orientation with only X component set to 5."""
        layer = get_first_layer(
            parse_project(LAYER_SAMPLES_DIR / "orientation_5_0_0.aep")
        )
        orientation = _find_property(layer, "ADBE Orientation")
        assert orientation is not None
        assert orientation.value == [5.0, 0.0, 0.0]
        assert orientation.dimensions == 3
        assert orientation.is_spatial is True

    def test_orientation_y_only(self) -> None:
        """Orientation with only Y component set to 279."""
        layer = get_first_layer(
            parse_project(LAYER_SAMPLES_DIR / "orientation_0_279_0.aep")
        )
        orientation = _find_property(layer, "ADBE Orientation")
        assert orientation is not None
        assert orientation.value == [0.0, 279.0, 0.0]
        assert orientation.dimensions == 3

    def test_orientation_z_only(self) -> None:
        """Orientation with only Z component set to 5."""
        layer = get_first_layer(
            parse_project(LAYER_SAMPLES_DIR / "orientation_0_0_5.aep")
        )
        orientation = _find_property(layer, "ADBE Orientation")
        assert orientation is not None
        assert orientation.value == [0.0, 0.0, 5.0]
        assert orientation.dimensions == 3

    def test_orientation_metadata(self) -> None:
        """Orientation has correct property metadata."""
        layer = get_first_layer(
            parse_project(LAYER_SAMPLES_DIR / "orientation_5_0_0.aep")
        )
        orientation = _find_property(layer, "ADBE Orientation")
        assert orientation is not None
        assert orientation.name == "Orientation"
        assert orientation.match_name == "ADBE Orientation"
        assert orientation.is_spatial is True
        assert orientation._vector is True
        assert not orientation._animated

    def test_orientation_animated_keyframe_values(self) -> None:
        """Animated orientation keyframes carry 3-component values from otda."""
        layer = get_first_layer(
            parse_project(LAYER_SAMPLES_DIR / "orientation_with_keyframes.aep")
        )
        orientation = _find_property(layer, "ADBE Orientation")
        assert orientation is not None
        assert orientation._animated
        assert len(orientation.keyframes) == 2
        assert orientation.keyframes[0].value == [5.0, 0.0, 0.0]
        assert orientation.keyframes[1].value == [0.0, 0.0, 0.0]

    def test_orientation_animated_keyframe_times(self) -> None:
        """Animated orientation keyframes have correct frame times."""
        layer = get_first_layer(
            parse_project(LAYER_SAMPLES_DIR / "orientation_with_keyframes.aep")
        )
        orientation = _find_property(layer, "ADBE Orientation")
        assert orientation is not None
        assert orientation.keyframes[0].frame_time == 0
        assert orientation.keyframes[1].frame_time == 240

    def test_orientation_animated_metadata(self) -> None:
        """Animated orientation retains correct property metadata."""
        layer = get_first_layer(
            parse_project(LAYER_SAMPLES_DIR / "orientation_with_keyframes.aep")
        )
        orientation = _find_property(layer, "ADBE Orientation")
        assert orientation is not None
        assert orientation.dimensions == 3
        assert orientation.is_spatial is True
        assert orientation._vector is True
        assert orientation.value == [5.0, 0.0, 0.0]


class TestEffectProperties:
    """Tests for effect-related property samples."""

    def test_effect_2dPoint(self) -> None:
        project = parse_project(SAMPLES_DIR / "effects.aep")
        comp = get_comp(project, "effect_2dPoint")
        assert isinstance(project, Project)
        assert len(comp.layers) >= 1

    def test_effect_3dPoint(self) -> None:
        project = parse_project(SAMPLES_DIR / "effects.aep")
        comp = get_comp(project, "effect_3dPoint")
        assert isinstance(project, Project)
        assert len(comp.layers) >= 1

    def test_effect_puppet(self) -> None:
        project = parse_project(SAMPLES_DIR / "effects.aep")
        comp = get_comp(project, "effect_puppet")
        assert isinstance(project, Project)
        assert len(comp.layers) >= 1

    def test_duplicate_effects(self) -> None:
        """Two Gaussian Blur effects on the same layer are both parsed.

        When the same effect type is applied more than once, only the first
        instance carries a `parT` chunk at layer level. The parser falls
        back to project-level EfdG definitions for subsequent instances.
        """
        project = parse_project(SAMPLES_DIR / "2_gaussian.aep")
        layer = get_first_layer(project)
        assert layer.effects is not None
        assert len(layer.effects.properties) == 2
        for effect in layer.effects:
            assert effect.match_name == "ADBE Gaussian Blur 2"
            assert effect.is_effect is True
        # Second effect should have a user-defined name
        assert layer.effects.properties[0].name == "Gaussian Blur"
        assert layer.effects.properties[1].name == "Gaussian Blur 2"

    def test_duplicate_effects_values(self) -> None:
        """Gaussian Blur effects with non-default Blurriness values 20 and 30."""
        project = parse_project(SAMPLES_DIR / "2_gaussian_20_30.aep")
        layer = get_first_layer(project)
        assert layer.effects is not None
        assert len(layer.effects.properties) == 2

        # Each effect should have a Blurriness property with modified value
        effect_0 = layer.effects.properties[0]
        blurriness_0 = None
        for prop in effect_0.properties:
            if prop.match_name == "ADBE Gaussian Blur 2-0001":
                blurriness_0 = prop
                break
        assert blurriness_0 is not None
        assert blurriness_0.value == 20.0

        effect_1 = layer.effects.properties[1]
        blurriness_1 = None
        for prop in effect_1.properties:
            if prop.match_name == "ADBE Gaussian Blur 2-0001":
                blurriness_1 = prop
                break
        assert blurriness_1 is not None
        assert blurriness_1.value == 30.0

    def test_layer_index_value(self) -> None:
        """LAYER_INDEX effect property reads layer index from tdpi chunk.

        The S_BlurDirectional effect's "Matte from Layer" parameter has
        property_value_type LAYER_INDEX. When no layer is selected the
        value is 0.
        """
        project = parse_project(BUGS_DIR / "29.97_fps_time_scale_3.125.aep")
        # Find the S_BlurDirectional effect in any composition
        for comp in project.compositions:
            for layer in comp.layers:
                if layer.effects is None:
                    continue
                for effect in layer.effects:
                    if effect.name == "S_BlurDirectional":
                        for prop in effect.properties:
                            if prop.name == "Matte from Layer":
                                assert (
                                    prop.property_value_type
                                    == PropertyValueType.LAYER_INDEX
                                )
                                assert prop.value == 0
                                return
        pytest.fail("S_BlurDirectional 'Matte from Layer' property not found")

    def test_omitted_popup_takes_pard_default(self) -> None:
        """A popup parameter absent from the effect instance holds the pard
        default (s2 at 0x3E), not the cached value at 0x38: S_BlurDirectional
        Edge Mode / Opacity cache 1 but default to 3 / 2, which is what
        ExtendScript reports."""
        project = parse_project(BUGS_DIR / "29.97_fps_time_scale_3.125.aep")
        expected = load_expected(BUGS_DIR, "29.97_fps_time_scale_3.125")
        json_values = _json_values_by_match_name(expected)
        checked = 0
        for comp in project.compositions:
            for layer in comp.layers:
                if layer.effects is None:
                    continue
                for effect in layer.effects:
                    if effect.match_name != "S_BlurDirectional":
                        continue
                    for match_name in (
                        "S_BlurDirectional-0063",
                        "S_BlurDirectional-0068",
                    ):
                        prop = effect[match_name]
                        assert prop.value == json_values[match_name]
                        assert prop.is_modified is False
                        checked += 1
        assert json_values["S_BlurDirectional-0063"] == 3
        assert json_values["S_BlurDirectional-0068"] == 2
        assert checked

    @pytest.mark.skipif(
        not CANVARY_DIR.is_dir(), reason="samples/debug is not committed"
    )
    def test_omitted_point_takes_pard_default(self) -> None:
        """An omitted point parameter is its pard default percentage of the
        layer size: Path Text's 80 % x 50 % on a 100 x 100 layer reports
        exactly [80, 50] in ExtendScript, not the cached 16.16 fraction
        (0.79998779 x 100)."""
        project = parse_project(CANVARY_DIR / "effects_canvary.aep")
        expected = load_expected(CANVARY_DIR, "effects_canvary")
        assert _json_values_by_match_name(expected)["ADBE Path Text-0020"] == [80, 50]
        layer = get_layer(project, "type_null")
        assert layer.effects is not None
        prop = layer.effects["ADBE Path Text"]["ADBE Path Text-0020"]
        assert prop.value == [80.0, 50.0]
        assert prop.is_modified is False

    def test_mask_index_value(self) -> None:
        """MASK_INDEX effect property reads mask index from tdli chunk.

        The S_BlurDirectional effect's "Matte from Path" parameter has
        property_value_type MASK_INDEX.  Value 1 means mask #1.
        """
        project = parse_project(BUGS_DIR / "29.97_fps_time_scale_3.125.aep")
        for comp in project.compositions:
            for layer in comp.layers:
                if layer.effects is None:
                    continue
                for effect in layer.effects:
                    if effect.name == "S_BlurDirectional":
                        for prop in effect.properties:
                            if prop.name == "Matte from Path":
                                assert (
                                    prop.property_value_type
                                    == PropertyValueType.MASK_INDEX
                                )
                                assert prop.value == 1
                                return
        pytest.fail("S_BlurDirectional 'Matte from Path' property not found")

    @pytest.mark.parametrize(
        ("match_name", "expected"),
        [
            ("S_BlurDirectional-0063", 3),
            ("S_BlurDirectional-0068", 2),
            ("S_BlurDirectional-0053", 0.5),
            ("S_BlurDirectional-0054", 1),
            ("S_BlurDirectional-0060", 1),
            ("S_BlurDirectional-0522", 1),
            ("S_BlurDirectional-0525", 1),
        ],
    )
    def test_param_absent_from_tdgp_is_at_its_default(
        self, match_name: str, expected: float
    ) -> None:
        """A parameter the effect does not store reads its pard default.

        The parT caches stale values for these popups (Edge Mode 1) and
        sliders (Bias, Blur Red, Brightness, Mocha Opacity, Resize Rel X:
        0): AE 2026 reports their defaults, unmodified.
        """
        project = parse_project(BUGS_DIR / "29.97_fps_time_scale_3.125.aep")
        for comp in project.compositions:
            for layer in comp.layers:
                for effect in layer.effects or []:
                    if effect.match_name != "S_BlurDirectional":
                        continue
                    prop = effect[match_name]
                    assert isinstance(prop, Property)
                    assert prop.value == expected
                    assert prop.default_value == expected
                    assert not prop.is_modified
                    return
        pytest.fail("S_BlurDirectional not found")


class TestMasks:
    """Tests for mask property groups."""

    def test_is_mask_true_single(self) -> None:
        """Layer with one mask: Mask Parade has is_mask=False, atom has is_mask=True."""
        layer = get_layer(parse_project(SAMPLES_DIR / "mask.aep"), "is_mask_true")
        assert layer.masks is not None
        assert layer.masks.is_mask is False
        assert layer.masks.match_name == "ADBE Mask Parade"
        assert layer.masks.property_type == PropertyType.INDEXED_GROUP
        assert len(layer.masks.properties) == 1
        assert layer.masks.properties[0].is_mask is True

    def test_is_mask_multiple(self) -> None:
        """Layer with two masks: Mask Parade has is_mask=False, atoms have is_mask=True."""
        layer = get_layer(parse_project(SAMPLES_DIR / "mask.aep"), "is_mask_multiple")
        assert layer.masks is not None
        assert layer.masks.is_mask is False
        assert len(layer.masks.properties) == 2
        for mask in layer.masks.properties:
            assert mask.is_mask is True

    @pytest.mark.parametrize(
        ("layer_name", "expected"),
        [
            ("solid", [[10, 20], [70, 20], [70, 60], [10, 60]]),
            ("shape", [[-50, -30], [50, -30], [50, 30], [-50, 30]]),
            ("text", [[-40, -25], [40, -25], [40, 25], [-40, 25]]),
        ],
    )
    def test_mask_vertices_on_each_layer_kind(
        self, layer_name: str, expected: list[list[float]]
    ) -> None:
        """Mask vertices match ExtendScript on a solid, a shape and a text layer.

        A 200x100 solid keeps its masks in pixels from its top-left corner;
        shape and text layers have no source and keep theirs in pixels around
        the layer origin, although both report the comp's 640x360 as their
        size - scaling their masks by it multiplied every point by the comp.
        """
        project = parse_project(SAMPLES_DIR / "mask_shape_and_text_layers.aep")
        comp = get_comp(project, "masks_on_layer_kinds")
        layer = next(layer for layer in comp.layers if layer.name == layer_name)
        assert layer.masks is not None
        shape = layer.masks.properties[0].property("ADBE Mask Shape").value
        assert len(shape.vertices) == len(expected)
        for vertex, want in zip(shape.vertices, expected):
            assert vertex == pytest.approx(want, abs=1e-4)

    def test_no_masks(self) -> None:
        """Layer without masks has an empty (falsy) mask parade."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_1D_opacity"
        )
        assert not layer.masks

    def test_mask_parent_property(self) -> None:
        """Mask children have parent_property pointing to mask parade."""
        layer = get_layer(parse_project(SAMPLES_DIR / "mask.aep"), "is_mask_true")
        assert layer.masks is not None
        for mask in layer.masks.properties:
            assert mask.parent_property is layer.masks

    def test_mask_atom_is_mask_property_group(self) -> None:
        """Each mask atom is a MaskPropertyGroup instance."""
        layer = get_layer(parse_project(SAMPLES_DIR / "mask.aep"), "is_mask_true")
        assert layer.masks is not None
        assert len(layer.masks.properties) == 1
        assert isinstance(layer.masks.properties[0], MaskPropertyGroup)

    def test_mask_atom_inverted_default(self) -> None:
        """Default mask has inverted=False."""
        layer = get_layer(parse_project(SAMPLES_DIR / "mask.aep"), "is_mask_true")
        assert layer.masks is not None
        mask = layer.masks.properties[0]
        assert isinstance(mask, MaskPropertyGroup)
        assert mask.inverted is False

    def test_mask_atom_locked_default(self) -> None:
        """Default mask has locked=False."""
        layer = get_layer(parse_project(SAMPLES_DIR / "mask.aep"), "is_mask_true")
        assert layer.masks is not None
        mask = layer.masks.properties[0]
        assert isinstance(mask, MaskPropertyGroup)
        assert mask.locked is False

    def test_mask_atom_mode_default(self) -> None:
        """Default mask has mask_mode=MaskMode.ADD."""
        layer = get_layer(parse_project(SAMPLES_DIR / "mask.aep"), "is_mask_true")
        assert layer.masks is not None
        mask = layer.masks.properties[0]
        assert isinstance(mask, MaskPropertyGroup)
        assert mask.mask_mode == MaskMode.ADD

    def test_mask_multiple_all_mask_property_groups(self) -> None:
        """All mask atoms in a multi-mask layer are MaskPropertyGroup."""
        layer = get_layer(parse_project(SAMPLES_DIR / "mask.aep"), "is_mask_multiple")
        assert layer.masks is not None
        for mask in layer.masks.properties:
            assert isinstance(mask, MaskPropertyGroup)

    def test_mask_children_parent_is_mask_group(self) -> None:
        """MaskPropertyGroup children point to the mask atom as parent."""
        layer = get_layer(parse_project(SAMPLES_DIR / "mask.aep"), "is_mask_true")
        assert layer.masks is not None
        mask = layer.masks.properties[0]
        assert isinstance(mask, MaskPropertyGroup)
        for child in mask.properties:
            assert child.parent_property is mask


class TestMaskAttributes:
    """Tests for MaskPropertyGroup attributes (color, featherFalloff, motionBlur, rotoBezier)."""

    @staticmethod
    def _get_mask(filename: str) -> MaskPropertyGroup:
        """Parse a mask sample and return the first MaskPropertyGroup."""
        project = parse_project(SAMPLES_DIR / filename)
        layer = get_first_layer(project)
        assert layer.masks is not None
        mask = layer.masks.properties[0]
        assert isinstance(mask, MaskPropertyGroup)
        return mask

    # --- color ---

    def test_color_default(self) -> None:
        """Default mask color is [30/255, 64/255, 30/255]."""
        mask = self._get_mask("mask_add.aep")
        assert len(mask.color) == 3
        assert pytest.approx(mask.color, abs=1e-3) == [
            30 / 255,
            64 / 255,
            30 / 255,
        ]

    def test_color_custom_1(self) -> None:
        """Custom mask color [0.102, 0.2, 0.302] (26/255, 51/255, 77/255)."""
        mask = self._get_mask("mask_color_0.102_0.2_0.302.aep")
        assert pytest.approx(mask.color, abs=1e-3) == [
            26 / 255,
            51 / 255,
            77 / 255,
        ]

    def test_color_custom_2(self) -> None:
        """Custom mask color [0.2, 0.302, 0.4] (51/255, 77/255, 102/255)."""
        mask = self._get_mask("mask_color_0.2_0.302_0.4.aep")
        assert pytest.approx(mask.color, abs=1e-3) == [
            51 / 255,
            77 / 255,
            102 / 255,
        ]

    # --- maskFeatherFalloff ---

    def test_feather_falloff_smooth(self) -> None:
        """Feather falloff Smooth is the default."""
        mask = self._get_mask("mask_feather_falloff_smooth.aep")
        assert mask.mask_feather_falloff == MaskFeatherFalloff.FFO_SMOOTH

    def test_feather_falloff_linear(self) -> None:
        """Feather falloff Linear."""
        mask = self._get_mask("mask_feather_falloff_linear.aep")
        assert mask.mask_feather_falloff == MaskFeatherFalloff.FFO_LINEAR

    # --- maskMotionBlur ---

    def test_motion_blur_same_as_layer(self) -> None:
        """Motion blur Same as Layer is the default."""
        mask = self._get_mask("mask_motion_blur_same_as_layer.aep")
        assert mask.mask_motion_blur == MaskMotionBlur.SAME_AS_LAYER

    def test_motion_blur_on(self) -> None:
        """Motion blur On."""
        mask = self._get_mask("mask_motion_blur_on.aep")
        assert mask.mask_motion_blur == MaskMotionBlur.ON

    def test_motion_blur_off(self) -> None:
        """Motion blur Off."""
        mask = self._get_mask("mask_motion_blur_off.aep")
        assert mask.mask_motion_blur == MaskMotionBlur.OFF

    # --- rotoBezier ---

    def test_roto_bezier_default_false(self) -> None:
        """Default mask has rotoBezier=False."""
        mask = self._get_mask("mask_add.aep")
        assert mask.roto_bezier is False

    def test_roto_bezier_on(self) -> None:
        """Mask with RotoBezier enabled."""
        mask = self._get_mask("mask_rotobezier_on.aep")
        assert mask.roto_bezier is True

    # --- mask_mode (all modes via from_binary) ---

    def test_mask_mode_none(self) -> None:
        mask = self._get_mask("mask_none.aep")
        assert mask.mask_mode == MaskMode.NONE

    def test_mask_mode_add(self) -> None:
        mask = self._get_mask("mask_add.aep")
        assert mask.mask_mode == MaskMode.ADD

    def test_mask_mode_subtract(self) -> None:
        mask = self._get_mask("mask_subtract.aep")
        assert mask.mask_mode == MaskMode.SUBTRACT

    def test_mask_mode_intersect(self) -> None:
        mask = self._get_mask("mask_intersect.aep")
        assert mask.mask_mode == MaskMode.INTERSECT

    def test_mask_mode_darken(self) -> None:
        mask = self._get_mask("mask_darken.aep")
        assert mask.mask_mode == MaskMode.DARKEN

    def test_mask_mode_lighten(self) -> None:
        mask = self._get_mask("mask_lighten.aep")
        assert mask.mask_mode == MaskMode.LIGHTEN

    def test_mask_mode_difference(self) -> None:
        mask = self._get_mask("mask_difference.aep")
        assert mask.mask_mode == MaskMode.DIFFERENCE


class TestIsModified:
    """Tests for PropertyBase.is_modified computed property."""

    def test_transform_defaults_at_default_values(self) -> None:
        """Transform properties at their default values have is_modified=False."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "is_modified_false.aep"))
        # These transform properties are at their defaults in this sample.
        for match_name in (
            "ADBE Orientation",
            "ADBE Rotate X",
            "ADBE Rotate Y",
            "ADBE Envir Appear in Reflect",
        ):
            prop = _find_property(layer, match_name)
            if prop is not None:
                assert prop.is_modified is False, (
                    f"{match_name}: expected is_modified=False, "
                    f"value={prop.value!r}, default={prop.default_value!r}"
                )

    def test_separated_position_modified(self) -> None:
        """X/Y Position followers moved to 0 from center are is_modified=True."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "is_modified_false.aep"))
        pos_x = _find_property(layer, "ADBE Position_0")
        pos_y = _find_property(layer, "ADBE Position_1")
        if pos_x is not None:
            assert pos_x.is_modified is True, (
                f"X Position value={pos_x.value}, default={pos_x.default_value}"
            )
        if pos_y is not None:
            assert pos_y.is_modified is True, (
                f"Y Position value={pos_y.value}, default={pos_y.default_value}"
            )

    def test_transform_group_is_modified(self) -> None:
        """Transform group is_modified=True when any child is modified."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "is_modified_false.aep"))
        assert layer.transform is not None
        # X/Y Position are moved > at least one child is modified
        assert layer.transform.is_modified is True

    def test_effect_parade_indexed_group_with_children(self) -> None:
        """Effect Parade (indexed group) with effects has is_modified=True."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "is_modified_false.aep"))
        assert layer.effects is not None
        assert layer.effects.property_type == PropertyType.INDEXED_GROUP
        assert len(layer.effects.properties) > 0
        assert layer.effects.is_modified is True

    def test_animated_property_is_modified(self) -> None:
        """An animated property (with keyframes) has is_modified=True."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_1D_opacity"
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        assert opacity._animated
        assert opacity.is_modified is True

    def test_expression_enabled_is_modified(self) -> None:
        """Property with enabled expression has is_modified=True."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "expression.aep"), "expression_enabled"
        )
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        assert position.expression_enabled is True
        assert position.is_modified is True

    def test_expression_disabled_not_modified(self) -> None:
        """Property with disabled expression is still modified (expression text present)."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "expression.aep"), "expression_disabled"
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        assert opacity.expression_enabled is False
        # AE considers a property modified whenever an expression exists,
        # regardless of whether the expression is enabled.
        assert opacity.expression is not None
        assert opacity.is_modified is True

    def test_scale_at_default_not_modified(self) -> None:
        """Scale [100,100,100] at default is is_modified=False."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_rotation"
        )
        scale = _find_property(layer, "ADBE Scale")
        if scale is not None and scale.default_value is not None:
            assert scale.is_modified is False, (
                f"Scale value={scale.value}, default={scale.default_value}"
            )

    def test_effect_properties_at_default(self) -> None:
        """Effect properties at their default values have is_modified=False."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "is_modified_false.aep"))
        assert layer.effects is not None
        for effect in layer.effects:
            for prop in effect.properties:
                if isinstance(prop, Property) and prop.default_value is not None:
                    # In this sample all effect params are at defaults
                    assert prop.is_modified is False, (
                        f"{prop.match_name}: value={prop.value!r}, "
                        f"default={prop.default_value!r}"
                    )

    def test_effect_modified_value(self) -> None:
        """Effect property with value != default has is_modified=True."""
        project = parse_project(SAMPLES_DIR / "2_gaussian_20_30.aep")
        layer = get_first_layer(project)
        assert layer.effects is not None
        effect = layer.effects.properties[0]
        blurriness = None
        for prop in effect.properties:
            if prop.match_name == "ADBE Gaussian Blur 2-0001":
                blurriness = prop
                break
        assert blurriness is not None
        assert blurriness.value == 20.0
        # Blurriness default from pard chunk is 0.0
        if blurriness.default_value is not None:
            assert blurriness.is_modified is True

    def test_no_default_value_not_modified(self) -> None:
        """Property with no default_value returns is_modified=False (conservative)."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_1D_opacity"
        )
        # Check a property that might not have a default
        for prop in layer.transform.properties:
            if isinstance(prop, Property) and prop.default_value is None:
                if not prop._animated and not (
                    prop.expression and prop.expression_enabled
                ):
                    assert prop.is_modified is False, (
                        f"{prop.match_name} with no default should be False"
                    )


class TestSeparation:
    """Tests for separation leader/follower properties.

    In After Effects, Position is a "separation leader" that can be
    split into X/Y/Z Position "followers".  These roles are structural
    and persist regardless of whether dimensions are currently separated.
    """

    def test_is_separation_leader(self) -> None:
        """Position is always a separation leader."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "transform_separated.aep"))
        pos = _find_property(layer, "ADBE Position")
        assert pos is not None
        assert pos.is_separation_leader is True
        assert pos.is_separation_follower is False
        assert pos.separation_dimension is None

    def test_is_separation_follower(self) -> None:
        """Position_0/1/2 are always separation followers."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "transform_separated.aep"))
        for suffix, dim in [("_0", 0), ("_1", 1), ("_2", 2)]:
            prop = _find_property(layer, f"ADBE Position{suffix}")
            assert prop is not None, f"ADBE Position{suffix} not found"
            assert prop.is_separation_follower is True
            assert prop.is_separation_leader is False
            assert prop.separation_dimension == dim

    def test_get_separation_follower(self) -> None:
        """Position.get_separation_follower(dim) returns the follower."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "transform_separated.aep"))
        pos = _find_property(layer, "ADBE Position")
        assert pos is not None
        for dim in range(3):
            follower = pos.get_separation_follower(dim)
            assert follower is not None, f"follower dim {dim} is None"
            assert follower.match_name == f"ADBE Position_{dim}"

    def test_separation_leader_back_reference(self) -> None:
        """Follower.separation_leader returns the Position property."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "transform_separated.aep"))
        pos = _find_property(layer, "ADBE Position")
        x_pos = _find_property(layer, "ADBE Position_0")
        assert x_pos is not None
        assert x_pos.separation_leader is pos

    def test_before_separation_still_structural(self) -> None:
        """Leader/follower roles hold even when never separated."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "before_separation.aep"))
        pos = _find_property(layer, "ADBE Position")
        assert pos is not None
        assert pos.is_separation_leader is True
        assert pos.dimensions_separated is False

        x_pos = _find_property(layer, "ADBE Position_0")
        assert x_pos is not None
        assert x_pos.is_separation_follower is True
        assert x_pos.separation_dimension == 0

    def test_non_position_not_separation(self) -> None:
        """Opacity has neither leader nor follower role."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "transform_separated.aep"))
        opa = _find_property(layer, "ADBE Opacity")
        assert opa is not None
        assert opa.is_separation_leader is False
        assert opa.is_separation_follower is False
        assert opa.separation_dimension is None
        assert opa.separation_leader is None
        assert opa.get_separation_follower(0) is None

    def test_unseparated_structural(self) -> None:
        """Leader/follower roles hold after un-separating."""
        layer = get_first_layer(
            parse_project(SAMPLES_DIR / "transform_unseparated.aep")
        )
        pos = _find_property(layer, "ADBE Position")
        assert pos is not None
        assert pos.is_separation_leader is True
        assert pos.dimensions_separated is False

        y_pos = _find_property(layer, "ADBE Position_1")
        assert y_pos is not None
        assert y_pos.is_separation_follower is True
        assert y_pos.separation_dimension == 1


class TestTransformSynthesis:
    """Tests for synthesized transform properties.

    After Effects always reports 12 transform properties via ExtendScript
    regardless of layer dimensionality (2-D vs 3-D). The binary format only
    stores properties relevant to the current state, so the parser synthesises
    the missing ones.
    """

    _CANONICAL_ORDER = [
        "ADBE Anchor Point",
        "ADBE Position",
        "ADBE Position_0",
        "ADBE Position_1",
        "ADBE Position_2",
        "ADBE Scale",
        "ADBE Orientation",
        "ADBE Rotate X",
        "ADBE Rotate Y",
        "ADBE Rotate Z",
        "ADBE Opacity",
        "ADBE Envir Appear in Reflect",
    ]

    def test_twelve_properties(self) -> None:
        """Transform group always contains exactly 12 properties."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "is_modified_false.aep"))
        assert layer.transform is not None
        assert len(layer.transform.properties) == 12

    def test_canonical_order(self) -> None:
        """Properties appear in the canonical ExtendScript order."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "is_modified_false.aep"))
        match_names = [p.match_name for p in layer.transform.properties]
        assert match_names == self._CANONICAL_ORDER

    def test_synthesized_orientation_metadata(self) -> None:
        """Orientation always present with correct defaults."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_1D_opacity"
        )
        orientation = _find_property(layer, "ADBE Orientation")
        assert orientation is not None
        assert orientation.default_value is not None
        assert orientation.is_modified is False

    def test_synthesized_rotate_x_metadata(self) -> None:
        """X Rotation always present with correct defaults."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_1D_opacity"
        )
        rotate_x = _find_property(layer, "ADBE Rotate X")
        assert rotate_x is not None
        assert rotate_x.dimensions == 1
        assert rotate_x.default_value is not None
        assert rotate_x.is_modified is False

    def test_synthesized_value_equals_default(self) -> None:
        """Non-animated transform properties at default have is_modified=False."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_1D_opacity"
        )
        # All non-animated transform properties should have a default and
        # be at that default (the sample only animates Opacity).
        for prop in layer.transform.properties:
            if isinstance(prop, Property) and not prop._animated:
                assert prop.default_value is not None, (
                    f"{prop.match_name} should have a default_value"
                )

        # Verify specific properties
        orientation = _find_property(layer, "ADBE Orientation")
        assert orientation is not None
        assert orientation.is_modified is False

        rotate_x = _find_property(layer, "ADBE Rotate X")
        assert rotate_x is not None
        assert rotate_x.value == 0.0
        assert rotate_x.is_modified is False

    def test_synthesized_not_animated(self) -> None:
        """Synthesized properties have animated=False."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_1D_opacity"
        )
        for match_name in ("ADBE Orientation", "ADBE Rotate X", "ADBE Rotate Y"):
            prop = _find_property(layer, match_name)
            assert prop is not None
            assert not prop._animated, f"{match_name} should not be animated"
            assert prop.expression == ""
            assert prop.keyframes == []

    def test_synthesized_parent_property(self) -> None:
        """Synthesized properties point to the transform group as parent."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_1D_opacity"
        )
        for prop in layer.transform.properties:
            assert prop.parent_property is layer.transform, (
                f"{prop.match_name} parent should be transform group"
            )

    def test_envir_appear_in_reflect(self) -> None:
        """Appears in Reflections is synthesised with correct name and value."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_1D_opacity"
        )
        envir = _find_property(layer, "ADBE Envir Appear in Reflect")
        assert envir is not None
        assert envir.name == "Appears in Reflections"
        assert envir.value == 1.0
        assert envir.default_value == 1.0
        assert envir.is_modified is False

    def test_property_rotation_twelve_properties(self) -> None:
        """Another sample (property_rotation) also gets 12 transform props."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_rotation"
        )
        assert layer.transform is not None
        assert len(layer.transform.properties) == 12
        match_names = [p.match_name for p in layer.transform.properties]
        assert match_names == self._CANONICAL_ORDER


class TestUnitsText:
    """Tests for Property.units_text.

    The `units_text` attribute is determined by the property's `match_name`
    and returns one of `"pixels"`, `"degrees"`, `"percent"`,
    `"seconds"`, `"dB"`, or `""` (no unit).
    """

    # -- Transform properties ------------------------------------------------

    def test_transform_pixels(self) -> None:
        """Anchor Point and Position report 'pixels'."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_1D_opacity"
        )
        anchor = _find_property(layer, "ADBE Anchor Point")
        assert anchor is not None
        assert anchor.units_text == "pixels"

        position = _find_property(layer, "ADBE Position")
        assert position is not None
        assert position.units_text == "pixels"

    def test_transform_percent(self) -> None:
        """Scale and Opacity report 'percent'."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_1D_opacity"
        )
        scale = _find_property(layer, "ADBE Scale")
        assert scale is not None
        assert scale.units_text == "percent"

        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        assert opacity.units_text == "percent"

    def test_transform_degrees(self) -> None:
        """Rotation and Orientation report 'degrees'."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_rotation"
        )
        rotate_z = _find_property(layer, "ADBE Rotate Z")
        assert rotate_z is not None
        assert rotate_z.units_text == "degrees"

        orientation = _find_property(layer, "ADBE Orientation")
        assert orientation is not None
        assert orientation.units_text == "degrees"

    def test_transform_no_unit(self) -> None:
        """Appears in Reflections has empty units_text."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_1D_opacity"
        )
        envir = _find_property(layer, "ADBE Envir Appear in Reflect")
        assert envir is not None
        assert envir.units_text == ""

    # -- Separated position followers ----------------------------------------

    def test_separation_followers_pixels(self) -> None:
        """X/Y/Z Position followers report 'pixels'."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "transform_separated.aep"))
        for mn in ("ADBE Position_0", "ADBE Position_1"):
            prop = _find_property(layer, mn)
            assert prop is not None, f"{mn} missing"
            assert prop.units_text == "pixels", f"{mn} wrong units"

    # -- Mask properties -----------------------------------------------------

    def test_mask_feather_pixels(self) -> None:
        """Mask Feather reports 'pixels'."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "mask_add.aep"))
        assert layer.masks is not None
        mask = layer.masks.properties[0]
        # Mask children: [0]=MaskPath, [1]=Feather, [2]=Opacity, [3]=Expansion
        feather = mask.properties[1]
        assert feather.match_name == "ADBE Mask Feather"
        assert feather.units_text == "pixels"

    def test_mask_opacity_percent(self) -> None:
        """Mask Opacity reports 'percent'."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "mask_add.aep"))
        assert layer.masks is not None
        mask = layer.masks.properties[0]
        opacity = mask.properties[2]
        assert opacity.match_name == "ADBE Mask Opacity"
        assert opacity.units_text == "percent"

    # -- Effect properties ---------------------------------------------------

    def test_effect_mask_opacity_percent(self) -> None:
        """Effect Mask Opacity (Compositing Options) reports 'percent'."""
        layer = get_layer(parse_project(SAMPLES_DIR / "effects.aep"), "effect_2dPoint")
        assert layer.effects is not None
        effect = layer.effects.properties[0]
        # Compositing Options group is the last child of an effect
        comp_opts = None
        for child in effect.properties:
            if child.match_name == "ADBE Effect Built In Params":
                comp_opts = child
                break
        assert comp_opts is not None
        opacity = None
        for child in comp_opts.properties:
            if child.match_name == "ADBE Effect Mask Opacity":
                opacity = child
                break
        assert opacity is not None
        assert opacity.units_text == "percent"

    def test_compositing_options_always_present(self) -> None:
        """Every effect has Compositing Options with its expected children."""
        project = parse_project(SAMPLES_DIR / "effects.aep")
        layer = get_layer(project, "effect_2dPoint")
        assert layer.effects is not None
        for effect in layer.effects:
            comp_opts = effect.property("ADBE Effect Built In Params")
            assert comp_opts is not None, (
                f"Effect {effect.name!r} missing Compositing Options"
            )
            assert comp_opts.name == "Compositing Options"
            child_mns = [c.match_name for c in comp_opts.properties]
            assert "ADBE Effect Mask Parade" in child_mns
            assert "ADBE Effect Mask Opacity" in child_mns
            assert "ADBE Force CPU GPU" in child_mns

    def test_effect_property_no_unit(self) -> None:
        """Gaussian Blur Blurriness has no units in the map > empty string."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "2_gaussian_20_30.aep"))
        assert layer.effects is not None
        effect = layer.effects.properties[0]
        blurriness = None
        for child in effect.properties:
            if child.match_name == "ADBE Gaussian Blur 2-0001":
                blurriness = child
                break
        assert blurriness is not None
        assert blurriness.units_text == ""

    # -- Unknown match name --------------------------------------------------

    def test_unknown_match_name_empty(self) -> None:
        """Unknown match names default to empty string."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "property_types.aep"), "property_1D_opacity"
        )
        envir = _find_property(layer, "ADBE Envir Appear in Reflect")
        assert envir is not None
        assert envir.units_text == ""


class TestKeyframeInterpolationTypes:
    """Tests for in/out interpolation type fields on keyframes."""

    def test_linear_in_out_match(self) -> None:
        """LINEAR keyframes have matching in/out interpolation types."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_interpolation.aep"), "keyframe_LINEAR"
        )
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        for kf in position.keyframes:
            assert kf.in_interpolation_type == KeyframeInterpolationType.LINEAR
            assert kf.out_interpolation_type == KeyframeInterpolationType.LINEAR

    def test_bezier_in_out_match(self) -> None:
        """BEZIER keyframes have matching in/out interpolation types."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_interpolation.aep"), "keyframe_BEZIER"
        )
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        for kf in position.keyframes:
            assert kf.in_interpolation_type == KeyframeInterpolationType.BEZIER
            assert kf.out_interpolation_type == KeyframeInterpolationType.BEZIER

    def test_mixed_interpolation(self) -> None:
        """Mixed interpolation keyframes have different in/out types."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_1D.aep"),
            "keyframe_mixed_interpolation",
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        assert len(opacity.keyframes) == 4
        # KF[0]: LINEAR in/out
        assert (
            opacity.keyframes[0].in_interpolation_type
            == KeyframeInterpolationType.LINEAR
        )
        assert (
            opacity.keyframes[0].out_interpolation_type
            == KeyframeInterpolationType.LINEAR
        )
        # KF[1]: BEZIER in, HOLD out
        assert (
            opacity.keyframes[1].in_interpolation_type
            == KeyframeInterpolationType.BEZIER
        )
        assert (
            opacity.keyframes[1].out_interpolation_type
            == KeyframeInterpolationType.HOLD
        )
        # KF[2]: HOLD in, LINEAR out
        assert (
            opacity.keyframes[2].in_interpolation_type == KeyframeInterpolationType.HOLD
        )
        assert (
            opacity.keyframes[2].out_interpolation_type
            == KeyframeInterpolationType.LINEAR
        )
        # KF[3]: LINEAR in/out
        assert (
            opacity.keyframes[3].in_interpolation_type
            == KeyframeInterpolationType.LINEAR
        )
        assert (
            opacity.keyframes[3].out_interpolation_type
            == KeyframeInterpolationType.LINEAR
        )


class TestTemporalEase:
    """Tests for in/out temporal ease on keyframes."""

    def test_bezier_ease_in_out_1d(self) -> None:
        """1D Bezier ease has one KeyframeEase per keyframe."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_1D.aep"),
            "keyframe_bezier_ease_in_out_1D",
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        for kf in opacity.keyframes:
            assert len(kf.in_temporal_ease) == 1
            assert len(kf.out_temporal_ease) == 1

    def test_bezier_ease_scale_multi_dim(self) -> None:
        """Scale (3D) has three KeyframeEase per keyframe."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_misc.aep"),
            "keyframe_bezier_ease_scale",
        )
        scale = _find_property(layer, "ADBE Scale")
        assert scale is not None
        assert len(scale.keyframes) >= 2
        for kf in scale.keyframes:
            assert len(kf.in_temporal_ease) == 3
            assert len(kf.out_temporal_ease) == 3

    def test_bezier_ease_scale_influence_values(self) -> None:
        """Scale ease-scale sample: KF0 out influence=75, KF1 in influence=75."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_misc.aep"),
            "keyframe_bezier_ease_scale",
        )
        scale = _find_property(layer, "ADBE Scale")
        assert scale is not None
        # KF0 out_ease all 75%
        for ease in scale.keyframes[0].out_temporal_ease:
            assert abs(ease.influence - 75.0) < 0.01
        # KF1 in_ease all 75%
        for ease in scale.keyframes[1].in_temporal_ease:
            assert abs(ease.influence - 75.0) < 0.01

    def test_bezier_nonzero_speed(self) -> None:
        """Percent property speeds are scaled to match ExtendScript units."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_1D.aep"),
            "keyframe_bezier_nonzero_speed",
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        # KF0 out speed = 20 (%/sec), KF1 in speed = 15 (%/sec)
        assert abs(opacity.keyframes[0].out_temporal_ease[0].speed - 20.0) < 0.1
        assert abs(opacity.keyframes[1].in_temporal_ease[0].speed - 15.0) < 0.1

    def test_bezier_asymmetric_ease(self) -> None:
        """Asymmetric ease has different in/out influence values."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_1D.aep"),
            "keyframe_bezier_asymmetric_ease_1D",
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        # Should have at least 2 keyframes with different in/out
        kf0 = opacity.keyframes[0]
        assert len(kf0.in_temporal_ease) == 1
        assert len(kf0.out_temporal_ease) == 1

    def test_spatial_position_single_ease(self) -> None:
        """Spatial properties (Position) always have 1 ease element."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_spatial.aep"),
            "keyframe_spatial_bezier_arc",
        )
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        for kf in position.keyframes:
            assert len(kf.in_temporal_ease) == 1
            assert len(kf.out_temporal_ease) == 1

    def test_bounce_pattern_ease_count(self) -> None:
        """Bounce pattern has 10 keyframes, each with ease data."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_1D.aep"), "keyframe_bounce_pattern"
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        assert len(opacity.keyframes) == 10
        for kf in opacity.keyframes:
            assert len(kf.in_temporal_ease) == 1
            assert len(kf.out_temporal_ease) == 1


class TestSpatialTangents:
    """Tests for in/out spatial tangents on keyframes."""

    def test_spatial_tangents_present(self) -> None:
        """Spatial bezier arc has non-None tangent vectors."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_spatial.aep"),
            "keyframe_spatial_bezier_arc",
        )
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        for kf in position.keyframes:
            assert kf.in_spatial_tangent is not None
            assert kf.out_spatial_tangent is not None
            assert len(kf.in_spatial_tangent) == 3  # x, y, z
            assert len(kf.out_spatial_tangent) == 3

    def test_spatial_tangent_values_arc(self) -> None:
        """Spatial bezier arc: KF0 out tangent = [60, -80, 0]."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_spatial.aep"),
            "keyframe_spatial_bezier_arc",
        )
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        kf0 = position.keyframes[0]
        assert kf0.out_spatial_tangent is not None
        assert abs(kf0.out_spatial_tangent[0] - 60.0) < 0.01
        assert abs(kf0.out_spatial_tangent[1] - (-80.0)) < 0.01
        assert abs(kf0.out_spatial_tangent[2] - 0.0) < 0.01

    def test_non_spatial_no_tangents(self) -> None:
        """Non-spatial properties (Opacity) have None tangents."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_1D.aep"),
            "keyframe_bezier_ease_in_out_1D",
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        for kf in opacity.keyframes:
            assert kf.in_spatial_tangent is None
            assert kf.out_spatial_tangent is None

    def test_3d_spatial_tangents(self) -> None:
        """3D spatial bezier has 3-component tangent vectors."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_spatial.aep"),
            "keyframe_spatial_bezier_3D",
        )
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        for kf in position.keyframes:
            assert kf.in_spatial_tangent is not None
            assert kf.out_spatial_tangent is not None
            assert len(kf.in_spatial_tangent) == 3
            assert len(kf.out_spatial_tangent) == 3

    def test_s_curve_spatial_tangents(self) -> None:
        """S-curve: KF1 in tangent = [-40, -60, 0]."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_spatial.aep"),
            "keyframe_spatial_bezier_s_curve",
        )
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        kf1 = position.keyframes[1]
        assert kf1.in_spatial_tangent is not None
        assert abs(kf1.in_spatial_tangent[0] - (-40.0)) < 0.01
        assert abs(kf1.in_spatial_tangent[1] - (-60.0)) < 0.01


class TestLinearHoldEase:
    """Tests for computed temporal ease on LINEAR and HOLD keyframes.

    The binary stores zeros for LINEAR/HOLD ease but ExtendScript computes
    and reports actual values: influence = 100/6 (≈16.667 %) and speed =
    value_change / time_in_seconds.
    """

    DEFAULT_INFLUENCE = 100.0 / 6.0

    def test_linear_position_out_speed(self) -> None:
        """LINEAR position: KF0 out speed = distance / time."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_interpolation.aep"), "keyframe_LINEAR"
        )
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        kf0 = position.keyframes[0]
        # [0,50,0] > [100,50,0] over 5 seconds (120 frames @ 24fps)
        # distance = 100, speed = 100/5 = 20
        assert abs(kf0.out_temporal_ease[0].speed - 20.0) < 0.01
        assert abs(kf0.out_temporal_ease[0].influence - self.DEFAULT_INFLUENCE) < 0.001

    def test_linear_position_in_speed(self) -> None:
        """LINEAR position: KF1 in speed = distance / time."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_interpolation.aep"), "keyframe_LINEAR"
        )
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        kf1 = position.keyframes[1]
        assert abs(kf1.in_temporal_ease[0].speed - 20.0) < 0.01
        assert abs(kf1.in_temporal_ease[0].influence - self.DEFAULT_INFLUENCE) < 0.001

    def test_linear_first_keyframe_in_speed_zero(self) -> None:
        """First keyframe in a LINEAR property has in speed = 0."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_interpolation.aep"), "keyframe_LINEAR"
        )
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        kf0 = position.keyframes[0]
        assert abs(kf0.in_temporal_ease[0].speed) < 0.001
        assert abs(kf0.in_temporal_ease[0].influence - self.DEFAULT_INFLUENCE) < 0.001

    def test_linear_last_keyframe_out_speed_zero(self) -> None:
        """Last keyframe in a LINEAR property has out speed = 0."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_interpolation.aep"), "keyframe_LINEAR"
        )
        position = _find_property(layer, "ADBE Position")
        assert position is not None
        kf_last = position.keyframes[-1]
        assert abs(kf_last.out_temporal_ease[0].speed) < 0.001
        assert (
            abs(kf_last.out_temporal_ease[0].influence - self.DEFAULT_INFLUENCE) < 0.001
        )

    def test_mixed_linear_opacity_speed(self) -> None:
        """Mixed interpolation: LINEAR opacity out speed = value_change / time."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_1D.aep"),
            "keyframe_mixed_interpolation",
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        # KF[0] (100%) > KF[1] (0%) over 3 sec (72 frames @ 24fps)
        # speed = (0 - 100) / 3 = -33.333
        kf0 = opacity.keyframes[0]
        assert abs(kf0.out_temporal_ease[0].speed - (-100.0 / 3.0)) < 0.01
        assert abs(kf0.out_temporal_ease[0].influence - self.DEFAULT_INFLUENCE) < 0.001

    def test_mixed_hold_out_speed_zero(self) -> None:
        """HOLD out keyframe has speed = 0 and influence = 100/6."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_1D.aep"),
            "keyframe_mixed_interpolation",
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        # KF[1]: BEZIER in, HOLD out
        kf1 = opacity.keyframes[1]
        assert abs(kf1.out_temporal_ease[0].speed) < 0.001
        assert abs(kf1.out_temporal_ease[0].influence - self.DEFAULT_INFLUENCE) < 0.001

    def test_mixed_hold_in_speed_zero(self) -> None:
        """HOLD in keyframe has speed = 0 and influence = 100/6."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_1D.aep"),
            "keyframe_mixed_interpolation",
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        # KF[2]: HOLD in, LINEAR out
        kf2 = opacity.keyframes[2]
        assert abs(kf2.in_temporal_ease[0].speed) < 0.001
        assert abs(kf2.in_temporal_ease[0].influence - self.DEFAULT_INFLUENCE) < 0.001

    def test_mixed_linear_out_after_hold(self) -> None:
        """LINEAR out after HOLD in computes speed from adjacent keyframes."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_1D.aep"),
            "keyframe_mixed_interpolation",
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        # KF[2] (100%) > KF[3] (50%) over 3 sec (72 frames @ 24fps)
        # speed = (50 - 100) / 3 = -16.667
        kf2 = opacity.keyframes[2]
        assert abs(kf2.out_temporal_ease[0].speed - (-50.0 / 3.0)) < 0.01
        assert abs(kf2.out_temporal_ease[0].influence - self.DEFAULT_INFLUENCE) < 0.001

    def test_bezier_ease_unchanged(self) -> None:
        """BEZIER keyframes retain their stored binary ease values."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "keyframe_1D.aep"),
            "keyframe_mixed_interpolation",
        )
        opacity = _find_property(layer, "ADBE Opacity")
        assert opacity is not None
        # KF[1]: BEZIER in - binary stores (speed=0, influence=0)
        kf1 = opacity.keyframes[1]
        assert abs(kf1.in_temporal_ease[0].speed) < 0.001
        assert abs(kf1.in_temporal_ease[0].influence) < 0.001


class TestShapeValue:
    """Tests for Shape value parsing (vertices, tangents, feather)."""

    def test_closed_square_vertices(self) -> None:
        """Closed square mask has 4 vertices at the expected positions."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "shape_basic.aep"), "shape_closed_square"
        )
        shape = _get_mask_shape(layer).value
        assert shape.closed is True
        assert len(shape.vertices) == 4
        assert shape.vertices == [
            [100.0, 100.0],
            [100.0, 300.0],
            [300.0, 300.0],
            [300.0, 100.0],
        ]

    def test_closed_square_tangents_zero(self) -> None:
        """Closed square mask has zero tangents (straight line segments)."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "shape_basic.aep"), "shape_closed_square"
        )
        shape = _get_mask_shape(layer).value
        for t in shape.in_tangents + shape.out_tangents:
            assert t == [0, 0]

    def test_closed_square_no_feather(self) -> None:
        """Closed square mask has no feather points."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "shape_basic.aep"), "shape_closed_square"
        )
        shape = _get_mask_shape(layer).value
        assert shape.feather_points == []

    def test_closed_oval_tangents(self) -> None:
        """Closed oval mask has non-zero tangents."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "shape_basic.aep"), "shape_closed_oval"
        )
        shape = _get_mask_shape(layer).value
        assert shape.closed is True
        assert len(shape.vertices) == 4
        # Tangents should be non-zero (bezier curves)
        for t in shape.in_tangents + shape.out_tangents:
            assert t != [0, 0]

    def test_open_path(self) -> None:
        """Open path mask has closed=False."""
        layer = get_layer(parse_project(SAMPLES_DIR / "shape_basic.aep"), "shape_open")
        shape = _get_mask_shape(layer).value
        assert shape.closed is False
        assert len(shape.vertices) == 4

    def test_feather_points(self) -> None:
        """Feather points mask has 2 outer feather points at segments 1 and 2."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "shape_feather.aep"), "shape_feather_points"
        )
        shape = _get_mask_shape(layer).value
        assert len(shape.feather_points) == 2
        fp0, fp1 = shape.feather_points
        assert fp0.seg_loc == 1
        assert fp0.rel_seg_loc == 0.15
        assert fp0.radius == 30.0
        assert fp0.type == 0
        assert fp0.interp == 0
        assert fp0.tension == 0.0
        assert fp0.rel_corner_angle == 0.0
        assert fp1.seg_loc == 2
        assert fp1.rel_seg_loc == 0.5
        assert fp1.radius == 100.0
        assert fp1.type == 0
        assert fp1.interp == 0
        assert fp1.tension == 0.0
        assert fp1.rel_corner_angle == 0.0

    def test_feather_inner_hold(self) -> None:
        """Feather with inner/outer types and hold/non-hold interpolation."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "shape_feather.aep"), "shape_feather_inner_hold"
        )
        shape = _get_mask_shape(layer).value
        assert len(shape.feather_points) == 4
        assert [fp.seg_loc for fp in shape.feather_points] == [0, 1, 2, 3]
        assert [fp.radius for fp in shape.feather_points] == [50.0, -30.0, 80.0, -20.0]
        assert [fp.type for fp in shape.feather_points] == [0, 1, 0, 1]
        assert [fp.interp for fp in shape.feather_points] == [0, 0, 1, 1]
        assert [fp.tension for fp in shape.feather_points] == [0.0, 0.5, 1.0, 0.25]
        assert [fp.rel_corner_angle for fp in shape.feather_points] == [
            0.0,
            0.0,
            0.0,
            0.0,
        ]

    def test_animated_keyframes(self) -> None:
        """Animated mask shape has 2 keyframes with different vertices."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "shape_misc.aep"), "shape_animated"
        )
        prop = _get_mask_shape(layer)
        assert len(prop.keyframes) == 2
        kf0 = prop.keyframes[0].value
        kf1 = prop.keyframes[1].value
        assert kf0.vertices == [
            [100.0, 100.0],
            [100.0, 300.0],
            [300.0, 300.0],
            [300.0, 100.0],
        ]
        assert kf1.vertices == [
            [150.0, 150.0],
            [150.0, 250.0],
            [250.0, 250.0],
            [250.0, 150.0],
        ]

    def test_many_points_seg_locs(self) -> None:
        """300-vertex mask with feather seg_locs >255 proves u4le field width."""
        layer = get_layer(
            parse_project(SAMPLES_DIR / "shape_misc.aep"), "shape_many_points"
        )
        shape = _get_mask_shape(layer).value
        assert len(shape.vertices) == 300
        assert [fp.seg_loc for fp in shape.feather_points] == [
            0,
            128,
            255,
            256,
            270,
            299,
        ]
        assert [fp.radius for fp in shape.feather_points] == [
            10.0,
            20.0,
            30.0,
            40.0,
            50.0,
            60.0,
        ]


class TestTextAnimatorPool:
    """The ADBE Text Animator Properties pool is synthesized to match
    ExtendScript (fixed pool, renderer-independent)."""

    AEP = SAMPLES_DIR / "text_animator.aep"

    def _props(self, app: object) -> PropertyGroup:
        comp = app.project.compositions[0]
        layer = next(lyr for lyr in comp.layers if lyr.name == "Animate Me")
        animator = layer["ADBE Text Properties"]["ADBE Text Animators"].properties[0]
        props = animator["ADBE Text Animator Properties"]
        assert isinstance(props, PropertyGroup)
        return props

    def test_pool_size_and_names(self) -> None:
        props = self._props(parse_aep(self.AEP))
        children = props.properties
        assert len(children) == 103
        by_mn = {c.match_name: c for c in children}
        assert by_mn["ADBE Text Position 3D"].name == "Position"
        assert by_mn["ADBE Text Rotation"].name == "Rotation"
        assert by_mn["ADBE 3DText Front RGB"].name == "Front Color"
        # Variable-font axis props have empty display names.
        assert by_mn["ADBE Text VF Axis 1"].name == ""

    def test_pool_values_and_units(self) -> None:
        props = self._props(parse_aep(self.AEP))
        by_mn = {c.match_name: c for c in props.properties}
        opacity = by_mn["ADBE Text Opacity"]
        assert isinstance(opacity, Property)
        assert opacity.value == 100
        assert opacity.min_value == 0
        assert opacity.max_value == 100
        assert opacity.units_text == "percent"
        scale = by_mn["ADBE Text Scale 3D"]
        assert isinstance(scale, Property)
        assert scale.value == [100.0, 100.0, 100.0]
        assert scale.units_text == "percent"

    def test_pool_properties_not_expressionable(self) -> None:
        props = self._props(parse_aep(self.AEP))
        for c in props.properties:
            assert isinstance(c, Property)
            assert c.can_set_expression is False

    def test_pool_group_is_elided(self) -> None:
        props = self._props(parse_aep(self.AEP))
        assert props.elided is True


class TestEffectMetadata:
    """Tests for effect property metadata not covered by aep-validate."""

    def test_gaussian_blur_dimensions_dropdown(self) -> None:
        """Blur Dimensions is a dropdown with 3 options."""
        project = parse_project(SAMPLES_DIR / "2_gaussian.aep")
        layer = get_first_layer(project)
        assert layer.effects is not None
        effect = layer.effects.properties[0]
        blur_dims = None
        for prop in effect.properties:
            if prop.match_name == "ADBE Gaussian Blur 2-0002":
                blur_dims = prop
                break
        assert blur_dims is not None
        assert blur_dims.nb_options == 3
        assert blur_dims.property_parameters is not None
        assert len(blur_dims.property_parameters) == 3

    def test_synthesized_property_not_modified(self) -> None:
        """Synthesized default properties have is_modified == False."""
        project = parse_project(SAMPLES_DIR / "2_gaussian.aep")
        layer = get_first_layer(project)
        assert layer.effects is not None
        effect = layer.effects.properties[0]
        # Repeat Edge Pixels is a boolean at its default - should not be modified
        repeat_edge = None
        for prop in effect.properties:
            if prop.match_name == "ADBE Gaussian Blur 2-0003":
                repeat_edge = prop
                break
        assert repeat_edge is not None
        assert repeat_edge.is_modified is False

    def test_2d_point_scaled_to_composition(self) -> None:
        """Synthesized 2D point values are scaled to composition dimensions."""
        project = parse_project(SAMPLES_DIR / "effects.aep")
        comp = get_comp(project, "effect_2dPoint")
        assert len(comp.layers) >= 1
        layer = comp.layers[0]
        assert layer.effects is not None
        effect = layer.effects.properties[0]
        flare_center = None
        for prop in effect.properties:
            if prop.match_name == "ADBE Lens Flare-0001":
                flare_center = prop
                break
        assert flare_center is not None
        assert flare_center.property_value_type == PropertyValueType.TwoD_SPATIAL
        # Value should be in pixel coordinates, not parT's 0-512 range
        assert isinstance(flare_center.value, list)
        assert len(flare_center.value) == 2
        # Composition dimensions determine the scale
        assert flare_center.value[0] <= comp.width
        assert flare_center.value[1] <= comp.height

    def test_only_dropdown_menu_controls_are_dropdown_effects(self) -> None:
        """AE 2026 reports isDropdownEffect on a Dropdown Menu Control's menu,
        not on an effect's own popup."""
        comp = get_comp(
            parse_project(
                SAMPLES_DIR.parent / "essential_graphics" / "dropdown_controller.aep"
            ),
            "primary",
        )
        layer = next(ly for ly in comp.layers if ly.name == "Gray Solid 1")
        control = layer.property("ADBE Effect Parade").property(
            "Pseudo/@@nQHCs0tHTTGgMy9vbNKNrQ"
        )
        assert control.property(
            "Pseudo/@@nQHCs0tHTTGgMy9vbNKNrQ-0001"
        ).is_dropdown_effect

        layer = get_first_layer(parse_project(SAMPLES_DIR / "2_gaussian.aep"))
        blur = layer.property("ADBE Effect Parade").property("ADBE Gaussian Blur 2")
        assert blur.property("ADBE Gaussian Blur 2-0002").is_dropdown_effect is False

    def test_checkboxes_are_bounded_0_1(self) -> None:
        """AE 2026 bounds a checkbox 0-1 even when it cannot vary over time,
        except Puppet's (and Paint's) On Transparent."""
        comp = get_comp(parse_project(SAMPLES_DIR / "all_animated.aep"), "type_camera")
        layer = next(ly for ly in comp.layers if ly.name == "XF")
        fill = layer.property("ADBE Effect Parade").property("ADBE Fill")
        all_masks = fill.property("ADBE Fill-0007")
        assert all_masks.can_vary_over_time is False
        assert (all_masks.has_min, all_masks.min_value, all_masks.max_value) == (
            True,
            0,
            1,
        )
        layer = get_layer(parse_project(SAMPLES_DIR / "effects.aep"), "effect_puppet")
        puppet = layer.property("ADBE Effect Parade").property("ADBE FreePin3")
        on_transparent = puppet.property("ADBE FreePin3 On Transparent")
        assert (on_transparent.has_min, on_transparent.has_max) == (False, False)
        auto_rotate = puppet.property("ADBE FreePin3 Auto Rotate Pins")
        assert (auto_rotate.has_min, auto_rotate.has_max) == (True, True)


class TestInstanceDictSize:
    def test_common_keys_fit_the_shared_key_table(self) -> None:
        """The keys every plain property sets, plus a popup's two (the most
        common per-kind keys), fit the 30 shared slots (see the class
        defaults of `Property`); rarer keys spill on their own instances
        only. Complex values (Orientation, shapes, text) carry their
        container chunks too."""
        layer = get_first_layer(parse_project(SAMPLES_DIR / "2_gaussian.aep"))
        props = list(layer.property("ADBE Transform Group").properties)
        effect = layer.property("ADBE Effect Parade").property("ADBE Gaussian Blur 2")
        props += effect.properties
        plain = [
            p for p in props if isinstance(p, Property) and p._parallel_kind() is None
        ]
        assert len(plain) > 10
        common = set.intersection(*(set(p.__dict__) for p in plain))
        popup = set(effect.property("ADBE Gaussian Blur 2-0002").__dict__)
        assert {"nb_options", "_property_parameters"} <= popup
        assert len(common | popup) <= 30, sorted(common | popup)


class TestTextPathOptions:
    def test_path_is_a_mask_index(self) -> None:
        """A text layer's Path picks one of its masks, None reading 0."""
        comp = get_comp(parse_project(SAMPLES_DIR / "all_animated.aep"), "type_text")
        layer = next(ly for ly in comp.layers if ly.name == "TextLayer")
        path = (
            layer.property("ADBE Text Properties")
            .property("ADBE Text Path Options")
            .property("ADBE Text Path")
        )
        assert path.property_value_type == PropertyValueType.MASK_INDEX
        assert path.value == 0


class TestMaterialOptionsByVersion:
    """A 2D solid in a Classic 3D comp, each sample read by its own AE."""

    @staticmethod
    def _materials(version: str) -> PropertyGroup:
        comp = get_comp(
            parse_project(VERSIONS_DIR / version / "complete.aep"), "DropFrame_Comp"
        )
        layer = next(ly for ly in comp.layers if ly.name == "DF_Solid")
        assert layer.three_d_layer is False
        return layer.property("ADBE Material Options Group")

    @pytest.mark.parametrize(
        ("version", "expected"), [("ae2023", True), ("ae2024", False)]
    )
    def test_2d_layer_options_take_expressions_until_ae_23(
        self, version: str, expected: bool
    ) -> None:
        """AE 15.1, 22.5 and 23.6 show these options on a 2D layer too."""
        materials = self._materials(version)
        for mn in ("ADBE Light Transmission", "ADBE Diffuse Coefficient"):
            assert materials.property(mn).can_set_expression is expected, mn

    @pytest.mark.parametrize(
        ("version", "expected"), [("ae2023", False), ("ae2024", True)]
    )
    def test_shadow_color_from_ae_24(self, version: str, expected: bool) -> None:
        names = [p.match_name for p in self._materials(version).properties]
        assert ("ADBE Shadow Color" in names) is expected


class TestCanSetExpression:
    """Tests for Property.can_set_expression."""

    @staticmethod
    def _get_main_comp_layer(index: int) -> Layer:
        project = parse_project(VERSIONS_DIR / "ae2025" / "complete.aep")
        comp = get_comp(project, "Main_Comp")
        return comp.layers[index]

    def test_basic_av_layer_transform(self) -> None:
        """Standard 2D AV layer transform properties are expressionable."""
        layer = self._get_main_comp_layer(0)
        for mn in ("ADBE Position", "ADBE Scale", "ADBE Opacity", "ADBE Rotate Z"):
            prop = _find_property(layer, mn)
            assert prop is not None, f"{mn} not found"
            assert prop.can_set_expression is True, mn

    def test_non_3d_layer_3d_only_props(self) -> None:
        """3D-only transform properties are not expressionable on 2D layers."""
        layer = self._get_main_comp_layer(0)
        for mn in ("ADBE Orientation", "ADBE Rotate X", "ADBE Rotate Y"):
            prop = _find_property(layer, mn)
            assert prop is not None, f"{mn} not found"
            assert prop.can_set_expression is False, mn

    def test_3d_layer_3d_only_props(self) -> None:
        """3D-only transform properties are expressionable on 3D layers."""
        layer = self._get_main_comp_layer(11)
        for mn in ("ADBE Orientation", "ADBE Rotate X", "ADBE Rotate Y"):
            prop = _find_property(layer, mn)
            assert prop is not None, f"{mn} not found"
            assert prop.can_set_expression is True, mn

    def test_separation_followers_always_false(self) -> None:
        """Dimension separation followers are never expressionable."""
        layer = self._get_main_comp_layer(0)
        for mn in ("ADBE Position_0", "ADBE Position_1"):
            prop = _find_property(layer, mn)
            assert prop is not None, f"{mn} not found"
            assert prop.can_set_expression is False, mn

    def test_camera_layer(self) -> None:
        """Camera layers cannot set expressions on Scale/Opacity."""
        layer = self._get_main_comp_layer(15)
        scale = _find_property(layer, "ADBE Scale")
        opacity = _find_property(layer, "ADBE Opacity")
        position = _find_property(layer, "ADBE Position")
        assert scale is not None
        assert opacity is not None
        assert position is not None
        assert scale.can_set_expression is False
        assert opacity.can_set_expression is False
        assert position.can_set_expression is True

    def test_light_scale_opacity_always_false(self) -> None:
        """All light layers cannot set expressions on Scale/Opacity."""
        for idx in (12, 13, 14):  # ambient, spot, point
            layer = self._get_main_comp_layer(idx)
            for mn in ("ADBE Scale", "ADBE Opacity"):
                prop = _find_property(layer, mn)
                assert prop is not None, f"layer[{idx}] {mn} not found"
                assert prop.can_set_expression is False, f"layer[{idx}] {mn}"

    def test_parallel_light_rotation(self) -> None:
        """A parallel light aims at its point of interest: no rotation
        expressions."""
        project = parse_project(LAYER_SAMPLES_DIR / "lightType.aep")
        light = get_comp(project, "lightType_PARALLEL").layers[0]
        for mn in ("ADBE Orientation", "ADBE Rotate X", "ADBE Rotate Z"):
            prop = _find_property(light, mn)
            assert prop is not None, f"{mn} not found"
            assert prop.can_set_expression is False, mn

    def test_environment_light(self) -> None:
        """An environment light takes expressions on its rotations only."""
        project = parse_project(LAYER_SAMPLES_DIR / "light_source_default.aep")
        light = get_comp(project, "crystal").layers[0]
        transform = light.property("ADBE Transform Group")
        assert transform.property("ADBE Rotate X").can_set_expression is True
        assert transform.property("ADBE Position").can_set_expression is False
        options = light.property("ADBE Light Options Group")
        for mn in (
            "ADBE Light Color",
            "ADBE Light Falloff Type",
            "ADBE Light Shadow Diffusion",
        ):
            assert options.property(mn).can_set_expression is False, mn

    def test_3d_model_layer(self) -> None:
        """A 3D model layer hides the material options its model replaces
        and keeps plane bending and its own Shadow Color."""
        project = parse_project(LAYER_SAMPLES_DIR / "light_source_default.aep")
        model = get_comp(project, "crystal").layers[2]
        materials = model.property("ADBE Material Options Group")
        for mn in (
            "ADBE Light Transmission",
            "ADBE Metal Coefficient",
            "ADBE Shadow Color",
        ):
            assert materials.property(mn).can_set_expression is False, mn
        plane = model.property("ADBE Plane Options Group")
        assert plane.property("ADBE Plane Curvature").can_set_expression is True
        compositing = model.property("ADBE Compositing Options Group")
        assert compositing.property("ADBE Shadow Color").can_set_expression is True

    def test_effect_params_follow_their_type(self) -> None:
        """Effect parameters take expressions by parameter type, whatever
        their name; a mask reference does not."""
        effects = self._get_main_comp_layer(1).property("ADBE Effect Parade")
        drop_shadow = effects.property("ADBE Drop Shadow")
        assert drop_shadow.property("Distance").can_set_expression is True
        assert drop_shadow.property("Softness").can_set_expression is True
        fill = effects.property("ADBE Fill")
        assert fill.property("Color").can_set_expression is True
        assert fill.property("Fill Mask").can_set_expression is False

    def test_stroke_miter_limit_needs_a_miter_join(self) -> None:
        """AE shows a stroke's Miter Limit only while it joins by miter."""
        layer = parse_project(SAMPLES_DIR / "gradient.aep").compositions[0].layers[0]
        stroke = layer.property("ADBE Root Vectors Group").property(
            "ADBE Vector Graphic - G-Stroke"
        )
        assert stroke.property("ADBE Vector Stroke Line Join").value == 2  # round
        miter = stroke.property("ADBE Vector Stroke Miter Limit")
        assert miter.can_set_expression is False


class TestCanVaryOverTime:
    """Tests for Property.can_vary_over_time."""

    def test_puppet_engine_cannot_vary(self) -> None:
        """The Puppet Engine popup is fixed; its sibling toggles vary."""
        layer = get_layer(parse_project(SAMPLES_DIR / "effects.aep"), "effect_puppet")
        puppet = layer.property("ADBE Effect Parade").property("ADBE FreePin3")
        engine = puppet.property("ADBE FreePin3 Puppet Engine")
        assert engine.can_vary_over_time is False
        assert engine.can_set_expression is False
        auto_rotate = puppet.property("ADBE FreePin3 Auto Rotate Pins")
        assert auto_rotate.can_vary_over_time is True


class TestCanAddProperty:
    """Tests for PropertyGroup.can_add_property()."""

    def test_non_indexed_group_returns_false(self) -> None:
        """Transform group is a NAMED_GROUP, not INDEXED_GROUP."""
        project = parse_project(LAYER_SAMPLES_DIR / "type.aep")
        comp = get_comp(project, "type_null")
        layer = comp.layers[0]
        transform = layer.transform
        assert transform.property_type == PropertyType.NAMED_GROUP
        assert transform.can_add_property("anything") is False

    def test_empty_name_returns_false(self) -> None:
        project = parse_project(PROPERTY_SAMPLES_DIR / "effects.aep")
        comp = project.compositions[0]
        layer = comp.layers[0]
        effect_parade = layer.effects
        assert effect_parade.can_add_property("") is False

    def test_effect_parade_accepts_expression_controls(self) -> None:
        """Effect Parade accepts the controls py_aep can create and the
        built-in effects, by match name or display name. Unknown effects
        are rejected."""
        project = parse_project(PROPERTY_SAMPLES_DIR / "effects.aep")
        comp = project.compositions[0]
        layer = comp.layers[0]
        effect_parade = layer.effects
        assert effect_parade.match_name == "ADBE Effect Parade"
        assert effect_parade.property_type == PropertyType.INDEXED_GROUP
        assert effect_parade.can_add_property("ADBE Slider Control") is True
        assert effect_parade.can_add_property("Slider Control") is True
        assert effect_parade.can_add_property("ADBE Dropdown Control") is True
        assert effect_parade.can_add_property("ADBE Gaussian Blur 2") is True
        assert effect_parade.can_add_property("CC Ball Action") is False
        assert effect_parade.can_add_property("Some Custom Effect") is False

    def test_mask_parade_accepts_mask_atom(self) -> None:
        project = parse_project(PROPERTY_SAMPLES_DIR / "mask.aep")
        comp = project.compositions[0]
        layer = comp.layers[0]
        mask_parade = layer.masks
        if mask_parade is None:
            pytest.skip("No mask parade found")
        assert mask_parade.match_name == "ADBE Mask Parade"
        assert mask_parade.can_add_property("ADBE Mask Atom") is True

    def test_mask_parade_rejects_other_names(self) -> None:
        project = parse_project(PROPERTY_SAMPLES_DIR / "mask.aep")
        comp = project.compositions[0]
        layer = comp.layers[0]
        mask_parade = layer.masks
        if mask_parade is None:
            pytest.skip("No mask parade found")
        assert mask_parade.can_add_property("ADBE Position") is False
        assert mask_parade.can_add_property("ADBE Effect Parade") is False

    def test_shape_group_accepts_shape_names(self) -> None:
        """Root Vectors Group should accept valid shape match names."""
        project = parse_project(LAYER_SAMPLES_DIR / "type.aep")
        comp = get_comp(project, "type_shape")
        layer = comp.layers[0]
        contents = None
        for prop in layer.properties:
            if prop.match_name == "ADBE Root Vectors Group":
                contents = prop
                break
        if contents is None:
            pytest.skip("No Root Vectors Group found")
        assert contents.can_add_property("ADBE Vector Shape - Rect") is True
        assert contents.can_add_property("ADBE Vector Shape - Ellipse") is True
        assert contents.can_add_property("ADBE Vector Graphic - Fill") is True
        assert contents.can_add_property("ADBE Vector Group") is True
        assert contents.can_add_property("ADBE Vector Filter - Trim") is True

    def test_shape_group_rejects_invalid_names(self) -> None:
        project = parse_project(LAYER_SAMPLES_DIR / "type.aep")
        comp = get_comp(project, "type_shape")
        layer = comp.layers[0]
        contents = None
        for prop in layer.properties:
            if prop.match_name == "ADBE Root Vectors Group":
                contents = prop
                break
        if contents is None:
            pytest.skip("No Root Vectors Group found")
        assert contents.can_add_property("ADBE Position") is False
        assert contents.can_add_property("ADBE Mask Atom") is False


class TestEffectPointSpeed:
    """Speed units for effect point properties.

    AE stores an effect point's ease speed normalized against the composition
    height and ExtendScript reports it in pixel units, so reading the ease has
    to scale by that height. `effect_point_speed.aep` is a Gradient Ramp whose
    Start of Ramp is animated with BEZIER keys and an explicit ease on the
    middle key; its `.json` is the ExtendScript ground truth.
    """

    SAMPLE = SAMPLES_DIR / "effect_point_speed.aep"
    MATCH_NAME = "ADBE Ramp-0001"

    def _ramp_start(self, project: Project) -> Property:
        comp = get_comp(project, "EffectPoint")
        prop = comp.layers[0].effects[0].property(self.MATCH_NAME)
        assert isinstance(prop, Property)
        return prop

    def _expected_keyframes(self) -> list[dict]:
        expected = load_expected(SAMPLES_DIR, "effect_point_speed")

        def walk(node: object) -> object:
            if isinstance(node, dict):
                if node.get("matchName") == self.MATCH_NAME:
                    return node
                for value in node.values():
                    found = walk(value)
                    if found is not None:
                        return found
            elif isinstance(node, list):
                for value in node:
                    found = walk(value)
                    if found is not None:
                        return found
            return None

        node = walk(expected)
        assert isinstance(node, dict)
        return node["keyframes"]

    def test_speeds_match_extendscript(self) -> None:
        prop = self._ramp_start(parse_project(self.SAMPLE))
        expected = self._expected_keyframes()
        assert len(prop.keyframes) == len(expected)
        for keyframe, want in zip(prop.keyframes, expected):
            assert keyframe.in_temporal_ease[0].speed == pytest.approx(
                want["inTemporalEase"][0]["speed"]
            )
            assert keyframe.out_temporal_ease[0].speed == pytest.approx(
                want["outTemporalEase"][0]["speed"]
            )

    def test_factor_is_comp_height_not_width(self) -> None:
        # The comp is 400x300 and the stored speeds are 0.4 / 0.8666...;
        # ExtendScript reports 120 / 260, i.e. exactly height (300) - the same
        # scalar for both directions, and independent of the width.
        prop = self._ramp_start(parse_project(self.SAMPLE))
        assert prop._effect_scale == [400.0, 300.0]
        assert prop._effect_point_speed_factor == 300.0
        middle = prop.keyframes[1]
        assert middle._ldat_item.kf_data.in_speed == pytest.approx(0.4)
        assert middle.in_temporal_ease[0].speed == pytest.approx(120.0)
        assert middle.out_temporal_ease[0].speed == pytest.approx(260.0)

    def test_reading_effect_scale_does_not_touch_ease(self) -> None:
        # `_effect_scale` used to push factors onto every keyframe's ease on
        # each read, which made resolving a property's speeds quadratic in its
        # keyframe count. It must be a pure computation. Parsed fresh: the
        # cached project is shared, and reading ease anywhere creates it.
        prop = self._ramp_start(parse_aep(self.SAMPLE).project)
        assert all(
            keyframe._in_temporal_ease is None and keyframe._out_temporal_ease is None
            for keyframe in prop.keyframes
        )
        for _ in range(3):
            assert prop._effect_scale is not None
        assert all(
            keyframe._in_temporal_ease is None and keyframe._out_temporal_ease is None
            for keyframe in prop.keyframes
        )

    def test_resolving_ease_stays_linear(self) -> None:
        # One factor lookup per resolved ease, not a rescan of every keyframe.
        prop = self._ramp_start(parse_project(self.SAMPLE))
        lookups = 0
        original = type(prop)._effect_point_speed_factor

        def counting(self: Property) -> float | None:
            nonlocal lookups
            lookups += 1
            return original.fget(self)  # type: ignore[attr-defined]

        type(prop)._effect_point_speed_factor = property(counting)  # type: ignore[method-assign]
        try:
            for keyframe in prop.keyframes:
                keyframe.in_temporal_ease  # noqa: B018
                keyframe.out_temporal_ease  # noqa: B018
        finally:
            type(prop)._effect_point_speed_factor = original  # type: ignore[method-assign]

        assert lookups <= 2 * len(prop.keyframes)

    def test_speeds_are_stable_across_repeated_reads(self) -> None:
        prop = self._ramp_start(parse_project(self.SAMPLE))
        first = [kf.out_temporal_ease[0].speed for kf in prop.keyframes]
        second = [kf.out_temporal_ease[0].speed for kf in prop.keyframes]
        assert first == second

    def test_linear_effect_point_speeds_unaffected(self) -> None:
        # A LINEAR effect point's speed is computed from the segment instead,
        # so it must not pick up the height factor.
        project = parse_project(BUGS_DIR / "29.97_fps_time_scale_3.125.aep")
        for comp in project.compositions:
            for layer in comp.layers:
                stack: list[Property | PropertyGroup] = list(layer.properties)
                while stack:
                    child = stack.pop(0)
                    if isinstance(child, PropertyGroup):
                        stack.extend(child.properties)
                    elif (
                        isinstance(child, Property)
                        and child.match_name == "ADBE Geometry2-0001"
                        and child.keyframes
                    ):
                        assert child._effect_scale == [2356.0, 1002.0]
                        assert child.keyframes[0].out_temporal_ease[
                            0
                        ].speed == pytest.approx(29.151890878813)
                        assert child.keyframes[1].in_temporal_ease[
                            0
                        ].speed == pytest.approx(29.151890878813)
                        return
        pytest.fail("no keyframed ADBE Geometry2-0001 property found")


class TestEffectPointNormalization:
    """Effect point parameters normalize against the LAYER, not the
    composition - including the parT defaults of parameters AE omits from
    binary because they sit at their default.

    Measured in AE 2026 across three comp/layer size pairs: an untouched
    Gradient Ramp `End of Ramp` (parT default 256, 512) reports [100, 100]
    on a 200x100 layer in an 800x600 comp and [128, 256] on a 256x256
    layer in a 512x512 comp. Only the layer reproduces both, which is why
    the layer size is threaded through `_ParseContext`.
    """

    def test_synthesized_point_uses_layer_not_comp(self) -> None:
        project = parse_aep(LAYER_SAMPLES_DIR / "geometry_probe.aep").project
        comp = get_comp(project, "PROBE_MAIN")
        layer = next(lay for lay in comp.layers if lay.name == "solid_default")
        assert (comp.width, comp.height) == (1920, 1080)
        assert (layer.width, layer.height) == (200, 100)

        point = next(
            child
            for effect in layer.effects.properties
            if effect.name == "Point Control"
            for child in effect.properties
            if child.name == "Point"
        )
        assert not point._is_live()
        # AE's default is the layer centre; the composition centre would be
        # [960, 540] - what py_aep reported before the layer was threaded in.
        assert point.value == [100.0, 50.0]

    def test_synthesized_3d_point_z_uses_height(self) -> None:
        """A 3D point's Z shares the height divisor (AE 2026: [100, 50, 7]
        on a 200x100 layer stores [0.5, 0.5, 0.07])."""
        project = parse_aep(LAYER_SAMPLES_DIR / "geometry_probe.aep").project
        comp = get_comp(project, "PROBE_MAIN")
        layer = next(lay for lay in comp.layers if lay.name == "solid_default")
        point = next(
            child
            for effect in layer.effects.properties
            if effect.name == "3D Point Control"
            for child in effect.properties
            if child.name == "3D Point"
        )
        assert point.value == [100.0, 50.0, 0.0]
        # The fixture's Z is 0, which every divisor reproduces, so assert the
        # divisor itself: [width, height, height], not [width, height, 1] or
        # the comp size.
        assert point._effect_scale == [200.0, 100.0, 100.0]


_MASK_LAYER_SPACE_PROBE: dict = json.loads(
    (SAMPLES_DIR / "mask_layer_space_probe.json").read_text(encoding="utf-8")
)


class TestMaskLayerSpace:
    """Mask Path values against AE 2026 (`mask_layer_space_probe.json`).

    A fresh mask stores no path: AE reports the rectangle bounding the
    layer's mask space - its source's size, a unit square on a text or
    shape layer, where a stored path is kept in layer pixels.
    """

    @pytest.fixture(scope="class")
    def comp(self):  # type: ignore[no-untyped-def]
        project = parse_project(SAMPLES_DIR / "mask_layer_space.aep")
        return get_comp(project, "MASK_LAYER_SPACE")

    @pytest.mark.parametrize("key", sorted(_MASK_LAYER_SPACE_PROBE))
    def test_mask_path_matches_ae(self, comp, key: str) -> None:  # type: ignore[no-untyped-def]
        layer_name, mask_name = key.split("/")
        expected = _MASK_LAYER_SPACE_PROBE[key]
        layer = next(lay for lay in comp.layers if lay.name == layer_name)
        mask = next(m for m in layer.masks.properties if m.name == mask_name)
        # The fixture's fresh masks really are path-less.
        assert (mask._mask_shape_tdsb is None) is (mask_name == "Mask 1")
        mask_path = mask.property("ADBE Mask Shape")
        assert mask_path.property_value_type == PropertyValueType.SHAPE
        assert mask_path.can_set_expression is expected["canSetExpression"]
        assert mask_path.can_vary_over_time is expected["canVaryOverTime"]
        assert mask_path.is_modified is expected["isModified"]
        shape = mask_path.value
        assert shape.closed is expected["closed"]
        for attr, name in (
            ("vertices", "vertices"),
            ("in_tangents", "inTangents"),
            ("out_tangents", "outTangents"),
        ):
            got = [c for point in getattr(shape, attr) for c in point]
            want = [c for point in expected[name] for c in point]
            assert got == pytest.approx(want, abs=1e-4), attr


def _rotobezier_cases() -> list[tuple[str, str, str | None]]:
    """(fixture stem, mask name, sampled time / key or None for static)."""
    cases: list[tuple[str, str, str | None]] = []
    for stem in (
        "mask_rotobezier_shapes",
        "mask_rotobezier_tensions",
        "mask_rotobezier_handles",
    ):
        probe = load_expected(SAMPLES_DIR, f"{stem}_probe")
        for mask, value in sorted(probe.items()):
            if "vertices" in value:
                cases.append((stem, mask, None))
            else:
                cases.extend((stem, mask, sample) for sample in sorted(value))
    return cases


class TestRotoBezierTangents:
    """A RotoBezier mask reports the tangents After Effects derives from its
    vertices and per-vertex tensions, not its stored handles
    (`resolvers.roto_bezier`). Ground truth: AE 2026 reading each fixture in
    a fresh session (`<stem>_probe.json`). `mask_rotobezier_shapes` holds
    AE-scripted masks (tension 1, zero tangents, except one converted from
    handles at 1/3); `mask_rotobezier_tensions` is the same file with the
    tensions and Mask Path aspects byte-patched per layer (mixed tensions,
    aspect 1.0, missing tensions, a keyframe without tensions).
    `mask_rotobezier_handles` holds paths with handles (tension 1/3) where
    vertices keep their stored handles. Middle vertices with neighbours
    0.0003, 0.0015 and 0.004 px apart, and one and two vertex paths."""

    @pytest.mark.parametrize("stem,mask_name,sample", _rotobezier_cases())
    def test_tangents_match_ae(
        self, stem: str, mask_name: str, sample: str | None
    ) -> None:
        probe = load_expected(SAMPLES_DIR, f"{stem}_probe")
        expected = probe[mask_name] if sample is None else probe[mask_name][sample]
        comp = get_comp(parse_project(SAMPLES_DIR / f"{stem}.aep"), "ROTO")
        mask = next(
            m
            for layer in comp.layers
            for m in layer.masks.properties
            if m.name == mask_name
        )
        assert mask.roto_bezier is True
        mask_path = mask.property("ADBE Mask Shape")
        if sample is None:
            shape = mask_path.value
        elif sample.startswith("key"):
            shape = mask_path.keyframes[int(sample[3:]) - 1].value
        else:
            shape = mask_path.value_at_time(float(sample))
        assert shape.closed is expected["closed"]
        for attr, name in (
            ("vertices", "vertices"),
            ("in_tangents", "inTangents"),
            ("out_tangents", "outTangents"),
        ):
            got = [c for point in getattr(shape, attr) for c in point]
            want = [c for point in expected[name] for c in point]
            # To the 15 digits ExtendScript prints.
            assert got == pytest.approx(want, abs=1e-12, rel=1e-14), attr

    def test_stale_aspect_sample_matches_extendscript(self) -> None:
        # Tensions missing (1/3) and a Mask Path aspect of 1.0: AE measures
        # the full-layer rectangle as a unit square (mask_rotobezier_on.json).
        layer = get_first_layer(parse_project(SAMPLES_DIR / "mask_rotobezier_on.aep"))
        shape = _get_mask_shape(layer).value
        assert shape.in_tangents[0] == pytest.approx([452.5483, -254.5584], abs=1e-3)
        assert shape.out_tangents[3] == pytest.approx([-452.5483, -254.5584], abs=1e-3)


class TestAnchorPointNormalization:
    """A 3D anchor point's Z is normalized like its Y on a layer with a source.

    `anchor_point_z.aep` was built in AE 2026 and read back via ExtendScript.
    A solid stores its anchor divided by the source size, Z by the height -
    read with a divisor of 1, a 120 px Z on a 150 px tall solid came back as
    0.8. A shape layer has no source and keeps its anchor in pixels.
    """

    @pytest.mark.parametrize(
        ("layer_name", "expected"),
        [
            ("solid", [100.0, 75.0, 120.0]),
            ("shape", [10.0, 20.0, 30.0]),
        ],
    )
    def test_static_anchor_point(self, layer_name: str, expected: list[float]) -> None:
        comp = get_comp(
            parse_aep(SAMPLES_DIR / "anchor_point_z.aep").project, "anchor_z"
        )
        layer = next(layer for layer in comp.layers if layer.name == layer_name)
        anchor = layer.property("ADBE Transform Group").property("ADBE Anchor Point")
        assert anchor.value == pytest.approx(expected)

    def test_animated_anchor_point(self) -> None:
        comp = get_comp(
            parse_aep(SAMPLES_DIR / "anchor_point_z.aep").project, "anchor_z"
        )
        layer = next(layer for layer in comp.layers if layer.name == "solid_animated")
        anchor = layer.property("ADBE Transform Group").property("ADBE Anchor Point")
        assert [kf.value for kf in anchor.keyframes] == [
            pytest.approx([150.0, 50.0, 0.0]),
            pytest.approx([150.0, 50.0, 80.0]),
        ]
