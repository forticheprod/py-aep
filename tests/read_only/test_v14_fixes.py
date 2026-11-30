"""regressions: read-path findings of the v14 API fuzz campaign.

Every expectation here is what After Effects 2026 reports for the sample.
"""

from __future__ import annotations

from helpers import SAMPLES_DIR, parse_project

from py_aep.enums import (
    AlphaMode,
    ComposerEngine,
    ParagraphJustification,
    PropertyValueType,
)
from py_aep.models.properties.gradient import Gradient

PROPERTY_DIR = SAMPLES_DIR / "models" / "property"
TEXT_DIR = SAMPLES_DIR / "models" / "text"


def _find(project, match_name):
    for comp in project.compositions:
        for layer in comp.layers:
            for prop in layer._leaf_properties():
                if prop.match_name == match_name:
                    return prop
    raise LookupError(match_name)


class TestNoValueStreams:
    """A one-dimension stream with the no-value bit typed OneD and read
    whatever double its bytes held."""

    def test_puppet_outlines(self) -> None:
        prop = _find(
            parse_project(PROPERTY_DIR / "effects.aep"), "ADBE FreePin3 Outlines"
        )
        assert prop.property_value_type == PropertyValueType.NO_VALUE
        assert prop.value is None

    def test_stored_gradient_keeps_its_value(self) -> None:
        prop = _find(
            parse_project(PROPERTY_DIR / "gradient.aep"), "ADBE Vector Grad Colors"
        )
        assert prop.property_value_type == PropertyValueType.NO_VALUE
        assert isinstance(prop.value, Gradient)


def test_solid_without_alpha_reads_straight() -> None:
    project = parse_project(SAMPLES_DIR / "models" / "footage" / "solid_colors.aep")
    solids = [i for i in project.footages if not i.main_source.has_alpha]
    assert solids
    for item in solids:
        assert item.main_source.alpha_mode == AlphaMode.STRAIGHT


def test_composer_engine() -> None:
    comp = parse_project(TEXT_DIR / "engine_2018.aep").compositions[0]
    engines = {
        layer.name: layer.text.source_text.value.composer_engine
        for layer in comp.layers
    }
    assert engines == {
        "latin": ComposerEngine.LATIN_CJK_ENGINE,
        "sa_me": ComposerEngine.UNIVERSAL_TYPE_ENGINE,
    }


def test_mixed_paragraph_justification() -> None:
    layers = parse_project(TEXT_DIR / "text_ranges.aep").compositions[0].layers
    values = [layer.text.source_text.value.justification for layer in layers]
    assert values[4] == ParagraphJustification.MULTIPLE_JUSTIFICATIONS
    assert values[:4] == [ParagraphJustification.LEFT_JUSTIFY] * 4
