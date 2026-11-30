"""regressions: low findings of the v14 API fuzz campaign.

Every expectation here was measured against After Effects 2026
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from py_aep.enums import CTFontTechnology, CTFontType, CTScript
from py_aep.resolvers import media_probe
from py_aep.resolvers.media_probe import probe_media
from py_aep.resolvers.transform import _euler_xyz

ASSETS = Path(__file__).parent.parent.parent / "samples" / "assets"


def _xyz(cos_y: float, x: float, z: float) -> tuple[float, float, float]:
    """Euler angles of Rx(x) * Ry(y) * Rz(z) for a Y with this cosine."""
    a, g = math.radians(x), math.radians(z)
    cb, sb = cos_y, math.sqrt(1.0 - cos_y * cos_y)
    ca, sa, cg, sg = math.cos(a), math.sin(a), math.cos(g), math.sin(g)
    return _euler_xyz(
        cb * cg,
        -cb * sg,
        sb,
        sa * sb * cg + ca * sg,
        -sa * sb * sg + ca * cg,
        -sa * cb,
        ca * cb,
    )


def test_gimbal_lock_below_cos_1e_5() -> None:
    """AE reads [0, ~90, 75] once cos(Y) drops under 1e-5, [37.5, ~90, 37.5]
    above it."""
    x, _, z = _xyz(9.987e-6, 37.5, 37.5)
    assert (x, z) == (0.0, pytest.approx(75.0))
    x, _, z = _xyz(1.012e-5, 37.5, 37.5)
    assert (x, z) == (pytest.approx(37.5), pytest.approx(37.5))


def test_zero_wide_picture_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """AE refuses an H.265 stream whose sequence parameter set gives no
    picture: "The source compression type is not supported"."""
    real = media_probe._hevc_sps
    monkeypatch.setattr(
        media_probe, "_hevc_sps", lambda rbsp: real(rbsp)._replace(width=0)
    )
    with pytest.raises(ValueError, match="pictures"):
        probe_media(ASSETS / "ts_hevc_320x180p25.ts")


def test_font_enum_codes() -> None:
    assert CTFontTechnology.CT_TYPE1_FONT == 12412
    assert CTFontTechnology.CT_ANYTECHNOLOGY == 12419
    assert CTFontType.CT_TYPE1_FONTTYPE == 12612
    assert CTFontType.CT_SVG_FONTTYPE == 12621
    assert CTScript.CT_ROMAN_SCRIPT == 12212
    assert CTScript.CT_DONTKNOW_SCRIPT == 12300
