"""AE's `rgbToHsl` / `hslToRgb`: 8-bit in, single-precision HLS maths,
16.16 fixed point between the two (measured on AE 2026).

The expression globals quantise each channel to a byte (truncating
`c * 255` clamped to 0-255), convert with AE's single-precision HLS
routines, and hand back fixed-point hue (degrees), lightness and
saturation divided out as doubles. Alpha passes through untouched.
"""

from __future__ import annotations

from ..binary.bin_utils import to_f4 as f32

# Single precision, bit-exact against AE 2026. 1/255 is the float nearest it.
_INV255 = f32(1.0 / 255.0)
_FIXED = 1.52587890625e-05  # 2^-16, a double


def _byte(c: float) -> int:
    """A colour component as the byte the expression hands AE."""
    v = c * 255.0
    if not 0.0 < v:
        return 0
    if not v < 255.0:
        return 255
    return int(v)


def _to_fixed(x: float) -> int:
    """A float as 16.16 fixed point, rounded half away from zero."""
    scaled = f32(x * 65536.0)
    return int(f32((-0.5 if x < 0.0 else 0.5) + scaled))


def rgb_to_hls_fixed(r8: int, g8: int, b8: int) -> tuple[int, int, int]:
    """AE's RGB (bytes) to HLS, 16.16 fixed point with the hue in degrees."""
    r = f32(r8 * _INV255)
    g = f32(g8 * _INV255)
    b = f32(b8 * _INV255)
    mx_rg = g if r < g else r
    mn_rg = r if r < g else g
    if b <= mx_rg:
        mx = mx_rg
        mn = b if b < mn_rg else mn_rg
    else:
        mx = b
        mn = mn_rg
    total = f32(mx + mn)
    light = f32(total * 0.5)
    if mx == mn:
        hue = 0.0
        sat = 0.0
    else:
        if 0.5 < light:
            total = f32(f32(2.0 - mx) - mn)
        delta = f32(mx - mn)
        sat = f32(delta / total)
        if r == mx:
            num, base = f32(g - b), 0.0
        elif g == mx:
            num, base = f32(b - r), 2.0
        else:
            num, base = f32(r - g), 4.0
        hue = f32(f32(f32(num / delta) + base) * 60.0)
        if hue < 0.0:
            hue = f32(hue + 360.0)
    return _to_fixed(hue), _to_fixed(light), _to_fixed(sat)


def _sector(m1: float, m2: float, h: float) -> float:
    if h <= 360.0:
        if h < 0.0:
            h = f32(h + 360.0)
    else:
        h = f32(h - 360.0)
    if h < 60.0:
        return f32(f32(f32(f32(m2 - m1) * h) / 60.0) + m1)
    if h < 180.0:
        return m2
    if h < 240.0:
        return f32(f32(f32(f32(m2 - m1) * f32(240.0 - h)) / 60.0) + m1)
    return m1


def _round_double(x: float) -> int:
    """AE's double rounding, half away from zero."""
    i = int(x + 0.5)
    if x <= 0.0:
        if float(i) == x + 0.5:
            return int(x)
        i = int(x - 0.5)
    return i


def hls_fixed_to_rgb(h16: int, l16: int, s16: int) -> tuple[int, int, int]:
    """AE's HLS (16.16 fixed) to RGB bytes."""
    light = f32(l16 * _FIXED)
    sat = f32(s16 * _FIXED)
    if l16 < 0x8001:
        m2 = f32(f32(sat + 1.0) * light)
    else:
        m2 = f32(f32(sat + light) - f32(sat * light))
    m1 = f32(f32(light + light) - m2)
    if s16 == 0:
        r = g = b = light
    else:
        hue = f32(h16 * _FIXED)
        r = _sector(m1, m2, f32(hue + 120.0))
        g = _sector(m1, m2, hue)
        b = _sector(m1, m2, f32(hue - 120.0))
    return (
        _round_double(f32(r * 255.0)) & 0xFF,
        _round_double(f32(g * 255.0)) & 0xFF,
        _round_double(f32(b * 255.0)) & 0xFF,
    )


def rgb_to_hsl(rgba: list[float]) -> list[float]:
    """The expression global: `[h, s, l, a]`, hue as a fraction of a turn."""
    r, g, b = (_byte(c) for c in rgba[:3])
    a = rgba[3] if len(rgba) > 3 else 1.0
    h16, l16, s16 = rgb_to_hls_fixed(r, g, b)
    return [(h16 * _FIXED) / 360.0, s16 * _FIXED, l16 * _FIXED, a]


def _unit(x: float) -> float:
    if not 0.0 < x:
        return 0.0
    return x if x < 1.0 else 1.0


def hsl_to_rgb(hsla: list[float]) -> list[float]:
    """The expression global: `[r, g, b, a]` from `[h, s, l, a]`."""
    h = _unit(hsla[0])
    s = _unit(hsla[1])
    light = _unit(hsla[2])
    a = hsla[3] if len(hsla) > 3 else 1.0
    turn = h * 360.0
    h16 = int((-0.5 if turn < 0.0 else 0.5) + turn * 65536.0)
    l16 = int((-0.5 if light < 0.0 else 0.5) + light * 65536.0)
    s16 = int((-0.5 if s < 0.0 else 0.5) + s * 65536.0)
    r, g, b = hls_fixed_to_rgb(h16, l16, s16)
    return [r / 255.0, g / 255.0, b / 255.0, a]
