"""Tests for TextDocument and FontObject model parsing and roundtrip."""

from __future__ import annotations

from pathlib import Path

import pytest
from helpers import get_comp

from py_aep import parse as parse_aep
from py_aep.enums import (
    AutoKernType,
    BaselineDirection,
    BoxAutoFitPolicy,
    BoxFirstBaselineAlignment,
    BoxVerticalAlignment,
    DigitSet,
    LineJoinType,
    LineOrientation,
    ParagraphDirection,
    ParagraphJustification,
)

SAMPLES_DIR = Path(__file__).parent.parent.parent / "samples" / "models" / "layer"


def _get_text_document(aep_path: Path, comp_name: str | None = None):
    """Parse and return the first text document from an .aep file."""
    app = parse_aep(aep_path)
    if comp_name:
        comp = get_comp(app.project, comp_name)
    else:
        comp = app.project.compositions[0]
    text_layer = comp.text_layers[0]
    return app.project, text_layer.text.source_text.value


class TestRoundtripFontSize:
    """Roundtrip tests for TextDocument.font_size."""

    def test_modify_font_size(self, tmp_path: Path) -> None:
        project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")
        assert doc.font_size == 36.0

        doc.font_size = 72.0
        out = tmp_path / "modified.aep"
        project.save(out)

        _project2, doc2 = _get_text_document(out, "type_text")
        assert doc2.font_size == 72.0


class TestRoundtripFauxBold:
    """Roundtrip tests for TextDocument.faux_bold."""

    def test_enable_faux_bold(self, tmp_path: Path) -> None:
        project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")
        assert doc.faux_bold is False

        doc.faux_bold = True
        out = tmp_path / "modified.aep"
        project.save(out)

        _project2, doc2 = _get_text_document(out, "type_text")
        assert doc2.faux_bold is True


class TestRoundtripFillColor:
    """Roundtrip tests for TextDocument.fill_color."""

    def test_modify_fill_color(self, tmp_path: Path) -> None:
        project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")

        doc.fill_color = [1.0, 0.0, 0.0]
        out = tmp_path / "modified.aep"
        project.save(out)

        _project2, doc2 = _get_text_document(out, "type_text")
        assert doc2.fill_color is not None
        assert doc2.fill_color[0] == 1.0
        assert doc2.fill_color[1] == 0.0
        assert doc2.fill_color[2] == 0.0

    def test_reads_like_ae_before_and_after_save(self, tmp_path: Path) -> None:
        # AE 2026 stores 1/3, 2/3, 0.123456789 as .33333 .66667 .12346 and
        # reads them back as these float32 values, in the session and
        # after a reopen.
        expected = [0.3333300054073334, 0.6666699647903442, 0.12346000224351883]
        project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")
        doc.fill_color = [1 / 3, 2 / 3, 0.123456789]
        assert doc.fill_color == expected
        out = tmp_path / "modified.aep"
        project.save(out)
        _project2, doc2 = _get_text_document(out, "type_text")
        assert doc2.fill_color == expected


class TestRoundtripAutoLeading:
    """Auto leading is the float32 product AE reports."""

    def test_float32_product(self, tmp_path: Path) -> None:
        # AE 2026: 1296 px reads 1555.2000732421875, the double product
        # would give 1555.1999511718750 in float32.
        project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")
        assert doc.auto_leading
        doc.font_size = 1296.0
        assert doc.leading == 1555.2000732421875
        out = tmp_path / "modified.aep"
        project.save(out)
        _project2, doc2 = _get_text_document(out, "type_text")
        assert doc2.leading == 1555.2000732421875

    def test_huge_size_reads_infinite_leading(self) -> None:
        # Past the float32 range the product overflows rather than raising.
        _project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")
        doc.font_size = 1e39
        assert doc.leading == float("inf")


class TestRoundtripTextReals:
    """Text reals are rounded when set and read as float32, as in AE."""

    @pytest.mark.parametrize(
        ("attr", "value", "expected"),
        [
            ("font_size", 12.3456789, 12.345680236816406),
            ("font_size", 12.999995, 12.999990463256836),
            ("font_size", 36.000005, 36.0),
            ("baseline_shift", -0.000001, 0.0),
            ("stroke_width", 1.234565, 1.234570026397705),
            ("tsume", 0.6666666, 0.6666699647903442),
            ("leading", 14.141414, 14.141409873962402),
            ("first_line_indent", -3.141592653, -3.141590118408203),
            ("space_after", 0.999995, 0.9999899864196777),
        ],
    )
    def test_same_before_and_after_save(
        self, tmp_path: Path, attr: str, value: float, expected: float
    ) -> None:
        # AE 2026 reads these back, in the session and after a reopen.
        project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")
        setattr(doc, attr, value)
        assert getattr(doc, attr) == expected
        out = tmp_path / "modified.aep"
        project.save(out)
        _project2, doc2 = _get_text_document(out, "type_text")
        assert getattr(doc2, attr) == expected


class TestRoundtripText:
    """Roundtrip tests for TextDocument.text."""

    def test_modify_text(self, tmp_path: Path) -> None:
        project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")

        doc.text = "Modified"
        out = tmp_path / "modified.aep"
        project.save(out)

        _project2, doc2 = _get_text_document(out, "type_text")
        assert doc2.text == "Modified"


class TestRoundtripJustification:
    """Roundtrip tests for TextDocument.justification."""

    def test_modify_justification(self, tmp_path: Path) -> None:
        project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")
        assert doc.justification == ParagraphJustification.LEFT_JUSTIFY

        doc.justification = ParagraphJustification.CENTER_JUSTIFY
        out = tmp_path / "modified.aep"
        project.save(out)

        _project2, doc2 = _get_text_document(out, "type_text")
        assert doc2.justification == ParagraphJustification.CENTER_JUSTIFY


class TestRoundtripTracking:
    """Roundtrip tests for TextDocument.tracking."""

    def test_modify_tracking(self, tmp_path: Path) -> None:
        project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")

        doc.tracking = 50.0
        out = tmp_path / "modified.aep"
        project.save(out)

        _project2, doc2 = _get_text_document(out, "type_text")
        assert doc2.tracking == 50.0


class TestRoundtripWiredAttributes:
    """Set -> save -> reparse roundtrip for newly-wired attributes."""

    @pytest.mark.parametrize(
        ("attr", "value"),
        [
            ("tsume", 0.5),
            ("auto_leading", False),
            ("leading", 60.0),
            ("auto_kern_type", AutoKernType.OPTICAL_KERN),
            ("baseline_direction", BaselineDirection.BASELINE_VERTICAL_ROTATED),
            ("ligature", True),
            ("no_break", True),
            ("digit_set", DigitSet.ARABIC_DIGITS),
            ("line_join_type", LineJoinType.LINE_JOIN_ROUND),
            ("direction", ParagraphDirection.DIRECTION_RIGHT_TO_LEFT),
            ("every_line_composer", True),
            ("line_orientation", LineOrientation.VERTICAL_RIGHT_TO_LEFT),
        ],
    )
    def test_roundtrip(self, tmp_path: Path, attr: str, value: object) -> None:
        project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")
        setattr(doc, attr, value)
        out = tmp_path / "modified.aep"
        project.save(out)

        _project2, doc2 = _get_text_document(out, "type_text")
        assert getattr(doc2, attr) == value


class TestBoxText:
    """Box (paragraph) text attributes via point->box conversion + roundtrip."""

    def test_convert_point_to_box(self, tmp_path: Path) -> None:
        project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")
        assert doc.point_text is True
        assert doc.box_text_size is None

        doc.box_text_size = [320.0, 180.0]
        assert doc.box_text is True
        out = tmp_path / "box.aep"
        project.save(out)

        _p2, doc2 = _get_text_document(out, "type_text")
        assert doc2.box_text is True
        assert doc2.box_text_size == [320.0, 180.0]

    def test_box_values_rounded_on_save(self, tmp_path: Path) -> None:
        # AE 2026 keeps box values as float32 until it saves them to five
        # decimals, and reads these in the session and after a reopen.
        project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")
        doc.box_text_size = [200.999995, 100.0000049]
        doc.box_text_pos = [0.999995, -2.0000049]
        doc.box_inset_spacing = 0.999995
        doc.box_first_baseline_alignment_minimum = 12.345675
        assert doc.box_text_size == [201.0, 100.00000762939453]
        assert doc.box_text_pos == [0.9999949932098389, -2.000005006790161]
        assert doc.box_inset_spacing == 0.9999949932098389
        assert doc.box_first_baseline_alignment_minimum == 12.345675468444824
        out = tmp_path / "box.aep"
        project.save(out)
        _p2, doc2 = _get_text_document(out, "type_text")
        assert doc2.box_text_size == [201.00001525878906, 100.00000762939453]
        assert doc2.box_text_pos == [0.9999899864196777, -2.0000100135803223]
        assert doc2.box_inset_spacing == 0.9999899864196777
        assert doc2.box_first_baseline_alignment_minimum == 12.345680236816406

    def test_box_text_pos_requires_box(self) -> None:
        _project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")
        with pytest.raises(ValueError, match="box text"):
            doc.box_text_pos = [10.0, 20.0]

    @pytest.mark.parametrize(
        ("attr", "value"),
        [
            ("box_text_size", [240.0, 120.0]),
            ("box_text_pos", [15.0, 25.0]),
            ("box_inset_spacing", 4.0),
            ("box_vertical_alignment", BoxVerticalAlignment.CENTER),
            ("box_vertical_alignment", BoxVerticalAlignment.JUSTIFY),
            ("box_auto_fit_policy", BoxAutoFitPolicy.HEIGHT_BASELINE),
            ("box_first_baseline_alignment", BoxFirstBaselineAlignment.CAP_HEIGHT),
            (
                "box_first_baseline_alignment",
                BoxFirstBaselineAlignment.MINIMUM_VALUE_ROMAN,
            ),
            ("box_first_baseline_alignment_minimum", 7.0),
        ],
    )
    def test_box_attr_roundtrip(self, tmp_path: Path, attr: str, value: object) -> None:
        project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")
        doc.box_text_size = [300.0, 150.0]  # convert to box first
        setattr(doc, attr, value)
        out = tmp_path / "box.aep"
        project.save(out)

        _p2, doc2 = _get_text_document(out, "type_text")
        assert getattr(doc2, attr) == value


class TestRegisterFont:
    """Regression: setting a font absent from the document registers it.

    The new font entry's `99` type tag must be a COS name (`/CoolTypeFont`),
    matching how AE and the parser represent it, not a plain string.
    """

    def test_new_font_tag_is_cos_name(self) -> None:
        from py_aep.cos import CosName

        _project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")
        doc.font = "Arial-BoldMT"  # not in the template -> _register_font
        new_entry = doc._cos_data["0"]["1"]["0"][-1]
        assert isinstance(new_entry["0"]["99"], CosName)

    def test_new_font_roundtrips(self, tmp_path: Path) -> None:
        project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")
        doc.font = "Arial-BoldMT"
        out = tmp_path / "out.aep"
        project.save(out)

        _project2, doc2 = _get_text_document(out, "type_text")
        assert doc2.font == "Arial-BoldMT"


class TestColorAndLeadingNone:
    """Setting fill/stroke color or leading to `None` clears, not raises.

    Regression: the setters validated unconditionally, so the documented
    `None` branch (popping the COS char-style key) raised TypeError.
    """

    def test_fill_color_none_pops_cos_key(self, tmp_path: Path) -> None:
        project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")
        assert doc.fill_color is not None

        doc.fill_color = None
        assert doc._char_style is not None
        assert "53" not in doc._char_style
        assert doc.fill_color is None

        out = tmp_path / "modified.aep"
        project.save(out)
        _project2, doc2 = _get_text_document(out, "type_text")
        assert doc2.fill_color is None

    def test_stroke_color_none_pops_cos_key(self) -> None:
        _project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")
        assert doc.stroke_color is not None

        doc.stroke_color = None
        assert doc._char_style is not None
        assert "54" not in doc._char_style
        assert doc.stroke_color is None

    def test_leading_none_does_not_raise(self) -> None:
        _project, doc = _get_text_document(SAMPLES_DIR / "type.aep", "type_text")

        doc.leading = None
        # The explicit-leading branch is skipped; auto-leading still
        # resolves the displayed value (font_size * 1.2).
        assert doc.leading == pytest.approx(43.2)
