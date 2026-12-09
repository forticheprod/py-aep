"""In and out points written on stretched precomp layers, against After
Effects 2026, which made the same edits on copies of the layers of comp R
of `samples/expressions/probe.aep`. RF at 200 % and RM have protected
regions, RL at 25 % has regions that outlast the stretched duration, and
RB is a -150 % precomp without regions.
"""

from __future__ import annotations

from fractions import Fraction
from typing import TYPE_CHECKING

import pytest
from helpers import SAMPLES_DIR, parse_project_fresh

import py_aep

if TYPE_CHECKING:
    from pathlib import Path

    from py_aep.models.items.composition import CompItem
    from py_aep.models.project import Project


def _comp(project: Project) -> CompItem:
    return next(c for c in project.compositions if c.name == "R")


def _saved(project: Project, tmp_path: Path) -> CompItem:
    path = tmp_path / "out.aep"
    project.save(path)
    return _comp(py_aep.parse(path).project)


@pytest.mark.parametrize(
    ("name", "value", "stored", "read"),
    [
        ("RF", 2.0, Fraction(41779, 49152), 2.0),
        ("RF", 3.37, Fraction(9431, 6144), 3.3699951171875),
        ("RM", 5.1, Fraction(250675, 98304), 5.09999593098958),
        ("RL", 3.37, Fraction(38953, 3072), 1.19999186197917),
    ],
)
def test_out_point(
    tmp_path: Path, name: str, value: float, stored: Fraction, read: float
) -> None:
    project = parse_project_fresh(SAMPLES_DIR / "expressions" / "probe.aep")
    _comp(project).layer(name=name).out_point = value
    layer = _saved(project, tmp_path).layer(name=name)
    ldta = layer._ldta
    assert Fraction(ldta.out_point_dividend, ldta.out_point_divisor) == stored
    # ExtendScript printed 15 significant digits.
    assert layer.out_point == pytest.approx(read, rel=1e-13)


def test_reversed_out_point_stops_at_the_source_start(tmp_path: Path) -> None:
    project = parse_project_fresh(SAMPLES_DIR / "expressions" / "probe.aep")
    _comp(project).layer(name="RB").out_point = 7.9
    assert _saved(project, tmp_path).layer(name="RB").out_point == 5.9995


@pytest.mark.parametrize(
    ("name", "stored", "read"),
    [
        ("RF", Fraction(4139, 24576), 1.0999755859375),
        ("RL", Fraction(67913, 24576), 1.10001627604167),
    ],
)
def test_in_point(tmp_path: Path, name: str, stored: Fraction, read: float) -> None:
    project = parse_project_fresh(SAMPLES_DIR / "expressions" / "probe.aep")
    _comp(project).layer(name=name).in_point = 1.1
    layer = _saved(project, tmp_path).layer(name=name)
    ldta = layer._ldta
    assert Fraction(ldta.in_point_dividend, ldta.in_point_divisor) == stored
    assert layer.in_point == pytest.approx(read, rel=1e-13)
