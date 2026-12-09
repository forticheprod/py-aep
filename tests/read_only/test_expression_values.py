"""`Property.value` and `value_at_time` evaluate expressions, against the
values AE 2026 reports for `expression.aep`."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from helpers import (
    SAMPLES_DIR,
    get_layer_from_json_by_comp,
    load_expected,
    parse_project,
)

from py_aep import expressions

if TYPE_CHECKING:
    from py_aep.models.properties.property import Property

pytestmark = pytest.mark.skipif(
    not expressions.available(), reason="needs Node 22.13 or later"
)

_SAMPLE = SAMPLES_DIR / "models" / "property" / "expression.aep"


def _transform(comp_name: str, name: str) -> Property:
    project = parse_project(_SAMPLE)
    comp = next(c for c in project.compositions if c.name == comp_name)
    return comp.layers[0].transform[name]


def test_wiggle_matches_ae() -> None:
    expected = load_expected(SAMPLES_DIR / "models" / "property", "expression")
    layer = get_layer_from_json_by_comp(expected, "expression_enabled")
    transform = next(
        p for p in layer["properties"] if p["matchName"] == "ADBE Transform Group"
    )
    position = next(
        p for p in transform["properties"] if p["matchName"] == "ADBE Position"
    )
    # The JSON keeps 15 significant digits.
    value = _transform("expression_enabled", "Position").value
    assert value == pytest.approx(position["value"], rel=1e-14)


def test_value_at_time_evaluates() -> None:
    rotation = _transform("expression_time", "Rotation")
    assert rotation.value_at_time(2.0, pre_expression=False) == 72.0
    assert rotation.value_at_time(2.0) == 0.0


def test_disabled_expression_reads_stored_value() -> None:
    opacity = _transform("expression_disabled", "Opacity")
    assert opacity.value == 100.0
    assert opacity.expression_error == ""


def test_evaluated_list_is_plain() -> None:
    value = _transform("expression_enabled", "Position").value
    assert type(value) is list
