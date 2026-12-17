"""Ink bounds of a text layer, for `AVLayer.source_rect_at_time`.

After Effects measures a text layer's content as the tight box around its
glyphs' outlines. Rules measured on After Effects 2026 (point and box text
at sizes 8-500, several fonts, justifications, leading, tracking, stroke):

- Glyphs sit where the composer places them (see `text_composition`):
  point text keeps one line per paragraph, its first baseline on the layer
  origin, the next ones a line's leading below; box text breaks and
  baselines exactly as the box composer does, below the box's top inset.
  A left-justified line starts at its origin, a centered or right-justified
  one is shifted back by half or all of its advance width, without the
  tracking after its last character.
- Text the composer does not lay out sits at the pens of the layout AE
  saved in the file, the ones `TextDocument.baseline_locs` reads. They
  carry every kind of kerning, tsume, baseline shift, ligatures, tabs,
  fallback fonts, justification and box alignment. The composer still
  comes first, as py_aep leaves that layout as it was when it changes the
  text, so a file it saved can hold an older one.
- A glyph's ink is its outline's bounds at the character's font size, a
  PostScript (CFF) outline bounded by its control points and scaled by a
  further `1031.25 / 1024` about the glyph origin (every CFF font
  measured, whatever its units per em; TrueType outlines are exact).
- A stroked character grows the box by the whole stroke width on every
  side, with or without `extents`.
- A layer without ink measures `0, 0, 0, 0`.

Anything the measurements did not cover raises `NotImplementedError`
rather than guess: text animators, text on a path, per-character 3D, faux
bold / italic, small or all caps, horizontal / vertical scale, and text the
composer refuses that the saved layout cannot place either. That is
vertical or right-to-left text, combining marks, superscript or subscript,
the every-line composer, box auto-fit, text edited since it was read and
files without glyph runs (AE 2023 and older).
"""

from __future__ import annotations

import unicodedata
from typing import TYPE_CHECKING

from ..binary.bin_utils import to_f4_down, to_f4_or_inf
from ..cos import cos_get, run_spans
from ..enums import BoxAutoFitPolicy, LineOrientation, ParagraphJustification
from ..models.text.ranges import (
    _cached_line_nodes,
    _glyph_runs,
    _line_data_from_nodes,
    _line_origin,
    u16_len,
    u16_slice,
)
from . import text_composition as tc
from .shape_bounds import BoxAccumulator

if TYPE_CHECKING:
    from fontTools.ttLib import TTFont

    from ..models.text.text_document import TextDocument

    # A glyph's outline bounds in font units, `None` for an empty glyph.
    _GlyphBounds = dict[str, "tuple[float, float, float, float] | None"]

_CFF_INK_SCALE = 1031.25 / 1024

_glyph_cache: dict[tuple[str, int], tuple[TTFont, bool, _GlyphBounds]] = {}


def _font_outlines(ps_name: str) -> tuple[TTFont, bool, _GlyphBounds]:
    """`(font, is_cff, outline bounds by glyph name)` for a PostScript name,
    cached; the bounds fill in as glyphs are measured."""
    from fontTools.ttLib import TTFont

    path, face_index = tc._resolve_face(ps_name)
    key = (str(path), face_index)
    if key not in _glyph_cache:
        try:
            font = TTFont(str(path), fontNumber=face_index, lazy=True)
        except OSError as exc:
            raise NotImplementedError(
                f"font file for {ps_name!r} is unreadable: {path}"
            ) from exc
        _glyph_cache[key] = (font, "CFF " in font or "CFF2" in font, {})
    return _glyph_cache[key]


def _ink_bounds(
    ps_name: str, glyph: int, size: float
) -> tuple[float, float, float, float] | None:
    """A glyph's outline bounds in pixels about its origin, y up, `None`
    for a glyph without an outline."""
    from fontTools.pens.boundsPen import BoundsPen, ControlBoundsPen

    font, is_cff, glyph_bounds = _font_outlines(ps_name)
    order = font.getGlyphOrder()
    if not 0 <= glyph < len(order):
        raise tc.CompositionUnsupported(f"a glyph missing from {ps_name!r}")
    name = order[glyph]
    if name not in glyph_bounds:
        # AE bounds a PostScript outline by its control points (AE 2026: the
        # b, d, i, 9 and ~ of Myriad Pro, whose curves stop short of them).
        glyph_set = font.getGlyphSet()
        pen = ControlBoundsPen(glyph_set) if is_cff else BoundsPen(glyph_set)
        glyph_set[name].draw(pen)
        glyph_bounds[name] = pen.bounds
    bounds = glyph_bounds[name]
    if bounds is None:
        return None
    scale = size / font["head"].unitsPerEm
    if is_cff:
        scale *= _CFF_INK_SCALE
    x_min, y_min, x_max, y_max = bounds
    return x_min * scale, y_min * scale, x_max * scale, y_max * scale


def _add_glyph(
    box: BoxAccumulator,
    x: float,
    baseline: float,
    bounds: tuple[float, float, float, float],
    grow: float,
) -> None:
    x_min, y_min, x_max, y_max = bounds
    box.add(
        x + x_min - grow,
        baseline - y_max - grow,
        x + x_max + grow,
        baseline - y_min + grow,
    )


def _refuse(reason: str) -> NotImplementedError:
    return NotImplementedError(f"source_rect_at_time does not model text with {reason}")


def _check_styles(doc: TextDocument) -> None:
    for _start, _end, style in run_spans(doc._doc, "6", "6"):
        if style.get("2"):
            raise _refuse("faux bold")
        if style.get("3"):
            raise _refuse("faux italic")
        if int(style.get("12", 0)) != 0:
            raise _refuse("small or all caps")
        if float(style.get("6", 1.0)) != 1.0 or float(style.get("7", 1.0)) != 1.0:
            raise _refuse("horizontal or vertical scale")


def _stroke_width(style: dict) -> float:
    """The stroke a character's run draws, 0 when it has none (the width
    defaults to 1, as `TextDocument.stroke_width` reads it)."""
    if not style.get("57", False):
        return 0.0
    return float(style.get("63", 1.0))


def _line_ink(
    text: str,
    styles: list[tc._CharStyle],
    strokes: list[float],
    offset: int,
    origin_x: float,
    baseline: float,
    box: BoxAccumulator,
) -> None:
    """Grow `box` by the ink of one line whose pen starts at `origin_x`.

    Glyphs are placed by the composer's own shaping and advances
    (`text_composition`), the ones that break and justify the lines.
    """
    x = origin_x
    i = 0
    while i < len(text):
        style = styles[offset + i]
        key = style.stretch_key()
        j = i
        while j < len(text) and styles[offset + j].stretch_key() == key:
            j += 1
        stretch = text[i:j]
        buf, scale = tc._shape_glyphs(stretch, style)
        pens = []
        for advance in tc._glyph_advances(stretch, style, buf, scale):
            pens.append(x)
            x += advance
        for info, pos in zip(buf.glyph_infos, buf.glyph_positions):
            bounds = _ink_bounds(style.font, info.codepoint, style.size)
            if bounds is None:
                continue
            _add_glyph(
                box,
                pens[info.cluster] + pos.x_offset * scale,
                baseline - pos.y_offset * scale,
                bounds,
                strokes[offset + i + info.cluster],
            )
        i = j


def _justified_origin(
    justification: ParagraphJustification, width: float, text: str
) -> float:
    """Where a point-text line that is not left-justified starts its pen,
    from its advance width."""
    if text != text.rstrip(" "):
        raise tc.CompositionUnsupported(
            "trailing spaces on a centered or right-justified line"
        )
    if justification == ParagraphJustification.CENTER_JUSTIFY:
        return -width / 2
    if justification == ParagraphJustification.RIGHT_JUSTIFY:
        return -width
    raise tc.CompositionUnsupported(f"{justification.name} paragraphs")


def text_ink_rect(doc: TextDocument) -> dict[str, float]:
    """`sourceRectAtTime` of a text layer's document (see module rules).

    Raises:
        NotImplementedError: Outside the measured envelope (module
            docstring), or when a font is not installed.
    """
    raw = str(cos_get(doc._doc, "0", "0") or "")
    _check_styles(doc)
    box = BoxAccumulator()
    try:
        _composed_ink(doc, raw, box)
    except tc.CompositionUnsupported as exc:
        nodes = _cached_line_nodes(doc)
        if doc._layout_dirty or not nodes:
            raise _refuse(str(exc)) from exc
        box = BoxAccumulator()
        try:
            _saved_layout_ink(doc, raw, nodes, box)
        except tc.CompositionUnsupported as saved_exc:
            raise _refuse(str(saved_exc)) from saved_exc
    # AE reports the box as float32, the size rounded down. On AE 2026, 27
    # of 28 text widths measured are the float32 just below the exact one.
    rect = box.rect()
    return {
        "top": to_f4_or_inf(rect["top"]),
        "left": to_f4_or_inf(rect["left"]),
        "width": to_f4_down(rect["width"]),
        "height": to_f4_down(rect["height"]),
    }


def _composed_ink(doc: TextDocument, raw: str, box: BoxAccumulator) -> None:
    """Grow `box` by the ink of the glyphs where the composer places them."""
    tc._check_envelope(doc, raw)
    styles = tc._char_styles(doc, raw)
    strokes: list[float] = []
    for start, end, style in run_spans(doc._doc, "6", "6"):
        strokes.extend([_stroke_width(style)] * (end - start))
    paragraph_styles = [style for _s, _e, style in run_spans(doc._doc, "5", "5")]
    if doc.box_text_size is not None:
        _box_text_ink(doc, raw, styles, strokes, paragraph_styles, box)
    else:
        _point_text_ink(raw, styles, strokes, paragraph_styles, box)


def _justification(paragraph_style: dict) -> ParagraphJustification:
    return ParagraphJustification.from_binary(int(paragraph_style.get("0", 0)))


def _point_text_ink(
    raw: str,
    styles: list[tc._CharStyle],
    strokes: list[float],
    paragraph_styles: list[dict],
    box: BoxAccumulator,
) -> None:
    body = raw[:-1] if raw.endswith("\r") else raw
    paragraphs = body.split("\r")
    if len(paragraph_styles) != len(paragraphs):
        raise tc.CompositionUnsupported(
            "paragraph runs that do not cover the paragraphs"
        )
    offset = 0
    baseline = 0.0
    for index, paragraph in enumerate(paragraphs):
        line_styles = styles[offset : offset + len(paragraph) + 1] or [styles[-1]]
        if index > 0:
            baseline += max(s.leading for s in line_styles)
        if paragraph:
            style = paragraph_styles[index]
            justification = _justification(style)
            origin = 0.0
            if justification != ParagraphJustification.LEFT_JUSTIFY:
                # AE justifies the line without the tracking after its last
                # character (measured on AE 2026: a centered line shifts by
                # half of `tracking * size / 1000`, a right-justified one by
                # all of it). A left-justified line needs no width, so its
                # glyphs are shaped once, by `_line_ink`.
                last = styles[offset + len(paragraph) - 1]
                width = (
                    tc._width(paragraph, styles, offset)
                    - last.tracking / 1000.0 * last.size
                )
                origin = _justified_origin(justification, width, paragraph)
            # A point-text paragraph is one line, its first: AE 2026 moves it
            # by the first-line indent whatever the justification, plus the
            # start indent when left-justified or minus the end indent when
            # right-justified (a centered line ignores both).
            origin += float(style.get("1", 0.0))
            if justification == ParagraphJustification.LEFT_JUSTIFY:
                origin += float(style.get("2", 0.0))
            elif justification == ParagraphJustification.RIGHT_JUSTIFY:
                origin -= float(style.get("3", 0.0))
            _line_ink(paragraph, styles, strokes, offset, origin, baseline, box)
        offset += len(paragraph) + 1


def _box_text_ink(
    doc: TextDocument,
    raw: str,
    styles: list[tc._CharStyle],
    strokes: list[float],
    paragraph_styles: list[dict],
    box: BoxAccumulator,
) -> None:
    composed = tc.compose_lines(doc)
    position = doc.box_text_pos
    if position is None:
        raise tc.CompositionUnsupported("a text box without a position")
    left, top = float(position[0]), float(position[1])
    inset = doc.box_inset_spacing
    # Map each character to its paragraph for the justification and indents.
    paragraph_of: list[int] = []
    for index, (start, end, _style) in enumerate(run_spans(doc._doc, "5", "5")):
        paragraph_of.extend([index] * (end - start))
    for (start, end), baseline in zip(composed.spans, composed.baselines):
        text = raw[start:end].rstrip("\r")
        if not text:
            continue
        style = paragraph_styles[paragraph_of[start]]
        if _justification(style) != ParagraphJustification.LEFT_JUSTIFY:
            raise tc.CompositionUnsupported("non-left-justified box text")
        first_line = start == 0 or raw[start - 1] == "\r"
        origin = left + inset + float(style.get("2", 0.0))
        if first_line:
            origin += float(style.get("1", 0.0))
        # The inset pads the box on every side, the top included (AE 2026:
        # an inset of 8 or 20 lowers the ink by exactly that much).
        _line_ink(text, styles, strokes, start, origin, top + inset + baseline, box)


def _check_saved_layout(doc: TextDocument, raw: str) -> None:
    """Raise [CompositionUnsupported][] where the saved layout cannot place
    the glyphs as AE draws them."""
    if doc.line_orientation != LineOrientation.HORIZONTAL:
        raise tc.CompositionUnsupported("vertical text")
    if doc.box_auto_fit_policy is not BoxAutoFitPolicy.NONE:
        raise tc.CompositionUnsupported("box auto-fit policy")
    for char in raw:
        if char != "\r" and unicodedata.bidirectional(char) in ("R", "AL", "AN"):
            raise tc.CompositionUnsupported("right-to-left text")
        if unicodedata.combining(char):
            raise tc.CompositionUnsupported("combining marks")
    for _start, _end, style in run_spans(doc._doc, "6", "6"):
        if int(style.get("13", 0)) != 0:
            raise tc.CompositionUnsupported("super/subscript")
    for _start, _end, style in run_spans(doc._doc, "5", "5"):
        # AE 2026 saves the single-line composer's breaks for a box it
        # draws with the every-line composer.
        if style.get("29"):
            raise tc.CompositionUnsupported("every-line composer")
        if int(style.get("33", 0)) != 0:
            raise tc.CompositionUnsupported("right-to-left paragraphs")


def _character_inks(doc: TextDocument, raw: str) -> list[tuple[str, float, float]]:
    """`(font, size, stroke)` of each code point of `raw`."""
    fonts = [f.post_script_name for f in doc._fonts]
    by_unit: list[tuple[str, float, float]] = []
    for start, end, style in run_spans(doc._doc, "6", "6"):
        index = style.get("0")
        if not isinstance(index, int) or not 0 <= index < len(fonts):
            raise tc.CompositionUnsupported("unresolvable font reference")
        ink = (fonts[index], float(style.get("1", 36.0)), _stroke_width(style))
        by_unit.extend([ink] * (end - start))
    out: list[tuple[str, float, float]] = []
    unit = 0
    for char in raw:
        if unit >= len(by_unit):
            raise tc.CompositionUnsupported("style runs do not cover the text")
        out.append(by_unit[unit])
        unit += u16_len(char)
    return out


def _saved_layout_ink(
    doc: TextDocument, raw: str, nodes: list[dict], box: BoxAccumulator
) -> None:
    """Grow `box` by the ink of the glyphs at the pens of the layout AE
    saved in the `/L` records `nodes`."""
    _check_saved_layout(doc, raw)
    inks = _character_inks(doc, raw)
    origin_x, origin_y = doc._cache_origin()
    data = _line_data_from_nodes(nodes)
    first = 0
    for (start, end), node in zip(data[0] if data else [], nodes):
        line_x, line_y = _line_origin(node)
        line = range(first, first + len(u16_slice(raw, start, end)))
        first += len(line)
        runs = _glyph_runs(node)
        count = sum(len(glyphs) for _pens, _baseline, glyphs in runs)
        if count > len(line) or (line and not count):
            raise tc.CompositionUnsupported(
                "a saved layout that does not match the text"
            )
        # Each glyph draws the next character, unless a ligature merged
        # characters into one glyph.
        one_to_one = count == len(line)
        if not one_to_one and len({inks[c] for c in line}) > 1:
            raise tc.CompositionUnsupported("ligatures across a style change")
        # A line break is the line's last glyph and draws nothing.
        drawn = count - 1 if line and raw[line[-1]] == "\r" else count
        index = 0
        for pens, baseline, glyphs in runs:
            for pen, glyph in zip(pens, glyphs):
                if index < drawn:
                    font, size, grow = inks[line[index] if one_to_one else line[0]]
                    bounds = _ink_bounds(font, glyph, size)
                    if bounds is not None:
                        x = origin_x + line_x + pen
                        _add_glyph(box, x, origin_y + line_y + baseline, bounds, grow)
                index += 1
