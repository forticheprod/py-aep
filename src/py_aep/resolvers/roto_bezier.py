"""How After Effects draws a RotoBezier mask path, and the box-relative form
it blends and redraws paths in.

A path is stored as a bounding box and points relative to it. After Effects
places those points in a rectangle, works on them there and stores the
result relative to a box again, all in float32. Rules measured on After
Effects 2026 by reading back `valueAtTime` and the tangents of masks with
patched tensions and aspects (1-6 vertices, open and closed paths, collinear
and repeated vertices, near-coincident neighbours, keyed paths), bit for bit:

- A RotoBezier path is redrawn in the rectangle `(0, 0, aspect, 1)`, the
  aspect being the Mask Path's stored one (`Tdb4Chunk.pixel_aspect`), then
  stored relative to the bounds it had before.
- With `k = (1 - tension) / 2`, an interior vertex (every vertex of a closed
  path) points along `next - prev`: its in tangent is `k` times the distance
  to the previous vertex, its out tangent `k` times the distance to the
  next one.
- An open path's first vertex is redrawn last. Its last vertex aims its in
  tangent at the previous vertex's out handle and its first vertex aims its
  out tangent at the second vertex's in handle. The outer tangents become
  zero.
- A vertex whose `next - prev` chord is shorter than 1e-6 keeps its stored
  handles. The vertex of a one-vertex path gets handles 5 units long.
- A vertex past the end of the shape value's tensions uses 1/3.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from ..binary.bin_utils import FLOAT32_MAX, to_f4

if TYPE_CHECKING:
    from collections.abc import Sequence

# The tension of a vertex AE smooths, as the float32 it computes with.
THIRD = to_f4(1.0 / 3.0)


def _f4(value: float) -> float:
    """`value` rounded to float32, an overflow giving an infinity."""
    if abs(value) > FLOAT32_MAX:
        return math.copysign(math.inf, value)
    return to_f4(value)


def to_absolute(
    box: Sequence[float], points: Sequence[Sequence[float]], rect: Sequence[float]
) -> list[list[float]]:
    """Box-relative `points` placed in `rect` (left, top, right, bottom)."""
    left, top, right, bottom = rect
    width, height = _f4(right - left), _f4(bottom - top)
    box_left = _f4(_f4(box[0] * width) + left)
    box_top = _f4(_f4(box[1] * height) + top)
    span_x = _f4(_f4(_f4(width * box[2]) + left) - box_left)
    span_y = _f4(_f4(_f4(height * box[3]) + top) - box_top)
    return [
        [_f4(_f4(span_x * x) + box_left), _f4(_f4(span_y * y) + box_top)]
        for x, y in points
    ]


def bounds(points: Sequence[Sequence[float]]) -> list[float]:
    """The box around `points`."""
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return [min(xs), min(ys), max(xs), max(ys)]


def _ratio(value: float, origin: float, span: float) -> float:
    return 0.0 if span == 0 else _f4(_f4(value - origin) / span)


def to_relative(
    box: Sequence[float], points: Sequence[Sequence[float]], rect: Sequence[float]
) -> tuple[list[float], list[list[float]]]:
    """Absolute `points` relative to `box`, and `box` relative to `rect`."""
    left, top, right, bottom = box
    span_x, span_y = _f4(right - left), _f4(bottom - top)
    relative = [[_ratio(x, left, span_x), _ratio(y, top, span_y)] for x, y in points]
    width, height = _f4(rect[2] - rect[0]), _f4(rect[3] - rect[1])
    relative_box = [
        _ratio(left, rect[0], width),
        _ratio(top, rect[1], height),
        _ratio(right, rect[0], width),
        _ratio(bottom, rect[1], height),
    ]
    return relative_box, relative


def _length(dx: float, dy: float) -> float:
    return _f4(math.sqrt(_f4(_f4(dy * dy) + _f4(dx * dx))))


def _aim(points: list[list[float]], index: int, is_open: bool, tension: float) -> None:
    """Redraw the handles of the vertex at `points[index]`."""
    count = len(points)
    vx, vy = points[index]
    if count == 3:
        points[2] = [_f4(vx - 5.0), vy]
        points[1] = [_f4(vx + 5.0), vy]
        return
    prev, nxt = index - 3, index + 3
    if prev < 0:
        if is_open:
            prev, nxt = index, index + 2
        else:
            prev = count - 3
    if nxt == count:
        if is_open:
            prev, nxt = index - 2, index
        else:
            nxt = 0
    px, py = points[prev]
    nx, ny = points[nxt]
    dx, dy = _f4(nx - px), _f4(ny - py)
    if -1e-12 < _f4(_f4(dy * dy) + _f4(dx * dx)) < 1e-12:
        return
    length = _f4(_f4(dx * dx) + _f4(dy * dy))
    if length >= 1e-12:
        length = _f4(math.sqrt(length))
        dx, dy = _f4(dx / length), _f4(dy / length)
    k = _f4((1.0 - tension) * 0.5)

    def reach(qx: float, qy: float) -> float:
        distance = _length(_f4(qx - vx), _f4(qy - vy))
        if -1e-12 < _f4(_f4(distance * distance) * k) < 1e-12:
            return _f4(k * 1e-12 * 1.1)
        return distance

    after = _f4(reach(nx, ny) * k)
    before = _f4(-reach(px, py) * k)
    points[(index - 1) % count] = [
        _f4(vx + _f4(dx * before)),
        _f4(vy + _f4(before * dy)),
    ]
    points[index + 1] = [_f4(vx + _f4(dx * after)), _f4(vy + _f4(after * dy))]


def roto_bezier_points(
    box: Sequence[float],
    points: Sequence[Sequence[float]],
    tensions: Sequence[float],
    aspect: float,
    is_open: bool,
) -> tuple[list[float], list[list[float]]]:
    """A RotoBezier path's `(box, points)` with the handles AE draws.

    Args:
        box: The stored bounding box.
        points: The stored points relative to `box`, three per vertex
            (vertex, out handle, in handle of the next vertex).
        tensions: One float32 tension per vertex. A vertex past the end
            uses 1/3.
        aspect: The Mask Path's stored aspect.
        is_open: Whether the path is open.
    """
    if not points:
        return list(box), []
    rect = (0.0, 0.0, _f4(aspect), 1.0)
    absolute = to_absolute(box, points, rect)
    before = bounds(absolute)
    count = len(absolute)
    order = list(range(3 if is_open else 0, count, 3))
    if is_open:
        order.append(0)
    for index in order:
        vertex = index // 3
        tension = tensions[vertex] if vertex < len(tensions) else THIRD
        _aim(absolute, index, is_open, tension)
    return to_relative(before, absolute, rect)


def invent_tensions(points: Sequence[Sequence[float]]) -> list[float]:
    """The tensions AE gives a path that stores none: 1 at a vertex whose
    handle points both sit on it, 1/3 at any other."""
    tensions = []
    count = len(points)
    for index in range(0, count, 3):
        vx, vy = points[index]
        reaches = []
        for hx, hy in (points[(index - 1) % count], points[index + 1]):
            ex, ey = _f4(vx - hx), _f4(vy - hy)
            reaches.append(_f4(_f4(ex * ex) + _f4(ey * ey)))
        smooth = not (-1e-12 < reaches[0] < 1e-12 and reaches[1] < 1e-12)
        tensions.append(THIRD if smooth else 1.0)
    return tensions


def keyframe_tensions(
    in_tangents: Sequence[Sequence[float]],
    out_tangents: Sequence[Sequence[float]],
) -> list[float]:
    """The tensions of a path value without its own: 1 at a vertex whose
    stored handles are both zero and 1/3 at any other."""
    return [
        1.0 if not any(a) and not any(b) else THIRD
        for a, b in zip(in_tangents, out_tangents)
    ]
