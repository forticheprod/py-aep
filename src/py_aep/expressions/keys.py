"""AE's evaluation of a plain numeric keyed stream, its value and velocity.

Measured on AE 2026 (473-case probe, both engines).

- Time is an integer tick count on the layer's timebase (a script time
  rounds half up to a tick).
- A LINEAR/LINEAR segment is `(v1 - v0) * (ticks / span_ticks) + v0`.
- Any other segment builds, per dimension, a cubic in (seconds, value)
  with ABSOLUTE handles - `(dt * inf, dt * inf * speed + v0)` on a BEZIER
  side, the `0.16666666667` chord fraction on a LINEAR side - and solves
  it with the cubic solver py_aep already uses for motion-path distance
  curves.
- The velocity of a stream that carries an expression is the one-tick
  forward difference of its values, times the timebase. Without an
  expression it is analytic: the segment slope on a LINEAR/LINEAR
  segment, the curve derivative otherwise, 0 on a HOLD and outside the
  keys. A key reports its outgoing segment, the last key its incoming one.

Spatial (motion-path) streams keep py_aep's own evaluation, which already
matches AE. Only their velocity is built here.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, cast

from ..enums.property import KeyframeInterpolationType as KIT
from ..resolvers.interpolation import (
    _cubic_1d,
    _distance_curve,
    _run_bounds,
    _run_splines,
    _segment_curve,
    _t_on_axis,
    spatial_location,
)
from . import time_format as ae_time

if TYPE_CHECKING:
    from typing import Callable

    from ..models.properties.keyframe import Keyframe
    from ..models.properties.property import Property

# A LINEAR side's handle, not 1/6 (bit-exact against AE 2026's values).
LINEAR_HANDLE = 0.16666666667

# AE's slope on a vertical tangent, where the curve's dx is under 1e-12.
_VERTICAL_SLOPE_EPS = 1e-12
_VERTICAL_SLOPE = 1e10


class Key:
    """One keyframe of a numeric stream, in stored units and layer ticks."""

    __slots__ = (
        "time_units",
        "value",
        "out_type",
        "in_type",
        "out_speed",
        "in_speed",
        "out_influence",
        "in_influence",
    )

    def __init__(self, kf: Keyframe) -> None:
        self.time_units = kf.time_units
        raw = cast("list[float] | float", kf._extract_raw_value())
        self.value = list(raw) if isinstance(raw, list) else [float(raw)]
        self.out_type = kf.out_interpolation_type
        self.in_type = kf.in_interpolation_type
        data = kf._ldat_item.kf_data
        n = len(self.value)
        self.out_speed = _per_dim(getattr(data, "out_speed", 0.0), n)
        self.in_speed = _per_dim(getattr(data, "in_speed", 0.0), n)
        self.out_influence = _per_dim(getattr(data, "out_influence", 0.0), n)
        self.in_influence = _per_dim(getattr(data, "in_influence", 0.0), n)


def _per_dim(raw: list[float] | float, n: int) -> list[float]:
    if isinstance(raw, list):
        vals = [float(x) for x in raw]
        return vals + [vals[0]] * (n - len(vals)) if vals else [0.0] * n
    return [float(raw)] * n


def supported(prop: Property) -> bool:
    """Whether `prop` is a keyed numeric stream this module evaluates."""
    kfs = prop.keyframes
    if len(kfs) < 1:
        return False
    if prop._has_motion_path or prop._color or prop._arbs is not None:
        return False
    if prop._parallel_kind() is not None or prop._separation_followers() is not None:
        return False
    raw = kfs[0]._extract_raw_value()
    if isinstance(raw, list):
        return all(isinstance(x, (int, float)) for x in raw)
    return isinstance(raw, (int, float))


def tick(prop: Property, time: float) -> tuple[int, float]:
    """`(tick, timebase)` of comp `time` on the owning layer's time axis."""
    ts = prop.keyframes[0]._timebase
    layer_time = prop._evaluated_layer_time(time)
    return ae_time.snap_tick(layer_time, ts), ts


class KeyList:
    """The keys of a stream, each built on first use."""

    def __init__(self, keyframes: list[Keyframe]) -> None:
        self.keyframes = keyframes
        self._built: dict[int, Key] = {}

    def __getitem__(self, i: int) -> Key:
        if i < 0:
            i += len(self.keyframes)
        key = self._built.get(i)
        if key is None:
            key = self._built[i] = Key(self.keyframes[i])
        return key


def segment_start(keys: list[Keyframe], tu: int) -> int:
    """Index of the key starting the segment that holds tick `tu`, the last
    key at or before it but never the last key."""
    lo = 0
    hi = len(keys) - 2
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if keys[mid].time_units <= tu:
            lo = mid
        else:
            hi = mid - 1
    return lo


def _curve(k0: Key, k1: Key, d: int, dt: float) -> list[tuple[float, float]]:
    """The (seconds, value) cubic of dimension `d` between two keys."""
    v0 = k0.value[d]
    v1 = k1.value[d]
    if k0.out_type == KIT.BEZIER:
        io = k0.out_influence[d]
        p1 = (dt * io + 0.0, dt * io * k0.out_speed[d] + v0)
    else:
        p1 = (dt * LINEAR_HANDLE, (v1 - v0) * LINEAR_HANDLE + v0)
    if k1.in_type == KIT.BEZIER:
        reach = -k1.in_influence[d] * dt
        p2 = (reach + dt, reach * k1.in_speed[d] + v1)
    else:
        p2 = (dt - dt * LINEAR_HANDLE, v1 - (v1 - v0) * LINEAR_HANDLE)
    return [(0.0, v0), p1, p2, (dt, v1)]


def value_at_tick(keys: KeyList, ts: float, tu: int) -> list[float]:
    kfs = keys.keyframes
    if tu <= kfs[0].time_units or len(kfs) == 1:
        return list(keys[0].value)
    if tu >= kfs[-1].time_units:
        return list(keys[-1].value)
    i = segment_start(kfs, tu)
    k0, k1 = keys[i], keys[i + 1]
    if tu == k0.time_units or k0.out_type == KIT.HOLD:
        return list(k0.value)
    if k1.in_type == KIT.HOLD:
        return list(k1.value)
    if k0.out_type == KIT.LINEAR and k1.in_type == KIT.LINEAR:
        ratio = float(tu - k0.time_units) / float(k1.time_units - k0.time_units)
        return [(b - a) * ratio + a for a, b in zip(k0.value, k1.value)]
    dt = float(k1.time_units - k0.time_units) / ts
    x = float(tu - k0.time_units) / ts
    out = []
    for d in range(len(k0.value)):
        curve = _curve(k0, k1, d, dt)
        y0, y1, y2, y3 = (p[1] for p in curve)
        if y0 == y1 == y2 == y3:
            out.append(y0)
            continue
        t = _t_on_axis(curve, 0, x)
        out.append(_cubic_1d(y0, y1, y2, y3, t))
    return out


def curve_derivative_1d(p0: float, p1: float, p2: float, p3: float, t: float) -> float:
    """`B'(t)` of one coordinate, in the order AE evaluates it."""
    d3 = (p0 - (p1 + p1)) + p2
    a = ((p1 - p2) * 3.0 - p0) + p3
    return ((a * t + d3 + d3) * t + (p1 - p0)) * 3.0


def _deriv_from_x(curve: list[tuple[float, float]], x: float) -> float:
    """`dy/dx` on a (seconds, value) cubic, saturated where it is vertical."""
    t = _t_on_axis(curve, 0, x)
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = curve
    dx = curve_derivative_1d(x0, x1, x2, x3, t)
    dy = curve_derivative_1d(y0, y1, y2, y3, t)
    if abs(dx) < _VERTICAL_SLOPE_EPS:
        return _VERTICAL_SLOPE if dy >= 0.0 else -_VERTICAL_SLOPE
    return dy / dx


def velocity_at_tick(keys: KeyList, ts: float, tu: int) -> list[float]:
    """Analytic velocity of a non-spatial stream at tick `tu`."""
    kfs = keys.keyframes
    n = len(keys[0].value)
    if tu < kfs[0].time_units or tu > kfs[-1].time_units or len(kfs) == 1:
        return [0.0] * n
    i = segment_start(kfs, tu)
    k0, k1 = keys[i], keys[i + 1]
    if KIT.HOLD in (k0.out_type, k1.in_type):
        return [0.0] * n
    dt = float(k1.time_units - k0.time_units) / ts
    if k0.out_type == KIT.LINEAR and k1.in_type == KIT.LINEAR:
        return [(b - a) / dt for a, b in zip(k0.value, k1.value)]
    # At a key AE reports the key's own speed, the stored one on a BEZIER
    # side, the segment slope on a LINEAR side.
    if tu == k0.time_units:
        if k0.out_type == KIT.BEZIER:
            return list(k0.out_speed)
        return [(b - a) / dt for a, b in zip(k0.value, k1.value)]
    if tu == k1.time_units:
        if k1.in_type == KIT.BEZIER:
            return list(k1.in_speed)
        return [(b - a) / dt for a, b in zip(k0.value, k1.value)]
    x = float(tu - k0.time_units) / ts
    return [_deriv_from_x(_curve(k0, k1, d, dt), x) for d in range(n)]


def forward_difference(
    values_at: Callable[[int], list[float]], tu: int, ts: float
) -> list[float]:
    """`(v(tu + 1) - v(tu)) * ts`, AE's velocity of an expression-driven stream."""
    v0 = values_at(tu)
    v1 = values_at(tu + 1)
    return [(b - a) * ts for a, b in zip(v0, v1)]


def spatial_velocity(prop: Property, time: float) -> tuple[list[float], float]:
    """Analytic `(velocity, speed)` of a motion path.

    The speed is the rate along the path, arc length over the span on a
    LINEAR/LINEAR run, the distance curve's slope otherwise, 0 on a HOLD
    and outside the keys. A key reports its outgoing segment, the last
    key its incoming one. The velocity is the path tangent scaled to that
    speed, so it is the zero vector where the tangent vanishes (a key of a
    straight segment) while the speed is not (AE 2026)."""
    kfs = prop.keyframes
    tu, ts = tick(prop, time)
    n = len(cast("list[float]", kfs[0]._stored_value))
    zero = [0.0] * n
    if len(kfs) < 2 or tu < kfs[0].time_units or tu > kfs[-1].time_units:
        return zero, 0.0
    left = segment_start(kfs, tu)
    k0, k1 = kfs[left], kfs[left + 1]
    if KIT.HOLD in (k0.out_interpolation_type, k1.in_interpolation_type):
        return zero, 0.0
    metric = prop._arc_metric
    start, end = _run_bounds(kfs, left)
    first, last = kfs[start], kfs[end]
    _, total = _run_splines(kfs, start, end, metric)
    span = float(last.time_units - first.time_units) / ts
    if (
        first.out_interpolation_type == KIT.LINEAR
        and last.in_interpolation_type == KIT.LINEAR
    ):
        speed = total / span * metric.speed_divisor
    elif tu == first.time_units and first.out_interpolation_type == KIT.BEZIER:
        # A BEZIER key reports its stored speed, 0 without an influence.
        data = first._ldat_item.kf_data
        speed = float(data.out_speed) if data.out_influence != 0.0 else 0.0
        speed *= metric.speed_divisor
    elif tu == last.time_units and last.in_interpolation_type == KIT.BEZIER:
        data = last._ldat_item.kf_data
        speed = float(data.in_speed) if data.in_influence != 0.0 else 0.0
        speed *= metric.speed_divisor
    else:
        curve = _distance_curve(
            span,
            total,
            first,
            last,
            first.out_interpolation_type,
            last.in_interpolation_type,
            metric.speed_divisor,
        )
        x = float(tu - first.time_units) / ts
        speed = _deriv_from_x(curve, x) * metric.speed_divisor
    if tu == kfs[-1].time_units:
        index, u = len(kfs) - 2, 1.0
    elif tu == k0.time_units:
        index, u = left, 0.0
    else:
        index, u = spatial_location(tu / ts, kfs, left, metric)
    p0, p1, p2, p3 = _segment_curve(kfs, index)
    tangent = [
        curve_derivative_1d(p0[d], p1[d], p2[d], p3[d], u) / 3.0 for d in range(n)
    ]
    group = prop.parent_property
    if group is not None and group.is_effect:
        # An effect point takes its direction in layer-normalised space, x
        # over the layer width, y and z over its height (AE 2026).
        layer = prop._containing_layer
        tangent = [tangent[0] / layer.width] + [c / layer.height for c in tangent[1:]]
    norm = math.sqrt(sum(c * c for c in tangent))
    if norm == 0.0:
        return tangent, speed
    return [(speed / norm) * c for c in tangent], speed
