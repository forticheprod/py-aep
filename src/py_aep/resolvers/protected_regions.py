"""How After Effects maps time on a time-stretched precomp layer whose
markers hold protected regions.

The layer's markers that are protected regions and have a duration split
the source composition's time into runs. Stretching plays the protected
runs at 100 % and spreads the rest of the stretched duration evenly over
the other runs. When the stretched duration is too short for that, each
other run takes one frame of the containing composition and the protected
runs share what is left. The rules below were measured on After Effects
2026 with layers stretched to 200, 50, 30, 25 and -150 %.

- Times are counted in the source composition's ticks, the ticks of its
  duration. A marker's time and duration are converted to them rounded
  half up.
- A region is cut at 0 and at the source duration. A region starting
  inside the previous one extends it.
- A layer time maps to the composition run by run, the result rounded half
  away from zero. A composition time is rounded half up to a tick, then
  maps back the same way.
- A stretch of 100 % or -100 %, a time past the stretched duration and a
  negative time on a layer that is not time-reversed map as without
  regions.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # A run of the source's ticks, `(start, end, protected)`.
    Run = tuple[int, int, bool]


class Regions:
    """The runs of a layer's source with the numbers its mapping uses."""

    def __init__(
        self,
        runs: list[Run],
        stretch: tuple[int, int],
        duration: int,
        scale: int,
        frame: int,
    ) -> None:
        self.runs = runs
        self.num, self.den = stretch
        self.duration = duration
        self.scale = scale
        self.frame = frame

    def _factors(self) -> tuple[float, float, float, float]:
        """Composition ticks per layer tick and back, of the other runs then
        of the protected runs."""
        num = self.num
        sign = 1.0 if num >= 0 else -1.0
        others = 0
        protected = 0
        for start, end, keep in self.runs:
            if keep:
                protected += end - start
            else:
                others += 1
        product = Fraction(self.duration * num, self.scale * self.den)
        stretched = _half_up(self.scale / product.denominator * product.numerator)
        keep_out = keep_in = sign
        if others == 0 or abs(stretched) < protected + self.frame * others:
            share = abs(stretched) - self.frame * others
            keep_out = share / protected if protected else 0.0
            keep_in = protected / share if share else 0.0
            if num < 0:
                keep_out = -keep_out
                keep_in = -keep_in
        else:
            share = protected
        if num >= 0:
            share = -share
        comp_len = float(stretched + share)
        layer_len = float(self.duration - protected)
        other_out = comp_len / layer_len if layer_len else 0.0
        other_in = layer_len / comp_len if comp_len else 0.0
        return other_out, other_in, keep_out, keep_in

    def _stretched_duration(self) -> float:
        return float(self.duration) * (self.num / self.den)

    def to_layer(self, time: Fraction) -> Fraction | None:
        """Layer time of `time` seconds of composition time past the layer's
        start, None where the regions do not apply."""
        if time < 0 and self.num >= 0:
            return None
        ticks = _ticks(time, self.scale)
        size = abs(ticks)
        if size >= abs(_half_away(self._stretched_duration())):
            return None
        other_out, other_in, keep_out, keep_in = self._factors()
        done = 0.0
        for start, end, keep in self.runs:
            reach = (end - start) * (keep_out if keep else other_out) + done
            if size <= abs(_half_away(reach)):
                layer = _half_away((ticks - done) * (keep_in if keep else other_in))
                return Fraction(layer + start, self.scale)
            done = reach
        return Fraction(self.duration, self.scale)

    def to_comp(self, time: Fraction) -> Fraction | None:
        """Composition time past the layer's start of `time` seconds of layer
        time, None where the regions do not apply."""
        if time < 0:
            return None
        ticks = _ticks(time, self.scale)
        if ticks >= self.duration:
            return None
        other_out, _, keep_out, _ = self._factors()
        done = 0.0
        for start, end, keep in self.runs:
            out_f = keep_out if keep else other_out
            if ticks <= end:
                return Fraction(_half_away((ticks - start) * out_f + done), self.scale)
            done = (end - start) * out_f + done
        return Fraction(_half_away(self._stretched_duration()), self.scale)


def runs(
    markers: list[tuple[int, int, int]], marker_scale: int, duration: int, scale: int
) -> list[Run]:
    """The runs of the source's `duration` ticks of `scale`, from the
    `(time, duration, duration scale)` of each protected marker with a
    duration, in time order, its time in ticks of `marker_scale`."""
    out: list[Run] = []
    for time, length, length_scale in markers:
        start = _convert(time, marker_scale, scale)
        end = min(start + _convert(length, length_scale, scale), duration)
        start = max(start, 0)
        if start >= end:
            continue
        last = out[-1][1] if out else 0
        if start < last:
            if end > last:
                out[-1] = (out[-1][0], end, True)
            continue
        if last < start:
            out.append((last, start, False))
        out.append((start, end, True))
    if out and out[-1][1] < duration:
        out.append((out[-1][1], duration, False))
    return out


def _half_up(x: float) -> int:
    return math.floor(x + 0.5)


def _half_away(x: float) -> int:
    a = abs(x)
    n = math.floor(a)
    if a - n >= 0.5:
        n += 1
    return -n if x < 0 else n


def _convert(value: int, scale: int, new_scale: int) -> int:
    """`value` ticks of `scale` as ticks of `new_scale`, rounded half up."""
    if scale == new_scale:
        return value
    return _half_up(new_scale / scale * value)


def _ticks(time: Fraction, scale: int) -> int:
    """`time` seconds as ticks of `scale`, rounded half up."""
    return _convert(time.numerator, time.denominator, scale)
