"""After Effects expression maths, bit-exact against AE 2026's own
valueAtTime output.

Pure Python, no dependencies beyond py_aep's MurmurHash3. It holds

- the gradient noise behind `noise()` and `wiggle()` (`noise3`, Perlin's
  reference with AE's tables),
- the expression random generator (`ExprRandom`), a 32-bit LCG seeded from
  a MurmurHash3 of the layer id, the property path, the time and the seed,
  with a polar Gaussian variant for `gaussRandom()`,
- `linear`, `ease`, `easeIn` and `easeOut`.
"""

from __future__ import annotations

import math
import struct
from typing import TYPE_CHECKING

from ..color.murmur3 import GUID_SEED, murmurhash3_x64_128
from .time_format import int32

if TYPE_CHECKING:
    from typing import Callable


_M32 = 0xFFFFFFFF
_B = 0x1000
_BM = 0xFFF
_N = 65536.0


# --------------------------------------------------------------------- noise
def _build_noise_tables() -> tuple[list[int], list[tuple[float, float, float]]]:
    """AE's noise tables. 4096 random unit gradients from a fixed LCG seed,
    then a shuffled permutation of 0..4095, both doubled (plus two) the
    Perlin way. Bit-exact against AE 2026's `noise()` and `wiggle()`."""
    state = 1231243213

    def nxt() -> int:
        nonlocal state
        state = (state * 0x41C64E6D + 0x3039) & _M32
        return state

    grad: list[tuple[float, float, float]] = []
    for _ in range(_B):
        v = []
        acc = 0.0
        for _ in range(3):
            x = float((nxt() & 0x1FFF) - 0x1000) * 0.000244140625
            v.append(x)
            acc = acc + x * x
        n = math.sqrt(acc)
        grad.append((v[0] / n, v[1] / n, v[2] / n))
    grad += grad[: _B + 2]
    perm = list(range(_B))
    for i in range(_B - 1, 0, -1):
        j = nxt() & _BM
        perm[i], perm[j] = perm[j], perm[i]
    perm += perm[: _B + 2]
    return perm, grad


_PERM, _GRAD = _build_noise_tables()


def noise3(x: float, y: float, z: float) -> float:
    """AE's 3-D gradient noise (Perlin's reference `noise3`, scaled by 2.4).
    The lattice cell is an int32, so a coordinate from 2^31 - 65536 on
    leaves a huge fraction (AE 2026)."""
    perm = _PERM
    grad = _GRAD
    tx = x + _N
    ix = int32(tx)
    bx0 = ix & _BM
    rx0 = tx - float(ix)
    ty = y + _N
    iy = int32(ty)
    by0 = iy & _BM
    ry0 = ty - float(iy)
    tz = z + _N
    iz = int32(tz)
    bz0 = iz & _BM
    rz0 = tz - float(iz)
    rx1 = rx0 - 1.0
    ry1 = ry0 - 1.0
    rz1 = rz0 - 1.0
    bx1 = (bx0 + 1) & _BM
    by1 = (by0 + 1) & _BM
    bz1 = (bz0 + 1) & _BM
    sx = (3.0 - (rx0 + rx0)) * (rx0 * rx0)
    sy = (3.0 - (ry0 + ry0)) * (ry0 * ry0)
    sz = (3.0 - (rz0 + rz0)) * (rz0 * rz0)
    i = perm[bx0]
    j = perm[bx1]
    b00 = perm[i + by0]
    b10 = perm[j + by0]
    b01 = perm[i + by1]
    b11 = perm[j + by1]

    def at3(gi: int, rx: float, ry: float, rz: float) -> float:
        g = grad[gi]
        return g[1] * ry + g[0] * rx + rz * g[2]

    u = at3(b00 + bz0, rx0, ry0, rz0)
    v = at3(b10 + bz0, rx1, ry0, rz0)
    a = (v - u) * sx + u
    u = at3(b01 + bz0, rx0, ry1, rz0)
    v = at3(b11 + bz0, rx1, ry1, rz0)
    b = (v - u) * sx + u
    c = (b - a) * sy + a
    u = at3(b00 + bz1, rx0, ry0, rz1)
    v = at3(b10 + bz1, rx1, ry0, rz1)
    a = (v - u) * sx + u
    u = at3(b01 + bz1, rx0, ry1, rz1)
    v = at3(b11 + bz1, rx1, ry1, rz1)
    b = (v - u) * sx + u
    d = (b - a) * sy + a
    return ((d - c) * sz + c) * 2.4


def noise(value: float | list[float]) -> float:
    """The `noise(valOrArray)` global: 1 to 3 coordinates, each offset."""
    coords = value if isinstance(value, list) else [value]
    if not 1 <= len(coords) <= 3:
        raise ValueError("noise() takes 1 to 3 coordinates")
    x = coords[0] + 0.012123
    y = coords[1] - 0.2323 if len(coords) > 1 else 0.0
    z = coords[2] + 0.57212 if len(coords) > 2 else 0.0
    return noise3(x, y, z)


# -------------------------------------------------------------------- random
_LCG_A = 0x19660D
_LCG_C = 0x3C6EF35F
_INV32 = 2.3283064370807974e-10


class _Lcg:
    def __init__(self, seed32: int) -> None:
        self.state = seed32 & _M32

    def unit(self) -> float:
        self.state = (self.state * _LCG_A + _LCG_C) & _M32
        return float(self.state) * _INV32


class ExprRandom:
    """The per-expression random state. A float stream and a Gaussian
    stream, both seeded from one MurmurHash3 digest."""

    def __init__(self, seed32: int) -> None:
        lcg = _Lcg(seed32)
        warm = [lcg.unit() * 1000000.0 for _ in range(10)]
        self._floats = _Lcg((int(warm[9]) * seed32) & _M32)
        self._gauss = _Lcg((int(warm[8]) * seed32) & _M32)
        self._has_spare = False
        self._v2 = 0.0
        self._fac = 0.0

    @classmethod
    def seeded(
        cls, layer_id: int, path_hash: int, time: float, seed: float
    ) -> ExprRandom:
        data = (
            b"Expr random seed"
            + struct.pack("<i", layer_id)
            + struct.pack("<I", path_hash & _M32)
            + struct.pack("<d", time)
            + struct.pack("<d", seed)
        )
        digest = murmurhash3_x64_128(data, GUID_SEED)
        return cls(struct.unpack_from("<i", digest, 0)[0])

    def uniform(self, lo: float, hi: float) -> float:
        return self._floats.unit() * (hi - lo) + lo

    def gaussian(self) -> float:
        """Marsaglia polar method on the Gaussian stream, one spare kept."""
        if self._has_spare:
            self._has_spare = False
            return self._v2 * self._fac
        lcg = self._gauss
        while True:
            u = lcg.unit()
            v1 = (u + u) - 1.0
            u = lcg.unit()
            v2 = (u + u) - 1.0
            d = v1 * v1 + v2 * v2
            if not (d >= 1.0 or d == 0.0):
                break
        fac = math.sqrt((math.log(d) * -2.0) / d)
        self._v2 = v2
        self._fac = fac
        self._has_spare = True
        return v1 * fac


def path_hash(components: list[str | int]) -> int:
    """AE's hash of a property's stream path, from match names and group
    indices."""
    h = 1
    for comp in components:
        h = (h * 50) & _M32
        if isinstance(comp, int):
            h = (h + comp) & _M32
        else:
            b = comp.encode("utf-8")
            h = (h + sum(b[j] * (j - 1) for j in range(1, len(b)))) & _M32
    return h


#: Streams whose random id is a fixed number rather than a path hash,
#: keyed by the LAST match name of the stream path.
FIXED_STREAM_IDS = {
    "ADBE Position": 3,
    "ADBE Scale": 4,
    "ADBE Rotate Z": 5,
    "ADBE Opacity": 6,
    "ADBE Audio Levels": 7,
    "ADBE Marker": 8,
    "ADBE Time Remapping": 9,
    "ADBE Rotate X": 10,
    "ADBE Rotate Y": 11,
    "ADBE Camera Zoom": 12,
    "ADBE Camera Depth of Field": 13,
    "ADBE Camera Focus Distance": 14,
    "ADBE Camera Aperture": 15,
    "ADBE Camera Blur Level": 16,
    "ADBE Light Intensity": 17,
    "ADBE Light Color": 18,
    "ADBE Light Cone Angle": 19,
    "ADBE Light Cone Feather 2": 20,
    "ADBE Casts Shadows": 21,
    "ADBE Accepts Shadows": 22,
    "ADBE Accepts Lights": 23,
    "ADBE Ambient Coefficient": 24,
    "ADBE Diffuse Coefficient": 25,
    "ADBE Specular Coefficient": 26,
    "ADBE Shininess Coefficient": 27,
    "ADBE Orientation": 28,
    "ADBE Light Shadow Darkness": 29,
    "ADBE Light Shadow Diffusion": 30,
    "ADBE Light Transmission": 31,
    "ADBE Metal Coefficient": 32,
}

_MASK_KIND = {
    "ADBE Mask Shape": 0,
    "ADBE Mask Feather": 1,
    "ADBE Mask Opacity": 2,
    "ADBE Mask Offset": 3,
}


def stream_id(components: list[str | int]) -> int:
    """The id AE mixes into the random seed for a property.

    `components` is the stream path from the layer down: match names, with
    the children of indexed groups (masks, effects) given as 0-based ints.
    Masks and top-level effect parameters get arithmetic ids, a few
    well-known streams a fixed id, everything else the path hash.
    """
    tail = components[-1]
    if len(components) == 3 and components[0] == "ADBE Mask Parade":
        kind = _MASK_KIND.get(tail)
        mask_index = components[1]
        if kind is not None and isinstance(mask_index, int) and mask_index < 0x80:
            return kind + (mask_index + 0x20) * 4
    if len(components) == 3 and components[0] == "ADBE Effect Parade":
        fx, param = components[1], components[2]
        if (
            isinstance(fx, int)
            and isinstance(param, int)
            and fx < 0x1F
            and param < 0x7F
        ):
            return fx * 0x80 + 0x27F + param
    if isinstance(tail, str) and tail in FIXED_STREAM_IDS:
        return FIXED_STREAM_IDS[tail]
    return path_hash(components)


# --------------------------------------------------------- ease and linear
def ease_curve(t: float) -> float:
    return (3.0 - (t + t)) * (t * t)


def ease_in_curve(t: float) -> float:
    t2 = t * t
    return (t2 + t2) - t2 * t


def ease_out_curve(t: float) -> float:
    t2 = t * t
    return (t2 - t2 * t) + t


def interpolate(
    t: float,
    tmin: float,
    tmax: float,
    v1: list[float],
    v2: list[float],
    curve: Callable[[float], float] | None = None,
) -> list[float]:
    """Shared body of linear, ease, easeIn and easeOut. Clamps `t` into the
    (sorted) time range, maps it to 0..1, applies the curve and lerps per
    element."""
    if tmin == tmax:
        u = 0.0
    else:
        lo = min(tmin, tmax)
        hi = max(tmin, tmax)
        c = lo if not lo < t else min(hi, t)
        u = (c - lo) / (hi - lo)
    if curve is not None:
        u = curve(u)
    n = max(len(v1), len(v2), 1)
    out = []
    for i in range(n):
        a = v1[i] if i < len(v1) else 0.0
        b = v2[i] if i < len(v2) else 1.0
        out.append((b - a) * u + a)
    return out


# -------------------------------------------------------------------- wiggle
def wiggle(
    freq: float,
    amp: float,
    octaves: float,
    amp_mult: float,
    t: float,
    value: list[float],
    prop_hash: int,
    seed: float,
) -> list[float]:
    """`wiggle()` on a value sampled at `t` (seconds). `prop_hash` is the
    property's path hash (unsigned), `seed` the current random seed (the
    layer index unless seedRandom() was called)."""
    octaves = min(10.0, octaves)
    out = list(value)
    for i in range(len(value)):
        vec = [
            float(prop_hash) / 7.3923 + 0.17312,
            float(i) / 2.5271 + seed * 0.3373 + 0.47512,
            (t + 0.761234) * freq + seed * 0.5123,
        ]
        k = i % 3
        vec[k], vec[2] = vec[2], vec[k]
        a = amp
        o = 0
        while float(o) < octaves:
            out[i] = a * noise3(vec[0], vec[1], vec[2]) + out[i]
            vec[k] = vec[k] + vec[k]
            o += 1
            a = a * amp_mult
    return out
