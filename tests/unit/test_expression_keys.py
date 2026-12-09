"""The keyframe segment search of the expression host."""

from __future__ import annotations

from typing import cast

import pytest

from py_aep.expressions.keys import segment_start


class _Key:
    def __init__(self, time_units: int) -> None:
        self.time_units = time_units


def _linear(times: list[int], tu: int) -> int:
    i = 0
    while i < len(times) - 2 and times[i + 1] <= tu:
        i += 1
    return i


@pytest.mark.parametrize(
    "times",
    [[0], [0, 10], [0, 10, 20], [0, 10, 10, 20, 30], [5, 6, 7, 8, 9, 100]],
)
def test_segment_start_finds_the_last_key_at_or_before(times: list[int]) -> None:
    keys = cast("list", [_Key(t) for t in times])
    for tu in range(-5, 110):
        assert segment_start(keys, tu) == _linear(times, tu)
