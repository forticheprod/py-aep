"""Interpolation utilities for keyframe-based property evaluation.

Implements HOLD, LINEAR, and BEZIER interpolation for
`Property.value_at_time()`.  Pure Python with no external dependencies.

The temporal structure follows `lottie-web <https://github.com/airbnb/
lottie-web>`_, the industry-standard renderer for Lottie/bodymovin
animations exported from After Effects, with the numerics adjusted to
match AE's own output:

- **Temporal ease** uses a normalised [0, 1] -> [0, 1] cubic-bezier
  easing function (`BezierEasing`), whose curve parameter is solved in
  closed form (Cardano).
- **Spatial paths** follow AE's own arc-length model instead: an ease curve
  in (seconds, distance) space gives the distance travelled, and a spline
  fitted to the segment's sampled arc length turns it into the curve
  parameter (see `_ArcSpline`).
"""

from __future__ import annotations

import functools
import math
from typing import TYPE_CHECKING, NamedTuple, Optional, Tuple, cast

from py_aep.binary.ldat_chunks import ShapePoint
from py_aep.binary.misc_chunks import ShphChunk
from py_aep.enums import KeyframeInterpolationType
from py_aep.models.properties.parallel import ORIENTATION_KIND, SHAPE_KIND
from py_aep.models.properties.shape import Shape
from py_aep.resolvers.roto_bezier import (
    THIRD,
    _f4,
    bounds,
    invent_tensions,
    to_absolute,
    to_relative,
)
from py_aep.resolvers.transform import (
    _DEG2RAD,
    _RAD2DEG,
    Mat4,
    _turn,
    ordered_xyz_turns,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from ..models.properties.keyframe import Keyframe
    from ..models.properties.keyframe_ease import KeyframeEase
    from ..models.properties.parallel import ParallelKind
    from ..models.properties.property import Property

_DEFAULT_INFLUENCE = 100.0 / 6.0  # 16.6667 %


# ---------------------------------------------------------------------------
# BezierEasing
# ---------------------------------------------------------------------------
# A cached unit-square bezier easing function: given control points
# (cx1, cy1, cx2, cy2), maps x in [0,1] -> y in [0,1].
#
# The curve parameter is solved in CLOSED FORM, the way After Effects does it:
# the segment is rewritten in power basis and `a t^3 + b t^2 + c t + d = 0` is
# handed to a Cardano solver (the Numerical Recipes form, with
# Q = (A^2 - 3B)/9 and R = (2A^3 - 9AB + 27C)/54), after snapping to either
# endpoint within `_EPS`. This replaces an earlier sample-table + Newton port,
# which agreed with AE only to ~1e-5 in the parameter.

_EPS = 1e-10


def _bez_A(a1: float, a2: float) -> float:
    return 1.0 - 3.0 * a2 + 3.0 * a1


def _bez_B(a1: float, a2: float) -> float:
    return 3.0 * a2 - 6.0 * a1


def _bez_C(a1: float) -> float:
    return 3.0 * a1


def _calc_bezier(t: float, a1: float, a2: float) -> float:
    """Calculate bezier value at t for one axis (x or y)."""
    return ((_bez_A(a1, a2) * t + _bez_B(a1, a2)) * t + _bez_C(a1)) * t


def _solve_cubic(a: float, b: float, c: float, d: float) -> float | None:
    """The root of `a t^3 + b t^2 + c t + d` in [0, 1] that AE picks.

    Closed-form Cardano. The root preference order and its asymmetric
    bounds - the first root must be strictly inside [0, 1], the second may
    sit on either end - are AE's, and only tell the two apart on a
    non-monotonic curve.

    Returns `None` when no root lands in [0, 1]. AE's result is undefined
    there; that is a bug, not behaviour to copy.
    """
    if abs(a) >= _EPS:
        big_a = b / a
        q = (big_a * big_a - 3.0 * (c / a)) / 9.0
        r = (
            2.0 * big_a * big_a * big_a - 9.0 * big_a * (c / a) + 27.0 * (d / a)
        ) / 54.0
        third = big_a / 3.0
        q3 = q * q * q
        if q3 < r * r:
            # One real root. `sq +/- r` is strictly positive here, since
            # `q3 < r * r` rules out both terms vanishing together.
            sq = math.sqrt(r * r - q3)
            if r < 0.0:
                x = math.pow(sq - r, 1.0 / 3.0)
                return (q / x + x) - third
            x = math.pow(sq + r, 1.0 / 3.0)
            return (-x - q / x) - third
        if abs(q) < _EPS:
            return -third
        # Three real roots.
        theta = math.acos(r / math.sqrt(q3))
        scale = -2.0 * math.sqrt(q)
        first = math.cos(theta / 3.0) * scale - third
        if 0.0 < first < 1.0:
            return first
        second = math.cos((theta + 2.0 * math.pi) / 3.0) * scale - third
        if 0.0 <= second <= 1.0:
            return second
        root = math.cos((theta + 4.0 * math.pi) / 3.0) * scale - third
    else:
        # Degenerates to a quadratic (or a line).
        if abs(b) < _EPS:
            return -d / c if abs(c) >= _EPS else 0.0
        disc = c * c - 4.0 * b * d
        if disc < 0.0:
            return None
        if abs(disc) < _EPS:
            return -c / (2.0 * b)
        sq = math.sqrt(disc)
        # AE's numerically stable form: both branches yield 2d/q and q/2b.
        q_quad = (sq - c) if c <= 0.0 else -(sq + c)
        first = (2.0 * d) / q_quad
        root = q_quad / (2.0 * b)
        if 0.0 <= first <= 1.0:
            return first
    return root if 0.0 <= root <= 1.0 else None


class _BezierEasing:
    """Cached unit-square bezier easing function."""

    __slots__ = ("_cx1", "_cy1", "_cx2", "_cy2")

    def __init__(self, cx1: float, cy1: float, cx2: float, cy2: float) -> None:
        self._cx1 = cx1
        self._cy1 = cy1
        self._cx2 = cx2
        self._cy2 = cy2

    def get(self, x: float) -> float:
        """Map x in [0,1] to eased y in [0,1].

        As in AE, an `x` within `_EPS` of either end snaps to that end
        before any solving happens.
        """
        # The curve is the identity when both handles sit on the diagonal.
        if self._cx1 == self._cy1 and self._cx2 == self._cy2:
            return x
        if x < 0.0 or abs(x) < _EPS:
            u: float | None = 0.0
        elif x > 1.0 or abs(x - 1.0) < _EPS:
            u = 1.0
        else:
            u = _solve_cubic(
                _bez_A(self._cx1, self._cx2),
                _bez_B(self._cx1, self._cx2),
                _bez_C(self._cx1),
                -x,
            )
        # No root in [0, 1] means the curve does not reach `x`, which only
        # happens on a degenerate one. Fall back to the linear estimate
        # rather than to AE's undefined result.
        return _calc_bezier(x if u is None else u, self._cy1, self._cy2)


# Cache for easing functions (mirroring lottie-web's BezierFactory cache)
_easing_cache: dict[tuple[float, float, float, float], _BezierEasing] = {}


def _get_bezier_easing(cx1: float, cy1: float, cx2: float, cy2: float) -> _BezierEasing:
    """Get or create a cached BezierEasing instance."""
    key = (cx1, cy1, cx2, cy2)
    cached = _easing_cache.get(key)
    if cached is not None:
        return cached
    easing = _BezierEasing(cx1, cy1, cx2, cy2)
    _easing_cache[key] = easing
    return easing


def _value_handles(
    out_side: _Side, in_side: _Side, v0: float, v1: float, dt: float
) -> tuple[_Point2, _Point2]:
    """The inner control points of a temporal segment in (seconds, value).

    AE places an eased side's handle `influence` of the span along time at
    its speed, absolutely rather than as a fraction of `v1 - v0`, so keys
    holding the same value still bow (issue #225). A LINEAR side's handle
    sits `_LINEAR_HANDLE` of the way along the chord.
    """
    if out_side is None:
        p1 = (dt * _LINEAR_HANDLE, (v1 - v0) * _LINEAR_HANDLE + v0)
    else:
        speed, influence = out_side
        reach = dt * influence
        p1 = (reach, reach * speed + v0)
    if in_side is None:
        p2 = (dt - dt * _LINEAR_HANDLE, v1 - (v1 - v0) * _LINEAR_HANDLE)
    else:
        speed, influence = in_side
        reach = -influence * dt
        p2 = (reach + dt, reach * speed + v1)
    return p1, p2


def _eased_value(
    v0: float, v1: float, out_side: _Side, in_side: _Side, dt: float, x: float
) -> float:
    """One dimension of a temporal segment `x` seconds in, on the cubic of
    `_value_handles`."""
    p1, p2 = _value_handles(out_side, in_side, v0, v1, dt)
    if v0 == p1[1] == p2[1] == v1:
        return v0
    u = _t_on_axis([(0.0, v0), p1, p2, (dt, v1)], 0, x)
    return _cubic_1d(v0, p1[1], p2[1], v1, u)


def _lerp2(p: _Point2, q: _Point2, u: float) -> _Point2:
    return (p[0] + (q[0] - p[0]) * u, p[1] + (q[1] - p[1]) * u)


def _slope(p: _Point2, q: _Point2) -> float:
    return 0.0 if p[0] == q[0] else (q[1] - p[1]) / (q[0] - p[0])


def split_temporal_segment(
    v0: float, v1: float, out_side: _Side, in_side: _Side, dt: float, x: float
) -> list[tuple[float, float]]:
    """The sides a key added `x` seconds into a segment leaves.

    The segment's curve (`_value_handles`) is split by De Casteljau where it
    reaches `x`, so it stays as it was. Returns the `(speed, influence)` of
    the left key's out side, the new key's in and out sides and the right
    key's in side, each speed the slope of its handle and each influence a
    fraction of its half. An influence can exceed 1, and a vertical split
    point gets speed 0 and influence 0. Measured on AE 2026 `addKey`, which
    this reproduces to 65 ulps or better over 15 eased, LINEAR-to-BEZIER and
    stretched segments, and exactly where a LINEAR side turns BEZIER.
    """
    p0, p3 = (0.0, v0), (dt, v1)
    p1, p2 = _value_handles(out_side, in_side, v0, v1, dt)
    u = _t_on_axis([p0, p1, p2, p3], 0, x)
    a, b, c = _lerp2(p0, p1, u), _lerp2(p1, p2, u), _lerp2(p2, p3, u)
    d, e = _lerp2(a, b, u), _lerp2(b, c, u)
    m = _lerp2(d, e, u)
    return [
        (_slope(p0, a), a[0] / m[0]),
        (_slope(d, m), (m[0] - d[0]) / m[0]),
        (_slope(m, e), (e[0] - m[0]) / (dt - m[0])),
        (_slope(c, p3), (dt - c[0]) / (dt - m[0])),
    ]


# ---------------------------------------------------------------------------
# Spatial motion path - arc length
# ---------------------------------------------------------------------------
# A spatial property travels along its motion path at the pace its temporal
# ease sets, so evaluating one means finding the curve parameter at a given
# DISTANCE along the path. AE's positions are not those of the exact arc
# length: they sit up to ~0.01 px off the curve, even on a straight segment,
# whose parameter still eases in and out (AE 2026: a LINEAR 100 px segment
# over 5 s reports 26.6774826 at 1.333 s, where the line gives 26.6667).
# This module reproduces them with an arc-length model: each segment sampled
# `_ARC_SAMPLES` times, uniformly in the curve parameter, the straight chords
# between the samples summed, a bezier spline fitted through the
# (parameter * length, distance) samples with Schneider's algorithm (P. J.
# Schneider, "An Algorithm for Automatically Fitting Digitized Curves",
# Graphics Gems, 1990) to the property's stored arc accuracy, and that
# spline inverted.
#
# The model matches only as written. A straight segment's samples are
# symmetric, so the fitter's split points are near-ties that rounding
# decides, and a different split moves the result by up to 6e-3 px: AE
# itself reports (0,0)->(100,100) and (20,0)->(120,100) that far apart. As
# written, this reproduces both - and every sampled frame of the
# value_at_time fixtures - to 1e-12, so keep the products and sums in the
# order they are in.

_ARC_SAMPLES = 128
# The `tdb4` arc accuracy of a property stored in pixels, and the one a
# keyed normalized point (effect point, a footage layer's Anchor Point,
# layer-style point) stores: 6.25e-12, exactly this double in AE's files.
_DEFAULT_ARC_ACCURACY = 1e-4
NORMALIZED_ARC_ACCURACY = float.fromhex("0x1.b7cdfd9d7bdbcp-38")
# The fit's handle length for a two-sample run: 0.333333333333333, not 1/3 -
# the value that reproduces AE's sampled positions.
_FIT_THIRD = 0.333333333333333
# A LINEAR side's handle on an ease curve, as a fraction of the span on both
# axes: 0.16666666667, not 1/6, for the same reason.
_LINEAR_HANDLE = 0.16666666667
# Largest coordinate measured as is; a farther curve is fitted scaled down so
# its squared chords stay finite.
_HUGE_COORDINATE = 1e150

# Four control points of an N-dimensional cubic; tuples so a curve can key
# the spline cache.
_Curve = Tuple[Tuple[float, ...], ...]
_Point2 = Tuple[float, float]
# A temporal ease side, `(speed, influence)` with the influence a fraction of
# the span, or `None` for a LINEAR side.
_Side = Optional[Tuple[float, float]]


class ArcMetric(NamedTuple):
    """How AE measures one spatial property's motion path.

    AE measures a path in the property's STORED units, each dimension scaled
    by a per-property multiplier, and fits its arc spline to a per-property
    accuracy; both live in the property's `tdb4`. A layer's Position scales
    X by the composition's pixel aspect, so it measures in square pixels. A
    normalized point (stored as a fraction of the layer) scales X by the
    layer's width / height, so both axes measure in layer heights.
    """

    accuracy: float = _DEFAULT_ARC_ACCURACY
    # Per-dimension scale on a stored value before it is measured.
    multipliers: tuple[float, ...] = (1.0, 1.0, 1.0)
    # Reported / stored ratio per dimension, for a normalized point.
    divisors: tuple[float, ...] | None = None
    # Reported / stored ratio of a temporal ease speed.
    speed_divisor: float = 1.0


_DEFAULT_ARC_METRIC = ArcMetric()


def _cubic_1d(a: float, b: float, c: float, d: float, t: float) -> float:
    """One coordinate of a cubic bezier, evaluated the way AE evaluates it."""
    mt = 1.0 - t
    t2 = t * t
    return ((3.0 * b * t + mt * a) * mt + 3.0 * c * t2) * mt + t2 * t * d


def _cubic_point(curve: _Curve, t: float) -> list[float]:
    p0, p1, p2, p3 = curve
    return [_cubic_1d(p0[d], p1[d], p2[d], p3[d], t) for d in range(len(p0))]


def _spatial_curve(
    v0: list[float],
    v1: list[float],
    out_tangent: list[float],
    in_tangent: list[float],
) -> _Curve:
    """A spatial segment's control points, in reported units."""
    ndim = len(v0)
    return (
        tuple(v0),
        tuple(v0[d] + out_tangent[d] for d in range(ndim)),
        tuple(v1[d] + in_tangent[d] for d in range(ndim)),
        tuple(v1),
    )


def _measured(values: list[float], metric: ArcMetric) -> list[float]:
    """A reported vector in the space AE measures arc length in."""
    divisors = metric.divisors
    result = []
    for d, value in enumerate(values):
        if divisors is not None and d < len(divisors) and divisors[d]:
            value = value / divisors[d]
        result.append(metric.multipliers[d] * value)
    return result


def _measured_curve(
    v0: list[float],
    v1: list[float],
    out_tangent: list[float],
    in_tangent: list[float],
    metric: ArcMetric,
) -> _Curve:
    """A spatial segment's control points, in the space AE measures arc
    length in."""
    return _spatial_curve(
        _measured(v0, metric),
        _measured(v1, metric),
        _measured(out_tangent, metric),
        _measured(in_tangent, metric),
    )


def _arc_samples(curve: _Curve) -> tuple[list[_Point2], float]:
    """`(parameter, distance)` samples along `curve`, and its length."""
    p0 = curve[0]
    step = 1.0 / (_ARC_SAMPLES - 1)
    samples = [(0.0, 0.0)]
    previous: tuple[float, ...] | list[float] = p0
    total = 0.0
    t = step
    for _ in range(1, _ARC_SAMPLES):
        point = _cubic_point(curve, t)
        squared = 0.0
        for d in range(len(point)):
            delta = point[d] - previous[d]
            squared = squared + delta * delta
        total = math.sqrt(squared) + total
        samples.append((t, total))
        previous = point
        # Accumulated, not `i * step`: the samples' low bits steer the fit.
        t = t + step
    return samples, total


def _unit(x: float, y: float) -> _Point2:
    length = math.sqrt(x * x + y * y)
    if length == 0.0:
        return (x, y)
    inverse = 1.0 / length
    return (inverse * x, inverse * y)


def _fit_point(curve: list[_Point2], u: float) -> _Point2:
    p0, p1, p2, p3 = curve
    return (
        _cubic_1d(p0[0], p1[0], p2[0], p3[0], u),
        _cubic_1d(p0[1], p1[1], p2[1], p3[1], u),
    )


def _chord_parameters(points: list[_Point2], first: int, last: int) -> list[float]:
    """Schneider's chord-length parameterization of `points[first:last+1]`."""
    u = [0.0]
    for i in range(first + 1, last + 1):
        dx = points[i][0] - points[i - 1][0]
        dy = points[i][1] - points[i - 1][1]
        u.append(math.sqrt(dy * dy + dx * dx) + u[-1])
    inverse = 1.0 / u[-1] if u[-1] != 0.0 else 0.0
    return [inverse * value for value in u]


def _fit_bezier(
    points: list[_Point2],
    first: int,
    last: int,
    u: list[float],
    tangent_1: _Point2,
    tangent_2: _Point2,
) -> list[_Point2]:
    """Schneider's least-squares cubic through `points[first:last+1]`.

    Two departures from the published code, both needed to reproduce AE's
    sampled positions: a near-singular system is regularized against 1e-4
    rather than tested for exactly 0, and only a NEGATIVE handle length
    falls back to the Wu/Barsky heuristic.
    """
    p0 = points[first]
    p3 = points[last]
    c00 = c01 = c11 = x0 = x1 = 0.0
    for i, ui in enumerate(u):
        mu = 1.0 - ui
        u3 = ui * 3.0
        b1 = mu * mu * u3
        b2 = u3 * ui * mu
        a0x = tangent_1[0] * b1
        a0y = b1 * tangent_1[1]
        a1x = b2 * tangent_2[0]
        a1y = b2 * tangent_2[1]
        c00 += a0x * a0x + a0y * a0y
        c01 += a0x * a1x + a0y * a1y
        c11 += a1x * a1x + a1y * a1y
        b0 = mu * mu * mu
        b3 = ui * ui * ui
        point = points[first + i]
        tx = point[0] - (b1 * p0[0] + b0 * p0[0] + b2 * p3[0] + b3 * p3[0])
        ty = point[1] - (b1 * p0[1] + b0 * p0[1] + b2 * p3[1] + b3 * p3[1])
        x0 += a0x * tx + a0y * ty
        x1 += a1x * tx + ty * a1y
    det = c11 * c00 - c01 * c01
    if det < 1e-4:
        if det > -1e-4:
            det = c11 * c00 * 10.0 * 1e-4
        if det < 1e-4 and det > -1e-4:
            det = 1e-3
    alpha_l = (x0 * c11 - x1 * c01) / det
    alpha_r = (x1 * c00 - x0 * c01) / det
    if alpha_l < 0.0 or alpha_r < 0.0:
        dx = p3[0] - p0[0]
        dy = p3[1] - p0[1]
        alpha_l = alpha_r = math.sqrt(dx * dx + dy * dy) * _FIT_THIRD
    return [
        p0,
        (alpha_l * tangent_1[0] + p0[0], alpha_l * tangent_1[1] + p0[1]),
        (alpha_r * tangent_2[0] + p3[0], alpha_r * tangent_2[1] + p3[1]),
        p3,
    ]


def _fit_error(
    points: list[_Point2],
    first: int,
    last: int,
    curve: list[_Point2],
    u: list[float],
) -> tuple[float, int]:
    """The worst squared distance from `curve`, and where it is.

    A tie goes to the LATER sample, which is what decides the split on a
    symmetric run.
    """
    worst = 0.0
    split = (first + last + 1) // 2
    for i in range(first + 1, last):
        q = _fit_point(curve, u[i - first])
        dx = q[0] - points[i][0]
        dy = q[1] - points[i][1]
        squared = dy * dy + dx * dx
        if squared >= worst:
            worst = squared
            split = i
    return worst, split


def _fit_cubics(
    points: list[_Point2],
    first: int,
    last: int,
    tangent_1: _Point2,
    tangent_2: _Point2,
    error: float,
    knots: list[_Point2],
) -> None:
    """Fit `points[first:last+1]`, appending the cubics' control points.

    Schneider's fitter tries a few Newton reparameterizations before
    splitting, but only while the error is under the tolerance SQUARED. For
    every tolerance below 1 - all AE writes - that bound lies under the
    tolerance itself, so the fit always splits.
    """
    if last - first == 1:
        start = points[first]
        end = points[last]
        dx = end[0] - start[0]
        dy = end[1] - start[1]
        reach = math.sqrt(dx * dx + dy * dy) * _FIT_THIRD
        curve = [
            start,
            (reach * tangent_1[0] + start[0], reach * tangent_1[1] + start[1]),
            (reach * tangent_2[0] + end[0], reach * tangent_2[1] + end[1]),
            end,
        ]
    else:
        u = _chord_parameters(points, first, last)
        curve = _fit_bezier(points, first, last, u, tangent_1, tangent_2)
        worst, split = _fit_error(points, first, last, curve, u)
        if worst >= error:
            before, at, after = points[split - 1], points[split], points[split + 1]
            center = _unit(
                (before[0] - at[0] + (at[0] - after[0])) * 0.5,
                (before[1] - at[1] + (at[1] - after[1])) * 0.5,
            )
            _fit_cubics(points, first, split, tangent_1, center, error, knots)
            _fit_cubics(
                points, split, last, (-center[0], -center[1]), tangent_2, error, knots
            )
            return
    if not knots:
        knots.append(curve[0])
    knots.extend(curve[1:])


def _t_on_axis(curve: list[_Point2], axis: int, value: float) -> float:
    """The parameter at which `curve`'s `axis` coordinate reaches `value`.

    Snaps to either end within `_EPS`, and clamps outside them.
    """
    v0 = curve[0][axis]
    if v0 > value or abs(value - v0) < _EPS:
        return 0.0
    v3 = curve[3][axis]
    if value > v3 or abs(value - v3) < _EPS:
        return 1.0
    v1 = curve[1][axis]
    v2 = curve[2][axis]
    t = _solve_cubic(
        ((v1 - v2) * 3.0 - v0) + v3,
        ((v0 - (v1 + v1)) + v2) * 3.0,
        (v1 - v0) * 3.0,
        v0 - value,
    )
    # No root in [0, 1] only happens on a degenerate curve; AE's result is
    # undefined there, so take the linear estimate instead.
    return (value - v0) / (v3 - v0) if t is None else t


def _non_decreasing(curve: list[_Point2]) -> list[_Point2]:
    """Pull an overshooting handle back to the curve's range on the y axis.

    The handle is shortened along its own slope, not just clamped.
    """
    p0, p1, p2, p3 = curve
    if p3[1] < p1[1]:
        p1 = ((p3[1] - p0[1]) / (p1[1] - p0[1]) * (p1[0] - p0[0]) + p0[0], p3[1])
    if p2[1] < p0[1]:
        p2 = ((p3[1] - p0[1]) / (p3[1] - p2[1]) * (p2[0] - p3[0]) + p3[0], p0[1])
    return [p0, p1, p2, p3]


def _is_non_decreasing(curve: list[_Point2]) -> bool:
    y0, y1, y2, y3 = (point[1] for point in curve)
    return not (
        (y1 < y0 and abs(y1 - y0) >= _EPS)
        or (y3 < y1 and abs(y1 - y3) >= _EPS)
        or (y2 < y0 and abs(y2 - y0) >= _EPS)
        or (y3 < y2 and abs(y2 - y3) >= _EPS)
    )


class _ArcSpline:
    """AE's arc-length model of one spatial segment.

    Built from the segment's control points in measured units.
    """

    __slots__ = ("length", "_knots")

    def __init__(self, curve: _Curve, accuracy: float) -> None:
        # Squared chords overflow past ~1e154, which any f64 value can reach:
        # fit a scaled copy instead (arc length scales linearly, the squared
        # tolerance quadratically) and scale the distances back.
        reach = max(abs(c) for point in curve for c in point)
        scale = _HUGE_COORDINATE / reach if reach > _HUGE_COORDINATE else 1.0
        if scale != 1.0:
            curve = tuple(tuple(c * scale for c in point) for point in curve)
            accuracy = accuracy * scale * scale
        samples, self.length = _arc_samples(curve)
        points = [(self.length * t, s) for t, s in samples]
        last = len(points) - 1
        knots: list[_Point2] = []
        _fit_cubics(
            points,
            0,
            last,
            _unit(points[1][0] - points[0][0], points[1][1] - points[0][1]),
            _unit(
                points[last - 1][0] - points[last][0],
                points[last - 1][1] - points[last][1],
            ),
            accuracy,
            knots,
        )
        inverse = 1.0 / self.length if self.length != 0.0 else 0.0
        self._knots = [(inverse * x, y / scale) for x, y in knots[:-1]]
        self._knots.append((1.0, knots[-1][1] / scale))
        self.length = self.length / scale

    def parameter_at(self, distance: float) -> float:
        """The curve parameter `distance` along the segment."""
        knots = self._knots
        total = knots[-1][1]
        if distance < 0.0 or abs(distance) < _EPS:
            return 0.0
        if distance > total or abs(distance - total) < _EPS:
            return 1.0
        end = 3
        while end < len(knots):
            if abs(distance - knots[end][1]) < _EPS:
                return knots[end][0]
            if distance < knots[end][1]:
                break
            end += 3
        cubic = knots[end - 3 : end + 1]
        if not _is_non_decreasing(cubic):
            cubic = _non_decreasing(cubic)
        t = _t_on_axis(cubic, 1, distance)
        return _cubic_1d(cubic[0][0], cubic[1][0], cubic[2][0], cubic[3][0], t)


@functools.lru_cache(maxsize=1024)
def _arc_spline(curve: _Curve, accuracy: float) -> _ArcSpline:
    """A cached `_ArcSpline`: every evaluated frame rebuilds the same one."""
    return _ArcSpline(curve, accuracy)


def motion_path_length(
    v0: list[float],
    v1: list[float],
    out_tangent: list[float],
    in_tangent: list[float],
    metric: ArcMetric,
) -> float:
    """A spatial segment's arc length, in the units its ease speeds report."""
    curve = _measured_curve(v0, v1, out_tangent, in_tangent, metric)
    return _arc_spline(curve, metric.accuracy).length * metric.speed_divisor


def _distance_curve(
    duration: float,
    distance: float,
    kf_start: Keyframe,
    kf_end: Keyframe,
    out_type: KeyframeInterpolationType,
    in_type: KeyframeInterpolationType,
    speed_divisor: float,
) -> list[_Point2]:
    """The ease curve of a spatial span, in (seconds, distance).

    Absolute units, not a unit square: an eased side's handle reaches
    `influence * duration` along time at its stored speed, and a LINEAR
    side's sits `_LINEAR_HANDLE` along the chord whatever its stored ease
    (so it is not read: a LINEAR ease derives from the path's arc length).
    An overshooting handle is pulled back so the distance never reverses.
    """
    out_side = None
    if out_type != KeyframeInterpolationType.LINEAR:
        out_ease = kf_start.out_temporal_ease[0]
        out_side = (out_ease.speed / speed_divisor, out_ease.influence / 100.0)
    in_side = None
    if in_type != KeyframeInterpolationType.LINEAR:
        in_ease = kf_end.in_temporal_ease[0]
        in_side = (in_ease.speed / speed_divisor, in_ease.influence / 100.0)
    p1, p2 = _value_handles(out_side, in_side, 0.0, distance, duration)
    return _non_decreasing([(0.0, 0.0), p1, p2, (duration, distance)])


def _spatial_distance(
    ticks: int,
    distance: float,
    kf_start: Keyframe,
    kf_end: Keyframe,
    speed_divisor: float,
) -> float:
    """Distance travelled `ticks` into a spatial span.

    The span runs from `kf_start` to `kf_end`, a single segment or a whole
    roving run. HOLD on either side keeps it at the start. LINEAR on both
    sides the distance is the share of the span's ticks gone.
    """
    out_type = kf_start.out_interpolation_type
    in_type = kf_end.in_interpolation_type
    if KeyframeInterpolationType.HOLD in (out_type, in_type):
        return 0.0
    span = kf_end.time_units - kf_start.time_units
    if (
        out_type == KeyframeInterpolationType.LINEAR
        and in_type == KeyframeInterpolationType.LINEAR
    ):
        return float(ticks) / float(span) * distance
    elapsed = float(ticks) / kf_start._timebase
    duration = float(span) / kf_start._timebase
    curve = _distance_curve(
        duration, distance, kf_start, kf_end, out_type, in_type, speed_divisor
    )
    y0, y1, y2, y3 = (point[1] for point in curve)
    if y0 == y1 == y2 == y3:
        return y0
    t = _t_on_axis(curve, 0, elapsed)
    return _cubic_1d(y0, y1, y2, y3, t)


def split_spatial_path(
    v0: list[float],
    v1: list[float],
    out_tangent: list[float],
    in_tangent: list[float],
    u: float,
) -> tuple[list[float], list[float], list[float], list[float], list[float]]:
    """De Casteljau split of a spatial segment at parameter `u`.

    Returns `(left_out, new_in, split_point, new_out, right_in)` - the four
    tangents the two halves need, plus the point they meet at. Splitting the
    path is what lets a keyframe be inserted without moving the motion path.
    """
    ndim = len(v0)
    p0 = list(v0)
    p1 = [v0[d] + out_tangent[d] for d in range(ndim)]
    p2 = [v1[d] + in_tangent[d] for d in range(ndim)]
    p3 = list(v1)

    def lerp(a: list[float], b: list[float]) -> list[float]:
        return [a[d] + (b[d] - a[d]) * u for d in range(ndim)]

    a = lerp(p0, p1)
    b = lerp(p1, p2)
    c = lerp(p2, p3)
    d = lerp(a, b)
    e = lerp(b, c)
    split = lerp(d, e)
    return (
        [a[i] - p0[i] for i in range(ndim)],
        [d[i] - split[i] for i in range(ndim)],
        split,
        [e[i] - split[i] for i in range(ndim)],
        [c[i] - p3[i] for i in range(ndim)],
    )


def _tangents_are_zero(tangent: list[float] | None) -> bool:
    if tangent is None:
        return True
    return all(abs(x) < 1e-12 for x in tangent)


# ---------------------------------------------------------------------------
# Auto-bezier computation (same as original - needed for AEP binary data)
# ---------------------------------------------------------------------------


_AUTO_BEZIER_CHORD_SCALE = 1.0 / 6.0


def auto_spatial_tangents(
    values: list[list[float]], index: int
) -> tuple[list[float], list[float]]:
    """AE's auto-bezier spatial tangents for `values[index]`.

    The tangent is one sixth of the chord between the keyframe's two
    neighbours, applied symmetrically: `in = -out`. An endpoint uses the
    chord to its single neighbour, and still gets both tangents. A lone
    keyframe gets zeros.

    Measured on AE 2018 (a five-key diamond, every tangent matching) and on
    AE 2026 with deliberately uneven time spacing, which rules out the
    time-weighted variant this used to implement - that agrees with AE only
    when the neighbours are equidistant in time.

    The result is expressed in whatever space `values` are in, so callers
    working in raw chunk units and callers working in resolved units both
    get a self-consistent answer.

    Returns:
        An `(out_tangent, in_tangent)` pair.
    """
    ndim = len(values[index])
    zero = [0.0] * ndim
    if len(values) < 2:
        return zero, list(zero)
    low = values[index - 1] if index > 0 else values[index]
    high = values[index + 1] if index < len(values) - 1 else values[index]
    out_tangent = [(high[d] - low[d]) * _AUTO_BEZIER_CHORD_SCALE for d in range(ndim)]
    return out_tangent, [-component for component in out_tangent]


def auto_temporal_speeds(
    values: list[list[float]], times: list[float], index: int
) -> tuple[list[float], list[float]]:
    """AE's auto-bezier temporal speeds for `values[index]`, per dimension.

    An interior keyframe takes the through-slope across its neighbours on
    both sides. An endpoint takes the slope of its single segment on the
    inward side and zero on the outward side. Influence is always
    `_DEFAULT_INFLUENCE`.

    Multi-dimensional properties get a per-dimension slope (measured on AE
    2026: 2-D Scale 100->200->400 / 100->120->150 yields speeds 150 and 25).

    Returns:
        An `(in_speeds, out_speeds)` pair, one entry per dimension.
    """
    ndim = len(values[index])
    zero = [0.0] * ndim
    count = len(values)
    if count < 2:
        return list(zero), list(zero)

    def slope(lo: int, hi: int) -> list[float]:
        span = times[hi] - times[lo]
        if span <= 0:
            return [0.0] * ndim
        return [(values[hi][d] - values[lo][d]) / span for d in range(ndim)]

    if index == 0:
        return list(zero), slope(0, 1)
    if index == count - 1:
        return slope(count - 2, count - 1), list(zero)
    through = slope(index - 1, index + 1)
    return through, list(through)


def _progress_easing(
    out_ease: KeyframeEase | None,
    in_ease: KeyframeEase | None,
    *,
    out_linear: bool = False,
    in_linear: bool = False,
) -> _BezierEasing | None:
    """Ease curve mapping a time fraction to a progress fraction, for eases
    whose speed is dimensionless (1 = the chord slope, see
    `_single_progress`). `None` means "no explicit ease", i.e. constant
    progress.
    """
    if out_ease is None or in_ease is None:
        return None
    if out_ease.influence <= 0 and in_ease.influence <= 0:
        return None

    out_inf_frac = out_ease.influence / 100.0
    in_inf_frac = in_ease.influence / 100.0

    cx1 = out_inf_frac
    cy1 = out_ease.speed * out_inf_frac
    cx2 = 1.0 - in_inf_frac
    cy2 = 1.0 - in_ease.speed * in_inf_frac

    # A LINEAR side carries no ease: its handle sits on the diagonal, so
    # progress advances at a constant rate on that side. The side's
    # interpolation type governs the EASE only - the path itself always
    # follows the spatial tangents (AE 2026).
    if out_linear:
        cy1 = cx1
    if in_linear:
        cy2 = cx2

    # Between two eased sides, a handle that reaches past the unit square is
    # shortened ALONG ITS OWN SLOPE, which keeps the speed the user asked for
    # and spends influence instead (AE 2026: Orientation eases at speed 5 to
    # 200 against an eased far side). Facing a LINEAR side it is kept and
    # the progress overshoots instead: an Orientation eased at speed 50 /
    # influence 50 % into a LINEAR key reads [203.94, 60.25, 293.25] 0.125 s
    # in - about 2.9 times the way - and a mask path bows past its end shape
    # the same way (AE 2026).
    if not (out_linear or in_linear):
        if cy1 > 1.0:
            cx1, cy1 = cx1 / cy1, 1.0
        elif cy1 < 0.0:
            cy1 = 0.0
        if cy2 < 0.0:
            cx2, cy2 = 1.0 - (1.0 - cx2) / (1.0 - cy2), 0.0
        elif cy2 > 1.0:
            cy2 = 1.0

    return _get_bezier_easing(cx1, cy1, cx2, cy2)


def roving_keyframe_times(
    keyframes: list[Keyframe], metric: ArcMetric
) -> dict[int, int]:
    """Time units for every roving keyframe, spaced along the motion path.

    A roving keyframe's time is derived, not stored: AE places it where the
    enclosing anchors' eased span has travelled the path up to it. The
    anchors' ease applies ONCE across the whole run, so the time is read
    off the same (seconds, distance) curve the run's value is evaluated on,
    then rounded half up to the layer's units - truncated instead when both
    anchors are LINEAR, whose time is computed in units directly. Each
    result is clamped so the run keeps one unit per keyframe inside its
    anchors.

    The spacing follows the length of the actual curve, not the chord
    between keyframes - measured on AE 2026 with one segment bowed by +/-400 px
    tangents, where chord length predicts 0.667 s and AE produced 2.2205 s.
    A 4-point run over 8 s with 0/80 ease on both anchors puts the two
    roving keys at 3.54484 and 4.308594.

    Returns:
        A `{keyframe index: time units}` mapping covering only the roving
        keyframes that sit between two anchors. Units count LAYER time, so
        a stretched layer needs no further conversion.
    """
    result: dict[int, int] = {}
    # The first and last keys bound a run even when flagged roving: removing
    # the first anchor leaves the flag on the key that becomes first, and AE
    # 2026 keeps it there and times the run from that key.
    final = len(keyframes) - 1
    anchors = [i for i, kf in enumerate(keyframes) if not kf.roving or i in (0, final)]
    if len(anchors) < 2:
        return result
    for start, end in zip(anchors, anchors[1:]):
        if end - start < 2:
            continue
        if not all(
            isinstance(keyframes[i]._stored_value, list) for i in range(start, end + 1)
        ):
            continue
        splines, total = _run_splines(keyframes, start, end, metric)
        if total <= 0:
            continue
        first = keyframes[start]
        last = keyframes[end]
        units0 = first.time_units
        units1 = last.time_units
        out_type = first.out_interpolation_type
        in_type = last.in_interpolation_type
        # HOLD on either anchor keeps the whole run at its start.
        held = KeyframeInterpolationType.HOLD in (out_type, in_type)
        # The anchors' ease curve is the run's, shared by all its keys.
        curve: list[_Point2] | None = None
        timebase = 0.0
        if not held and not (
            out_type == KeyframeInterpolationType.LINEAR
            and in_type == KeyframeInterpolationType.LINEAR
        ):
            timebase = first._timebase
            curve = _distance_curve(
                (units1 - units0) / timebase,
                total,
                first,
                last,
                out_type,
                in_type,
                metric.speed_divisor,
            )
        travelled = 0.0
        for index in range(start + 1, end):
            travelled += splines[index - start - 1].length
            units = (
                units0
                if held
                else _roving_units(curve, timebase, units0, units1, travelled, total)
            )
            result[index] = min(
                max(units, units0 + index - start), units1 - (end - index)
            )
    return result


def _roving_units(
    curve: list[_Point2] | None,
    timebase: float,
    units0: int,
    units1: int,
    travelled: float,
    total: float,
) -> int:
    """The time unit at which a roving run has travelled `travelled`, read
    off the run's ease `curve` (`None` when both anchors are LINEAR)."""
    if curve is None:
        return int((units1 - units0) * (travelled / total) + units0)
    t = _t_on_axis(curve, 1, travelled)
    seconds = _cubic_1d(curve[0][0], curve[1][0], curve[2][0], curve[3][0], t)
    return units0 + math.floor(timebase * seconds + 0.5)


def _spatial_tangents(
    keyframes: list[Keyframe], first: int, last: int
) -> dict[int, tuple[list[float], list[float]]]:
    """The `(out, in)` spatial tangents of `keyframes[first]` to
    `keyframes[last]`, by index, auto-bezier ones derived.

    An auto-bezier keyframe's stored tangents are NOT used even when they
    are non-zero: AE recomputes them from the flag and ignores what is on
    disk, so its own files legitimately carry stale values. Only the keys
    asked for (and an auto-bezier key's neighbours) are read: evaluating
    one segment must not walk every keyframe of a long track.
    """
    result: dict[int, tuple[list[float], list[float]]] = {}
    for i in range(first, last + 1):
        kf = keyframes[i]
        if kf.spatial_auto_bezier:
            low = max(i - 1, 0)
            window = [
                cast("list[float]", k._stored_value) for k in keyframes[low : i + 2]
            ]
            result[i] = auto_spatial_tangents(window, i - low)
            continue
        zero = [0.0] * len(cast("list[float]", kf._stored_value))
        result[i] = (kf.out_spatial_tangent or zero, kf.in_spatial_tangent or zero)
    return result


def _segment_spline(
    keyframes: list[Keyframe],
    index: int,
    tangents: dict[int, tuple[list[float], list[float]]],
    metric: ArcMetric,
) -> _ArcSpline:
    """The arc spline of the segment from `keyframes[index]` to the next."""
    prop = keyframes[index]._property
    if prop is not None and prop._effect_scale is not None:
        # Measured on the stored fractions of the layer.
        parts = []
        for part in _file_segment(keyframes, index, tangents):
            parts.append([metric.multipliers[d] * v for d, v in enumerate(part)])
        curve = _spatial_curve(parts[0], parts[1], parts[2], parts[3])
        return _arc_spline(curve, metric.accuracy)
    curve = _measured_curve(
        cast("list[float]", keyframes[index]._stored_value),
        cast("list[float]", keyframes[index + 1]._stored_value),
        tangents[index][0],
        tangents[index + 1][1],
        metric,
    )
    return _arc_spline(curve, metric.accuracy)


def _file_segment(
    keyframes: list[Keyframe],
    index: int,
    tangents: dict[int, tuple[list[float], list[float]]],
) -> list[list[float]]:
    """`[start, end, out tangent, in tangent]` of the segment from
    `keyframes[index]`, in the file's units, fractions of the layer for an
    effect point."""
    k0 = keyframes[index]
    k1 = keyframes[index + 1]
    prop = cast("Property", k0._property)
    if k0.spatial_auto_bezier:
        out_tangent = prop._apply_effect_scale(tangents[index][0], invert=True)
    else:
        out_tangent = list(k0._ldat_item.kf_data.out_spatial_tangents)
    if k1.spatial_auto_bezier:
        in_tangent = prop._apply_effect_scale(tangents[index + 1][1], invert=True)
    else:
        in_tangent = list(k1._ldat_item.kf_data.in_spatial_tangents)
    return [
        list(cast("list[float]", k0._raw_value)),
        list(cast("list[float]", k1._raw_value)),
        out_tangent,
        in_tangent,
    ]


def segment_file_curve(keyframes: list[Keyframe], index: int) -> _Curve:
    """The control points of the segment from `keyframes[index]` in the
    file's units: an effect point's fractions of the layer, which AE
    evaluates before it scales the result to pixels (AE 2026), else the
    reported units."""
    prop = keyframes[index]._property
    if prop is None or prop._effect_scale is None:
        return _segment_curve(keyframes, index)
    tangents = _spatial_tangents(keyframes, index, index + 1)
    parts = _file_segment(keyframes, index, tangents)
    return _spatial_curve(parts[0], parts[1], parts[2], parts[3])


def _run_splines(
    keyframes: list[Keyframe], start: int, end: int, metric: ArcMetric
) -> tuple[list[_ArcSpline], float]:
    """The arc splines of the segments from `keyframes[start]` to
    `keyframes[end]`, and their total length (summed left to right)."""
    tangents = _spatial_tangents(keyframes, start, end)
    splines = [
        _segment_spline(keyframes, i, tangents, metric) for i in range(start, end)
    ]
    total = 0.0
    for spline in splines:
        total += spline.length
    return splines, total


def _segment_curve(keyframes: list[Keyframe], index: int) -> _Curve:
    """The control points of the segment from `keyframes[index]` to the
    next, in reported units."""
    tangents = _spatial_tangents(keyframes, index, index + 1)
    return _spatial_curve(
        cast("list[float]", keyframes[index]._stored_value),
        cast("list[float]", keyframes[index + 1]._stored_value),
        tangents[index][0],
        tangents[index + 1][1],
    )


def auto_path_speed(keyframes: list[Keyframe], index: int, metric: ArcMetric) -> float:
    """AE's temporal auto-bezier speed for `keyframes[index]` on a motion path.

    One speed along the path, not one per dimension: the arc distance
    between the neighbouring anchors (roving keys skipped) over their time
    span - at either end, the single segment's. AE derives it rather than
    storing it: its own files hold speed 0 and influence 0 there (AE 2026,
    three auto-bezier keys on Position).
    """
    low = _run_bounds(keyframes, index - 1)[0] if index > 0 else index
    high = _run_bounds(keyframes, index)[1] if index < len(keyframes) - 1 else index
    return _path_speed(keyframes, low, high, metric)


def linear_path_speed(
    keyframes: list[Keyframe], index: int, metric: ArcMetric
) -> float:
    """The speed AE reports for a LINEAR side of the segment that starts at
    `keyframes[index]` on a motion path.

    The arc length - not the chord - over the time span, taken across the
    whole roving run the segment belongs to (measured on AE 2026: a LINEAR
    segment bowed by its tangents reports 263.41 where the chord gives 200,
    one with coincident keys but non-zero tangents 188.63, and every side
    of a roving run the run's length over its span).
    """
    return _path_speed(keyframes, *_run_bounds(keyframes, index), metric)


def _run_bounds(keyframes: list[Keyframe], left: int) -> tuple[int, int]:
    """The anchors enclosing the segment that starts at `keyframes[left]`:
    the ends of the roving run it belongs to."""
    start = left
    end = left + 1
    while start > 0 and keyframes[start].roving:
        start -= 1
    while end < len(keyframes) - 1 and keyframes[end].roving:
        end += 1
    return start, end


def _path_speed(
    keyframes: list[Keyframe], low: int, high: int, metric: ArcMetric
) -> float:
    """The arc distance from `keyframes[low]` to `keyframes[high]` over their
    time span, in the units ease speeds report."""
    span = keyframes[high]._layer_time - keyframes[low]._layer_time
    if span <= 0:
        return 0.0
    _, distance = _run_splines(keyframes, low, high, metric)
    return distance / span * metric.speed_divisor


def spatial_location(
    time: float,
    keyframes: list[Keyframe],
    left: int,
    metric: ArcMetric,
) -> tuple[int, float]:
    """Where a motion path is at `time`: a segment and its curve parameter.

    `time` is in the owning layer's seconds, strictly inside the segment
    starting at `keyframes[left]`. A roving keyframe is not an ease
    boundary: AE eases a whole roving run once, between its anchors, and
    walks the run's segments by distance - so the segment returned can be
    another one of the run. Easing each sub-segment on its own instead (with
    the per-segment speeds AE leaves on the roving keys) is 99 px out on
    the measured 4-point fixture.

    Returns:
        `(index, u)`: the segment starting at `keyframes[index]`, and the
        curve parameter along it.
    """
    start, end = _run_bounds(keyframes, left)
    splines, total = _run_splines(keyframes, start, end, metric)
    first = keyframes[start]
    last = keyframes[end]
    # At the tick the time falls on, half up (AE 2026).
    ticks = math.floor(time * first._timebase + 0.5) - first.time_units
    distance = _spatial_distance(ticks, total, first, last, metric.speed_divisor)
    index = 0
    while index < len(splines) - 1 and distance > splines[index].length:
        distance -= splines[index].length
        index += 1
    return start + index, splines[index].parameter_at(distance)


def motion_path_direction(
    time: float, keyframes: list[Keyframe], metric: ArcMetric
) -> list[float] | None:
    """The direction a motion path heads at `time`, in layer seconds.

    What auto-orientation along a path follows. At a keyframe it is the
    outgoing segment's start, before the first key the first segment's
    start and past the last the last segment's end (measured on AE 2026).
    `None` without a path to follow, and inside a held segment: AE 2026
    turns a layer whose current segment starts on a HOLD key not at all,
    while past the last key it still follows the last segment.
    """
    # Every keyframe of a property holds the same kind of value.
    if len(keyframes) < 2 or not isinstance(keyframes[0]._stored_value, list):
        return None
    last = len(keyframes) - 2
    if time >= keyframes[-1]._layer_time:
        index, u = last, 1.0
    else:
        index = 0
        while index < last and keyframes[index + 1]._layer_time <= time:
            index += 1
        if time <= keyframes[index]._layer_time:
            u = 0.0
        else:
            index, u = spatial_location(time, keyframes, index, metric)
        if keyframes[index].out_interpolation_type == KeyframeInterpolationType.HOLD:
            return None
    p0, p1, p2, p3 = _segment_curve(keyframes, index)
    mt = 1 - u
    direction = [
        3 * mt * mt * (p1[d] - p0[d])
        + 6 * mt * u * (p2[d] - p1[d])
        + 3 * u * u * (p3[d] - p2[d])
        for d in range(len(p0))
    ]
    # A handle of zero length stalls the curve at its end: the path then
    # heads toward the next control point along.
    fallbacks = ((p2, p0), (p3, p0)) if u < 0.5 else ((p3, p1), (p3, p0))
    for head, tail in fallbacks:
        if any(abs(c) > 1e-9 for c in direction):
            break
        direction = [head[d] - tail[d] for d in range(len(p0))]
    return direction


# ---------------------------------------------------------------------------
# Single-progress value kinds: paths and Orientation
# ---------------------------------------------------------------------------
# A mask / shape path and an Orientation keyframe carry ONE ease per side
# (their value has no per-component speed to ease against), and AE drives
# the whole value along that single progress. Measured on AE 2026 across
# LINEAR, eased, asymmetric and mixed LINEAR/BEZIER key pairs: a path and
# an Orientation with the same ease yield the same progress curve, and
# every ease AE writes for these kinds stores a speed of 0.


def _single_progress(
    kf_left: Keyframe,
    kf_right: Keyframe,
    time: float,
    t0: float,
    t1: float,
) -> float:
    """The eased 0-1 parameter AE drives a path segment with, see
    `_orientation_progress` for an Orientation.

    These values have no scalar magnitude for a speed to be a rate OF, so
    a stored ease speed is dimensionless: 1 means the chord slope, which
    is exactly what AE reports for a LINEAR side. Unit time against unit
    arc length says exactly that, and leaves the handle at
    `speed * influence` - measured on AE 2026, where normalizing against
    the rotation arc instead is 33 degrees out on a 40 deg/s Orientation
    ease.

    Args:
        kf_left: The keyframe starting the segment.
        kf_right: The keyframe ending it.
        time: Evaluation time, in the owning layer's seconds.
        t0: `kf_left`'s layer time.
        t1: `kf_right`'s layer time.
    """
    # Bound to locals: `in/out_temporal_ease` re-derives its list on every
    # read, and this runs once per interpolated frame.
    out_ease = kf_left.out_temporal_ease
    in_ease = kf_right.in_temporal_ease
    easing = _progress_easing(
        out_ease[0] if out_ease else None,
        in_ease[0] if in_ease else None,
        out_linear=kf_left.out_interpolation_type == KeyframeInterpolationType.LINEAR,
        in_linear=kf_right.in_interpolation_type == KeyframeInterpolationType.LINEAR,
    )
    x = (time - t0) / (t1 - t0)
    return easing.get(x) if easing is not None else x


def _orientation_progress(kf_left: Keyframe, kf_right: Keyframe, time: float) -> float:
    """The 0-1 parameter AE blends an Orientation segment by (AE 2026).

    It is a distance along the segment over its length, the length being
    the span in seconds. LINEAR on both sides it is the share of the span's
    ticks gone. Otherwise it comes off one cubic in (seconds, distance), a
    stored speed being the slope of the progress, 1 for the chord, and the
    handles of a BEZIER side on each end kept within the length.
    """
    timebase = kf_left._timebase
    span = kf_right.time_units - kf_left.time_units
    ticks = math.floor(time * timebase + 0.5) - kf_left.time_units
    length = float(span) / timebase
    bezier = KeyframeInterpolationType.BEZIER
    out_bezier = kf_left.out_interpolation_type == bezier
    in_bezier = kf_right.in_interpolation_type == bezier
    if not out_bezier and not in_bezier:
        return float(ticks) / float(span) * length / length
    out_side = None
    if out_bezier:
        out_side = kf_left.out_temporal_ease[0]._stored(1.0)
    in_side = None
    if in_bezier:
        in_side = kf_right.in_temporal_ease[0]._stored(1.0)
    p1, p2 = _value_handles(out_side, in_side, 0.0, length, length)
    if out_side is not None and in_side is not None:
        if p2[1] < 0.0:
            p2 = ((p2[0] - length) * (length / (length - p2[1])) + length, 0.0)
        if length < p1[1]:
            p1 = (p1[0] * (length / p1[1]), length)
    curve = [(0.0, 0.0), p1, p2, (length, length)]
    u = _t_on_axis(curve, 0, float(ticks) / timebase)
    return _cubic_1d(0.0, p1[1], p2[1], length, u) / length


def _wrapped(degrees: float) -> float:
    """`degrees` taken into [0, 360)."""
    turn = math.fmod(degrees, 360.0)
    return turn + 360.0 if turn < 0.0 else turn


def euler_to_quaternion(angles: list[float]) -> tuple[float, float, float, float]:
    """Orientation angles in degrees as a quaternion `(x, y, z, w)`.

    As After Effects takes it (AE 2026), each angle wrapped into [0, 360),
    the turns about X, Y then Z that `build_local_matrix` applies an
    Orientation with, and that matrix read as a quaternion in AE's
    transposed layout.
    """
    turns = [_wrapped(angle) * _DEG2RAD for angle in angles[:3]]
    m = _turn(Mat4.identity(), turns)
    a = [m[k % 4][k // 4] for k in range(16)]
    trace = a[0] + a[5] + a[10]
    if 0.0 < trace:
        s = math.sqrt(trace + 1.0)
        f = 0.5 / s
        return ((a[6] - a[9]) * f, (a[8] - a[2]) * f, (a[1] - a[4]) * f, s * 0.5)
    # The largest diagonal term decides which component to take first.
    i = 1 if a[0] < a[5] else 0
    if a[i * 5] < a[10]:
        i = 2
    j = (i + 1) % 3
    k = (j + 1) % 3
    s = math.sqrt((a[i * 5] - (a[k * 5] + a[j * 5])) + 1.0)
    f = 0.5 / s
    q = [0.0, 0.0, 0.0, 0.0]
    q[i] = s * 0.5
    q[j] = (a[i + j * 4] + a[j + i * 4]) * f
    q[k] = (a[i + k * 4] + a[k + i * 4]) * f
    q[3] = (a[k + j * 4] - a[j + k * 4]) * f
    return (q[0], q[1], q[2], q[3])


def quaternion_to_euler(q: tuple[float, float, float, float]) -> list[float]:
    """The Orientation angles of `q`, in degrees wrapped into [0, 360).

    As After Effects reads them (AE 2026), the angles of the quaternion's
    rotation matrix, see `ordered_xyz_turns`. An angle within 1e-12 of 0 is 0, and a
    rotation that runs backwards past zero reads as its positive equivalent,
    a Z orientation eased from 10 to 350 reads 357.5, not -2.5.
    """
    x, y, z, w = q
    xx = x * x
    yy = y * y
    zz = z * z
    ww = w * w
    m4 = 2.0 * (x * y - w * z)
    m5 = ((yy - xx) - zz) + ww
    m6 = 2.0 * (w * x + z * y)
    m8 = 2.0 * (w * y + z * x)
    m9 = 2.0 * (z * y - w * x)
    m10 = ((-xx - yy) + zz) + ww
    turn_x, turn_y, turn_z = ordered_xyz_turns(
        [
            [((xx - yy) - zz) + ww, 2.0 * (w * z + x * y), 2.0 * (z * x - w * y)],
            [m4, m5, m6],
            [m8, m9, m10],
        ]
    )
    angles = []
    for turn in (turn_x, turn_y, turn_z):
        degrees = turn * _RAD2DEG
        if -1e-12 < degrees < 1e-12:
            degrees = 0.0
        angles.append(_wrapped(degrees))
    return angles


# Two quaternion components closer than this, or a millionth of a millionth
# of the larger, count as equal.
_QUATERNION_EPSILON = 1.000088900582341e-12


def _same_component(a: float, b: float) -> bool:
    low, high = (b, a) if b < a else (a, b)
    if high < 0.0:
        low, high = -high, -low
    return high - low < max(high * 1e-12, _QUATERNION_EPSILON)


def slerp_orientation(
    start: list[float], end: list[float], progress: float
) -> list[float]:
    """Interpolate two Orientation values the way After Effects does.

    AE turns both ends into quaternions, takes the shortest arc between
    them and reads it at `progress` - NOT a per-axis blend of the angles.
    `[0,0,0]` to `[45,90,30]` reads `[22.0832, 42.8194, 22.0832]` at the
    midpoint, where a per-axis blend would give `[22.5, 45, 15]`. The
    steps, their order and their thresholds are AE's, for its rounding
    (AE 2026, to the last bit). Within 1e-5 of the same rotation the arc
    is blended linearly.
    """
    q0 = euler_to_quaternion(start)
    q1 = euler_to_quaternion(end)
    if all(_same_component(a, b) for a, b in zip(q0, q1)):
        return quaternion_to_euler(q0)
    dot = q0[0] * q1[0] + q0[1] * q1[1] + q0[2] * q1[2] + q0[3] * q1[3]
    s0 = 1.0 - progress
    s1 = progress
    if 1e-05 < 1.0 - abs(dot):
        theta = math.acos(abs(dot))
        inv = 1.0 / math.sin(theta)
        s0 = math.sin(s0 * theta) * inv
        s1 = math.sin(theta * progress) * inv
    if dot < 0.0:
        s1 = -s1
    return quaternion_to_euler(
        (
            s1 * q1[0] + s0 * q0[0],
            s1 * q1[1] + s0 * q0[1],
            s1 * q1[2] + s0 * q0[2],
            s1 * q1[3] + s0 * q0[3],
        )
    )


# AE treats a handle within this of its vertex as none when it splits a
# segment, about 5.4e-4 (or a millionth of the coordinate when larger).
_SPLIT_NEAR = 0.0005369186401367188

# The side of the square a path is blended in, as box-relative points.
_BLEND_RECT = (0.0, 0.0, 16.0, 16.0)


def _near(a: float, b: float) -> bool:
    low, high = min(a, b), max(a, b)
    if high < 0:
        low, high = -high, -low
    return max(high * 1e-6, _SPLIT_NEAR) > high - low


def _midpoint(a: Sequence[float], b: Sequence[float]) -> list[float]:
    return [(a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5]


def _split_segment(
    points: list[list[float]], segment: int, is_open: bool, tensions: list[float]
) -> None:
    """Add a vertex halfway along `segment`, by de Casteljau at 0.5.

    A segment whose handles both sit on their vertices stays straight, the
    new vertex getting no handles. A new RotoBezier tension is the mean of the
    tensions on either side of the new vertex.
    """
    count = len(points)
    i = segment * 3
    p0, p1, p2 = points[i], points[i + 1], points[i + 2]
    p3 = points[i + 3 if i + 3 != count else 0]
    l1, m, r2 = _midpoint(p0, p1), _midpoint(p1, p2), _midpoint(p2, p3)
    l2, r1 = _midpoint(l1, m), _midpoint(m, r2)
    c = _midpoint(l2, r1)
    five = [[_f4(x), _f4(y)] for x, y in (l1, l2, c, r1, r2)]
    straight = (
        _near(p0[0], p1[0])
        and _near(p0[1], p1[1])
        and _near(p3[0], p2[0])
        and _near(p3[1], p2[1])
    )
    points[i + 1] = five[0]
    points[i + 2] = five[4]
    points[i + 2 : i + 2] = [five[2]] * 3 if straight else five[1:4]
    if not tensions:
        return
    vertices = (len(points) + 1) // 3
    new = segment + 1
    after = new + 1
    if after >= vertices:
        after = new if is_open else 0
    t_before = tensions[segment] if segment < len(tensions) else THIRD
    t_after = tensions[after] if after < len(tensions) else THIRD
    tensions.insert(min(new, len(tensions)), _blend(t_before, t_after, 0.5))


def _pad_path(
    points: list[list[float]], target: int, is_open: bool, tensions: list[float]
) -> None:
    """Split segments 0, 2, 4 and so on of the growing path, back to 0 past
    its end, until `points` holds `target` points."""
    next_segment = 0
    for _ in range((target - len(points)) // 3):
        segments = max(len(points) // 3 - (1 if is_open else 0), 0)
        segment = next_segment if next_segment < segments else 0
        _split_segment(points, segment, is_open, tensions)
        next_segment = segment + 2


def _blend(a: float, b: float, progress: float) -> float:
    return _f4(_f4(_f4(b - a) * progress) + a)


def interpolate_shapes(start: Shape, end: Shape, progress: float) -> Shape | None:
    """Blend two path values, as After Effects 2026 reports them, bit for bit.

    Each key is placed in a 16 x 16 square in float32, its box taken as the
    bounds of its points. When the keys hold different vertex counts the
    shorter path is split at segment midpoints first (`_pad_path`). The box
    and the points blend as `a + (b - a) * progress` in float32, and the
    result is stored relative to the square again. A RotoBezier mask's
    tensions blend the same way, a key without them getting
    `invent_tensions`, and the in-between is drawn from them when read. The
    path is open only when both keys are.

    `None` means either path is empty, and the caller holds the left
    keyframe's value instead.
    """
    if not start._points or not end._points:
        return None
    paths = []
    for shape in (start, end):
        points = to_absolute(*shape._stored_geometry(), _BLEND_RECT)
        tensions = [_f4(t) for t in shape._own_tensions()]
        paths.append((bounds(points), points, tensions))
    box_a, points_a, tensions_a = paths[0]
    box_b, points_b, tensions_b = paths[1]
    target = max(len(points_a), len(points_b))
    _pad_path(points_a, target, not start.closed, tensions_a)
    _pad_path(points_b, target, not end.closed, tensions_b)
    p = _f4(progress)
    box = [_blend(a, b, p) for a, b in zip(box_a, box_b)]
    points = [
        [_blend(a[0], b[0], p), _blend(a[1], b[1], p)]
        for a, b in zip(points_a, points_b)
    ]
    relative_box, relative = to_relative(box, points, _BLEND_RECT)
    shph = ShphChunk()
    shph._flags = cast("ShphChunk", start._shph)._flags
    shph.top_left_x, shph.top_left_y = relative_box[0], relative_box[1]
    shph.bottom_right_x, shph.bottom_right_y = relative_box[2], relative_box[3]
    shph.open = not start.closed and not end.closed
    blended = Shape._from_binary(
        _shph=shph,
        _points=[ShapePoint(x=x, y=y) for x, y in relative],
        _is_mask=start._is_mask,
        _layer=start._layer,
        _mask_path=start._mask_path,
        _paint=start._paint,
    )
    # The blend owns its points.
    blended._detached = True
    if start._is_roto_bezier():
        vertices = len(points) // 3
        if len(tensions_a) < vertices:
            tensions_a = invent_tensions(points_a)
        if len(tensions_b) < vertices:
            tensions_b = invent_tensions(points_b)
        blended._tensions = [_blend(a, b, p) for a, b in zip(tensions_a, tensions_b)]
    return blended


# A colour's ease speed is a rate along the straight line between its keys,
# in 0-255 channel units: the 0-1 channel distance times this.
_COLOR_SPEED_SCALE = 255.0


def color_distance(start: list[float], end: list[float]) -> float:
    """The distance between two colours in the units their ease speeds use.

    Euclidean over the channels, in 0-255 units (measured on AE 2026: a
    LINEAR segment from [1, 0, 0, 1] to [0, 0.5, 1, 1] over 2 s reports a
    speed of 1.5 * 255 / 2 = 191.25).
    """
    squared = 0.0
    for a, b in zip(start, end):
        squared += (b - a) * (b - a)
    return math.sqrt(squared) * _COLOR_SPEED_SCALE


def color_auto_speed(
    values: list[list[float]], times: list[float], index: int
) -> float:
    """AE's temporal auto-bezier speed for the colour `values[index]`.

    The colour distance travelled from the previous key to the next one
    over their time span; at either end, the single segment's (measured on
    AE 2026: [1,0,0,1] / [0,0.5,1,1] / [0.2,1,0.3,1] at 0 / 1 / 2 s reports
    382.5, 303.85 and 225.21).
    """
    low = max(index - 1, 0)
    high = min(index + 1, len(values) - 1)
    span = times[high] - times[low]
    if span <= 0:
        return 0.0
    distance = 0.0
    for i in range(low, high):
        distance += color_distance(values[i], values[i + 1])
    return distance / span


def _interpolate_color(
    kf_left: Keyframe,
    kf_right: Keyframe,
    time: float,
    t0: float,
    t1: float,
    v0: list[float],
    v1: list[float],
) -> list[float]:
    """A colour segment: one eased progress along the straight line.

    The progress is a bezier in (time, fraction of the colour distance):
    an eased side's handle reaches `influence` of the span at its speed
    divided by the distance, and a LINEAR side's handle sits on the
    diagonal. Fitted to AE 2026, which it reproduces to 1e-12 on LINEAR,
    eased and mixed segments, and with stored speeds of 0 it is the
    influence-only curve measured earlier.
    """
    duration = t1 - t0
    handles = _color_handles(kf_left, kf_right, duration, color_distance(v0, v1))
    progress = _get_bezier_easing(*handles).get((time - t0) / duration)
    return [v0[d] + (v1[d] - v0[d]) * progress for d in range(len(v0))]


def _color_handles(
    kf_left: Keyframe, kf_right: Keyframe, duration: float, distance: float
) -> tuple[float, float, float, float]:
    """`(cx1, cy1, cx2, cy2)` of a colour segment's progress curve, over
    `duration` seconds and `distance` along the colour line."""
    if kf_left.out_interpolation_type == KeyframeInterpolationType.LINEAR:
        cx1 = cy1 = _DEFAULT_INFLUENCE / 100.0
    else:
        out_ease = kf_left.out_temporal_ease[0]
        cx1 = out_ease.influence / 100.0
        cy1 = out_ease.speed * cx1 * duration / distance if distance else cx1
    if kf_right.in_interpolation_type == KeyframeInterpolationType.LINEAR:
        cx2 = cy2 = 1.0 - _DEFAULT_INFLUENCE / 100.0
    else:
        in_ease = kf_right.in_temporal_ease[0]
        reach = in_ease.influence / 100.0
        cx2 = 1.0 - reach
        cy2 = 1.0 - in_ease.speed * reach * duration / distance if distance else cx2
    return cx1, cy1, cx2, cy2


def _interpolate_numeric(
    kf_left: Keyframe,
    kf_right: Keyframe,
    time: float,
    inert_dimensions: frozenset[int],
) -> list[float] | float:
    """A plain numeric segment, evaluated the way AE evaluates it.

    AE works at a whole tick of the layer's timebase and in the units the
    file stores, then converts the result. A segment LINEAR on both sides
    is `(v1 - v0) * (ticks / span) + v0`. Any other is one cubic per
    dimension in seconds and value. A BEZIER side's handle reaches
    `influence` of the span at its speed, a LINEAR side's sits
    `_LINEAR_HANDLE` of the way along the chord. Measured on AE 2026, which
    this reproduces bit for bit on LINEAR Opacity, Rotation, Scale and
    Slider keys and on an eased Slider.
    """
    raw_left = kf_left._raw_value
    scalar = not isinstance(raw_left, list)
    start = cast("list[float]", [raw_left] if scalar else raw_left)
    raw_right = kf_right._raw_value
    end = cast("list[float]", [raw_right] if scalar else raw_right)

    timebase = kf_left._timebase
    span = kf_right.time_units - kf_left.time_units
    ticks = math.floor(time * timebase + 0.5) - kf_left.time_units
    out_bezier = kf_left.out_interpolation_type == KeyframeInterpolationType.BEZIER
    in_bezier = kf_right.in_interpolation_type == KeyframeInterpolationType.BEZIER
    out_eases = kf_left.out_temporal_ease if out_bezier else []
    in_eases = kf_right.in_temporal_ease if in_bezier else []
    prop = kf_left._property
    speed_factor = prop._speed_factor if prop is not None else 1.0

    ratio = float(ticks) / float(span)
    dt = float(span) / timebase
    x = float(ticks) / timebase
    result: list[float] = []
    for d, (v0, v1) in enumerate(zip(start, end)):
        if d in inert_dimensions:
            # AE leaves an inert dimension alone. A 2-D layer's Scale Z
            # reads exactly 100 across a segment whose live X and Y bow, and
            # AE refuses to store any other Z there, so both keys agree.
            result.append(v0)
            continue
        if not out_eases and not in_eases:
            result.append((v1 - v0) * ratio + v0)
            continue
        out_side = None
        if out_eases:
            out_ease = out_eases[d] if d < len(out_eases) else out_eases[0]
            out_side = out_ease._stored(speed_factor)
        in_side = None
        if in_eases:
            in_ease = in_eases[d] if d < len(in_eases) else in_eases[0]
            in_side = in_ease._stored(speed_factor)
        result.append(_eased_value(v0, v1, out_side, in_side, dt, x))

    value: list[float] | float = result[0] if scalar else result
    if prop is None:
        return value
    return cast("list[float] | float", prop._resolve_value(value))


def first_key_at_or_after(
    keyframes: list[Keyframe], value: float, time_of: Callable[[Keyframe], float]
) -> int:
    """Index of the first of the time-ordered `keyframes` whose `time_of` is
    at least `value`, by binary search. `len(keyframes)` when there is none."""
    low = 0
    high = len(keyframes)
    while low < high:
        middle = (low + high) // 2
        if time_of(keyframes[middle]) < value:
            low = middle + 1
        else:
            high = middle
    return low


def interpolate_keyframes(
    time: float,
    keyframes: list[Keyframe],
    is_spatial: bool,
    inert_dimensions: frozenset[int] = frozenset(),
    value_kind: ParallelKind | None = None,
    metric: ArcMetric = _DEFAULT_ARC_METRIC,
    is_color: bool = False,
) -> list[float] | float | Shape | None:
    """Compute the interpolated value at `time` from a keyframe list.

    Args:
        time: Time in the owning LAYER's seconds, not composition seconds.
            AE evaluates the temporal bezier in layer time - its ease
            speeds are per layer second, and a negatively stretched layer's
            keyframes only ascend on this axis.
            [Property.value_at_time][py_aep.Property.value_at_time]
            converts before calling.
        keyframes: Keyframes in stored (layer time ascending) order.
        is_spatial: Whether the property is spatial.
        inert_dimensions: Indices the layer ignores, held at the left
            keyframe's value instead of interpolated - the Z of a 2-D
            layer's Scale, which AE never moves.
        value_kind: `SHAPE_KIND` or `ORIENTATION_KIND` for the two kinds
            AE blends as one eased quantity rather than per component;
            `None` for an ordinary numeric property.
        metric: How the property's motion path is measured, from its
            `tdb4`; only a spatial property reads it.
        is_color: Whether the value is a colour, which AE blends along one
            eased progress (see `_interpolate_color`).

    Returns:
        Interpolated value, or `None` if no keyframes.
    """
    if not keyframes:
        return None

    n = len(keyframes)

    # Before first keyframe or single keyframe
    if n == 1 or time <= keyframes[0]._layer_time:
        return cast("list[float] | float | None", keyframes[0]._stored_value)

    # After last keyframe
    if time >= keyframes[-1]._layer_time:
        return cast("list[float] | float | None", keyframes[-1]._stored_value)

    # Find the segment
    right_idx = first_key_at_or_after(keyframes, time, lambda kf: kf._layer_time)

    left_idx = right_idx - 1
    kf_left = keyframes[left_idx]
    kf_right = keyframes[right_idx]

    t0 = kf_left._layer_time
    t1 = kf_right._layer_time

    # At exactly a keyframe time
    if abs(time - t0) < 1e-12:
        return cast("list[float] | float | None", kf_left._stored_value)
    if abs(time - t1) < 1e-12:
        return cast("list[float] | float | None", kf_right._stored_value)

    v0 = kf_left._stored_value
    v1 = kf_right._stored_value
    out_type = kf_left.out_interpolation_type
    in_type = kf_right.in_interpolation_type

    # A motion path is evaluated by distance, through AE's arc-length model.
    # A LINEAR key still follows the cubic its tangents define - only the
    # EASE is linear (AE 2026: a LINEAR/LINEAR segment from (50,50) to
    # (350,50) with tangents (100,200)/(-100,200) passes through (200,200),
    # not the straight line's (200,50)) - and a roving run is eased by its
    # anchors alone, whatever its roving keys' own interpolation says.
    if (
        is_spatial
        and value_kind is None
        and isinstance(v0, list)
        and isinstance(v1, list)
    ):
        index, u = spatial_location(time, keyframes, left_idx, metric)
        point = _cubic_point(segment_file_curve(keyframes, index), u)
        prop = keyframes[index]._property
        if prop is not None and prop._effect_scale is not None:
            return prop._apply_effect_scale(point)
        return point

    # HOLD
    holds = KeyframeInterpolationType.HOLD in (out_type, in_type)
    if out_type == KeyframeInterpolationType.HOLD and value_kind is None:
        return cast("list[float] | float | None", v0)
    if in_type == KeyframeInterpolationType.HOLD and value_kind is None:
        # A scalar or vector jumps to the next key's value straight away,
        # but a colour holds the start, as a motion path does (measured on
        # AE 2026).
        held = v0 if is_color else v1
        return cast("list[float] | float | None", held)

    # A path and an Orientation blend as ONE eased quantity, so they skip
    # the per-dimension machinery below entirely. A HOLD on either side
    # holds the start, but still as the blend at progress 0: AE reports a
    # held Orientation in its canonical angles and a held path resampled to
    # the next key's vertex count (measured on AE 2026).
    if value_kind is not None:
        if holds:
            progress = 0.0
        elif value_kind is ORIENTATION_KIND:
            progress = _orientation_progress(kf_left, kf_right, time)
        else:
            progress = _single_progress(kf_left, kf_right, time, t0, t1)
        if value_kind is SHAPE_KIND and isinstance(v0, Shape) and isinstance(v1, Shape):
            blended = interpolate_shapes(v0, v1, progress)
            return blended if blended is not None else v0
        if (
            value_kind is ORIENTATION_KIND
            and isinstance(v0, list)
            and isinstance(v1, list)
        ):
            return slerp_orientation(v0, v1, progress)

    # A LINEAR side is a handle on the chord, so a LINEAR out side facing an
    # EASED in side still gets that ease. Measured on AE 2026, Opacity 0 to
    # 100 over 2 s with a LINEAR out and a 90 % influence in side reaches
    # 87.5 at t=1, where a lerp gives 50.
    if out_type in (
        KeyframeInterpolationType.BEZIER,
        KeyframeInterpolationType.LINEAR,
    ):
        # Non-spatial: per-dimension 1D bezier
        if is_color and isinstance(v0, list) and isinstance(v1, list):
            return _interpolate_color(kf_left, kf_right, time, t0, t1, v0, v1)
        if isinstance(v0, list) and isinstance(v1, list):
            return _interpolate_numeric(kf_left, kf_right, time, inert_dimensions)

        if isinstance(v0, (int, float)) and isinstance(v1, (int, float)):
            return _interpolate_numeric(kf_left, kf_right, time, inert_dimensions)

    # Fallback
    return cast("list[float] | float | None", v0)
