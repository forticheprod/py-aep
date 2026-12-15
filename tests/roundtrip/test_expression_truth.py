"""Expression results against After Effects, replayed on the probe fixture.

`tests/data/expression_truth.json.gz` holds what AE 2026, and the older
versions for their language, reported for each case: the value at each time,
or that the expression failed. Only cases py_aep matches are kept, so a
failure here is a regression. Cases whose result follows the machine (time
zone, locale, installed fonts, footage files) are left out.
`scripts/expressions/build_test_truth.py` builds the file.
"""

from __future__ import annotations

import gzip
import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from helpers import SAMPLES_DIR, parse_project_fresh

from py_aep import expressions
from py_aep.expressions import host
from py_aep.expressions.engine import get_engine
from py_aep.expressions.ops import ExprError

if TYPE_CHECKING:
    from py_aep.models.items.composition import CompItem
    from py_aep.models.properties.property import Property

pytestmark = pytest.mark.skipif(
    not expressions.available(), reason="needs Node 22.13 or later"
)

_TRUTH = Path(__file__).parent.parent / "data" / "expression_truth.json.gz"
with gzip.open(_TRUTH, "rt", encoding="utf-8") as _f:
    _CASES: list[dict] = json.load(_f)["cases"]
_SETS = sorted({(case["set"], case["engine"]) for case in _CASES})

_TOL = 1e-9
# AE's results come from Windows. The maths of other systems differ from them
# in the last digits, so results are compared within `_TOL` there.
_EXACT = sys.platform == "win32"
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?(?:e[-+]?\d+)?")


@pytest.fixture(scope="module")
def comps() -> dict[str, CompItem]:
    project = parse_project_fresh(SAMPLES_DIR / "expressions" / "probe.aep")
    return {comp.name: comp for comp in project.compositions}


def _strip(value: object) -> object:
    # A text result is stored with an "S:" prefix.
    if isinstance(value, str) and value.startswith("S:"):
        return value[2:]
    return value


def _same(a: object, b: object) -> bool:
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


def _close(a: object, b: object) -> bool:
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_close(x, y) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= _TOL * max(1.0, abs(b))
    if isinstance(a, str) and isinstance(b, str):
        # The numbers a text result prints.
        if _NUMBER.sub("0", a) != _NUMBER.sub("0", b):
            return False
        pairs = zip(_NUMBER.findall(a), _NUMBER.findall(b))
        return all(_close(float(x), float(y)) for x, y in pairs)
    return a == b


def _resolve(comp: CompItem, case: dict) -> Property:
    node = comp.layer(name=case["layer"])
    for key in case["path"]:
        node = node[key] if isinstance(key, str) else node[int(key) - 1]
    return node  # ty: ignore[invalid-return-type]


def _problem(comps: dict[str, CompItem], case: dict) -> str | None:
    """How py_aep's result departs from AE's, `None` when it matches."""
    engine = get_engine()
    prop = _resolve(comps[case["comp"]], case)
    prop.expression = case["expr"]
    try:
        for i, time in enumerate(case["times"]):
            want = _strip(case["post"][i])
            try:
                got = host.evaluate_property(
                    engine, prop, time, case["engine"], case["expr"], case["profile"]
                )
            except ExprError as e:
                if case.get("error"):
                    continue
                return f"t={time} error {e}, AE {want!r}"
            if case.get("error"):
                # AE reports the error of one evaluation, a time where the
                # expression yields a value still shows it.
                if _same(got, want) or (not _EXACT and _close(got, want)):
                    continue
                return f"t={time} {got!r}, AE failed"
            if _same(got, want):
                continue
            if (case.get("approx") or not _EXACT) and _close(got, want):
                continue
            return f"t={time} {got!r}, AE {want!r}"
    finally:
        prop.expression = ""
    return None


@pytest.mark.parametrize(("set_name", "engine"), _SETS)
def test_matches_after_effects(
    comps: dict[str, CompItem], set_name: str, engine: str
) -> None:
    failures = []
    for case in _CASES:
        if case["set"] != set_name or case["engine"] != engine:
            continue
        problem = _problem(comps, case)
        if problem is not None:
            failures.append(f"{case['name']} {case['expr']!r}: {problem}")
    assert not failures, "\n".join(failures[:20])
