"""AE's time formatting behind `timeToFrames`, `timeToTimecode`,
`timeToNTSCTimecode`, `timeToFeetAndFrames` and `timeToCurrentFormat`
(AE 2026).

The time is an int32 tick count, the double product rounded half up and
INT_MIN out of range. Frames are the ticks times the reciprocal frame
duration in 32-bit ratio arithmetic, rounded down, or up for a duration
and for a negative time, on the magnitude in unsigned 32 bits. A product
that still overflows once common factors are cancelled goes through a
double rounded to float32. A timecode counts at its integer base, 2997
frames per 100, 125, 50 or 250 seconds for a rate within 4/65536 of an
NTSC rate. A frame count reads a non NTSC rate to 1/1000 fps.

The same 32-bit ratio arithmetic maps a time between a comp and a
stretched layer.
"""

from __future__ import annotations

import math
from fractions import Fraction

from ..binary.bin_utils import to_f4

INT_MIN = -2147483648
_MASK = 0xFFFFFFFF
# AE's highest frame rate, the largest timecode base.
_MAX_FPS = 999

# 16.16 NTSC rates, with the timecode base and the frame duration
# numerator over 2997 each one means.
_NTSC = (
    (0x1DF852, 30, 100),
    (0x17F9DB, 24, 125),
    (0x3BF0A4, 60, 50),
    (0x0BFCEE, 12, 250),
)
# 16.16 rates a frame count takes as NTSC, with the frame duration
# numerator over 2997.
_NTSC_COUNT = (
    (0x1DF852, 100),
    (0x3BF0A4, 50),
    (0x17F9DB, 125),
    (0x0BFCEE, 250),
    (0x0EFC29, 200),
)


def fixed(x: float) -> int:
    """A double as 16.16 fixed point, rounded half away from zero."""
    return int((-0.5 if x < 0.0 else 0.5) + x * 65536.0)


def int32(x: float) -> int:
    """A double truncated toward zero to int32, INT_MIN when out of range."""
    return int(x) if -2147483649.0 < x < 2147483648.0 else INT_MIN


def snap_tick(t: float, tb: float) -> int:
    """`t` seconds as a tick of `tb`, half a tick rounding up."""
    return math.floor(t * tb + 0.5)


def round_double(x: float) -> int:
    """A double rounded half up to int32, INT_MIN when out of range."""
    i = int32(x + 0.5)
    if x <= 0.0:
        if i == x + 0.5:
            return int32(x)
        i = int32(x - 0.5)
    return i


def wrap32(x: int) -> int:
    """An integer wrapped to int32."""
    x &= _MASK
    return x - 0x100000000 if x & 0x80000000 else x


def _gcd(a: int, b: int) -> int:
    """Unsigned gcd, 1 when `b` is 0."""
    g = 1
    while b:
        a, b = b, a % b
        g = a
    return g


def _reduce(num: int, den: int) -> tuple[int, int]:
    """`num/den` divided by their gcd."""
    g = _gcd(abs(num), den)
    return num // g, den // g


def _bits(x: int) -> int:
    return abs(x).bit_length()


def _fits(x: int, xd: int, y: int, yd: int) -> bool:
    """Whether `x * y` and `xd * yd` stay within 32 bits."""
    return xd.bit_length() + yd.bit_length() <= 32 and _bits(x) + _bits(y) <= 31


def _from_double(x: float) -> tuple[int, int]:
    """A ratio from a double rounded to float32."""
    r = Fraction(to_f4(x))
    return r.numerator, r.denominator


def mul_ratio(an: int, ad: int, bn: int, bd: int) -> tuple[int, int]:
    """`an/ad * bn/bd` in 32-bit ratio arithmetic. Common factors are
    cancelled once, then a product that still overflows is taken from a
    double rounded to float32."""
    if _fits(an, ad, bn, bd):
        return an * bn, ad * bd
    x, xd = _reduce(an, ad)
    y, yd = _reduce(bn, bd)
    y, xd = _reduce(y, xd)
    x, yd = _reduce(x, yd)
    if _fits(x, xd, y, yd):
        return x * y, xd * yd
    return _from_double(an / ad * (bn / bd))


def _sum_fits(a: int, b: int) -> bool:
    return -0x80000000 <= a + b <= 0x7FFFFFFF


def add_ratio(an: int, ad: int, bn: int, bd: int) -> tuple[int, int]:
    """`an/ad + bn/bd` in 32-bit ratio arithmetic, over the least common
    denominator. A sum that overflows is tried again with both ratios
    reduced, then taken from a double rounded to float32."""
    x, xd, y, yd = an, ad, bn, bd
    while True:
        if x == 0:
            return y, yd
        if y == 0:
            return x, xd
        if xd == yd:
            if _sum_fits(x, y):
                return x + y, xd
        else:
            g = _gcd(xd, yd)
            m = yd // g
            k = xd // g
            if (
                m.bit_length() + xd.bit_length() <= 32
                and m.bit_length() + _bits(x) <= 31
                and k.bit_length() + _bits(y) <= 31
                and _sum_fits(m * x, k * y)
            ):
                return m * x + k * y, m * xd
        gx = _gcd(abs(x), xd)
        x, xd = x // gx, xd // gx
        gy = _gcd(abs(y), yd)
        y, yd = y // gy, yd // gy
        if gx == 1 and gy == 1:
            return _from_double(an / ad + bn / bd)


def _count(ticks: int, scale: int, num: int, den: int, up: bool) -> int:
    """Frames of `num/den` seconds in `ticks/scale` seconds, `ticks` a
    magnitude, INT_MIN when its negation overflows. The ratio is read as
    unsigned 32 bits."""
    n, d = mul_ratio(ticks, scale, den, num)
    if n == 0:
        return 0
    n &= _MASK
    frames = (n - 1) // d + 1 if up else n // d
    return frames if frames < 0x80000000 else INT_MIN


def _frame_duration(fx: int) -> tuple[int, int]:
    """The frame duration a frame count uses for a 16.16 rate."""
    for ntsc_fx, num in _NTSC_COUNT:
        if abs(ntsc_fx - fx) <= 4:
            return num, 2997
    if fx & 0xFFFF == 0:
        num, den = 65536, fx
    else:
        num, den = 1000, round_double(fx / 65536.0 * 1000.0)
    return _reduce(num, den)


def _base(fx: int) -> int:
    """The timecode base of a 16.16 rate, rounded half up."""
    return min(max((fx + 0x8000) >> 16, 1), _MAX_FPS)


def _cdivmod(a: int, b: int) -> tuple[int, int]:
    """C division, the quotient truncated toward zero."""
    q = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        q = -q
    return q, a - q * b


def _width(base: int) -> str:
    """The frame field holds the digits of `base - 1`, at least 2."""
    return "%03d" if base > 100 else "%02d"


def _field(v: int, width: str) -> str:
    return "-" + width % -v if v < 0 else width % v


def frame_count(ticks: int, scale: int, is_duration: bool, fx: int) -> int:
    """Signed frame count of `ticks/scale` seconds at the 16.16 rate `fx`."""
    num, den = _frame_duration(fx)
    negative = ticks < 0
    frames = _count(
        wrap32(-ticks) if negative else ticks, scale, num, den, is_duration or negative
    )
    return wrap32(-frames) if negative else frames


def timecode(
    ticks: int, scale: int, is_duration: bool, fx: int, base: int, drop: bool
) -> str:
    """`[-]HH:MM:SS:FF` of `ticks/scale` seconds at the 16.16 rate `fx`, or
    at `base` when `fx` is 0. `;` separated when counting drop frames, hours
    modulo 24, a field left negative by INT_MIN printed `-` and two digits."""
    if fx:
        base = _base(fx)
    else:
        base = min(max(base, 1), _MAX_FPS)
    num, den, dropping = 1, base, False
    for ntsc_fx, ntsc_base, ntsc_num in _NTSC:
        if base == ntsc_base and abs(ntsc_fx - fx) <= 4:
            num, den = ntsc_num, 2997
            dropping = drop and base in (30, 60)
    negative = ticks < 0
    n = _count(
        wrap32(-ticks) if negative else ticks, scale, num, den, is_duration or negative
    )
    if not is_duration:
        n = wrap32(-n) if negative else n
        negative = n < 0
        if negative:
            n = wrap32(-n)
    if dropping:
        k = 2 if base == 60 else 1
        tens, rest = _cdivmod(n, 17982 * k)
        skipped = tens * 18 * k
        if rest < 1800 * k:
            rest = 0
        else:
            skipped += 2 * k
            rest -= 1800 * k
        n = wrap32(n + skipped + _cdivmod(rest, 1798 * k)[0] * 2 * k)
    seconds, ff = _cdivmod(n, base)
    minutes, ss = _cdivmod(seconds, 60)
    hours, mm = _cdivmod(minutes, 60)
    hh = _cdivmod(hours, 24)[1]
    sep = ";" if dropping else ":"
    return ("-" if negative else "") + sep.join(
        [
            _field(hh, "%02d"),
            _field(mm, "%02d"),
            _field(ss, "%02d"),
            _field(ff, _width(base)),
        ]
    )


def feet_and_frames(
    ticks: int, scale: int, is_duration: bool, fx: int, per_foot: int
) -> str:
    """`%04d+FF` of the signed C quotient and remainder, the frame field as
    wide as a timecode at the rate, `%05d` of the frames for 0 per foot."""
    frames = frame_count(ticks, scale, is_duration, fx)
    base = _base(fx)
    if per_foot == 0:
        return f"{frames:06d}" if base > 100 else f"{frames:05d}"
    feet, rest = _cdivmod(frames, per_foot)
    return f"{feet:04d}+" + _width(base) % rest
