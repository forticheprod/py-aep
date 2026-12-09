"""Layer time on stretched precomp layers whose markers hold protected
regions, and on a time-reversed layer, against After Effects 2026.

The layers are in comp R of `samples/expressions/probe.aep`: RF is a
precomp at 200 % with two protected-region markers, RG the same at -150 %,
RL at 25 %, where the regions outlast the stretched duration, and RB a
-150 % precomp without regions.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from helpers import SAMPLES_DIR, parse_project

if TYPE_CHECKING:
    from py_aep.models.items.composition import CompItem
    from py_aep.models.properties.property import Property


@pytest.fixture(scope="module")
def comp() -> CompItem:
    project = parse_project(SAMPLES_DIR / "expressions" / "probe.aep")
    return next(c for c in project.compositions if c.name == "R")


def _rotation(comp: CompItem, name: str) -> Property:
    return comp.layer(name=name)["ADBE Transform Group"]["ADBE Rotate Z"]


@pytest.mark.parametrize(
    ("name", "index", "time"),
    [
        ("RF", 0, 1.9626057942708333),
        ("RF", 2, 4.812540690104167),
        ("RG", 0, 2.2857259114583335),
        ("RL", 0, 1.1590169270833333),
    ],
)
def test_key_time(comp: CompItem, name: str, index: int, time: float) -> None:
    assert _rotation(comp, name).keyframes[index].time == time


def test_marker_time(comp: CompItem) -> None:
    marker = comp.layer(name="RF").marker
    assert marker is not None
    assert marker.keyframes[0].time == 5.050048828125


@pytest.mark.parametrize(
    ("name", "time", "value"),
    [
        ("RF", 3.0, 78.62548828125),
        ("RG", 1.25, 28.828125),
        ("RG", 1.5, 87.7400604510579),
    ],
)
def test_value_at_time(comp: CompItem, name: str, time: float, value: float) -> None:
    assert _rotation(comp, name).value_at_time(time) == pytest.approx(value, abs=1e-9)


@pytest.mark.parametrize(
    ("name", "points"), [("RG", 5999.307768229167), ("RL", 201.19185384114581)]
)
def test_in_and_out_points(comp: CompItem, name: str, points: float) -> None:
    # AE reported `inPoint * 1000 + outPoint`.
    layer = comp.layer(name=name)
    assert layer.in_point * 1000 + layer.out_point == pytest.approx(points, abs=1e-9)


def test_nearest_key_tie_goes_to_the_earlier_key(comp: CompItem) -> None:
    # At 1.25 s the second and third keys of the -150 % layer are as many
    # layer ticks away.
    assert _rotation(comp, "RB").nearest_key_index(1.25) == 1
