"""Expression evaluation through `Property.value`: errors, the fallback
without Node, text and path results, and reads that leave the file alone."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

import pytest
from helpers import SAMPLES_DIR, parse_project_fresh, project_bytes

from py_aep import expressions
from py_aep.expressions import host
from py_aep.models.properties.property import Property
from py_aep.models.properties.property_group import PropertyGroup
from py_aep.models.properties.shape import Shape
from py_aep.models.text.text_document import TextDocument

if TYPE_CHECKING:
    from pathlib import Path

    from py_aep.models.project import Project

needs_node = pytest.mark.skipif(
    not expressions.available(), reason="needs Node 22.13 or later"
)

_EXPRESSION = SAMPLES_DIR / "models" / "property" / "expression.aep"
_MASKS = SAMPLES_DIR / "models" / "property" / "mask_shape_and_text_layers.aep"


def _opacity(project: Project) -> Property:
    comp = next(c for c in project.compositions if c.name == "expression_disabled")
    return comp.layers[0].transform["Opacity"]


@needs_node
def test_error_sets_expression_error(caplog: pytest.LogCaptureFixture) -> None:
    opacity = _opacity(parse_project_fresh(_EXPRESSION))
    opacity.expression = "thisLayer.nope()"
    with caplog.at_level(logging.WARNING, logger="py_aep.expressions"):
        assert opacity.value == 100.0
        assert opacity.value == 100.0
    assert opacity.expression_error
    assert len(caplog.records) == 1
    assert opacity.expression_error in caplog.records[0].getMessage()


@needs_node
def test_success_clears_expression_error() -> None:
    opacity = _opacity(parse_project_fresh(_EXPRESSION))
    opacity.expression = "thisLayer.nope()"
    assert opacity.value == 100.0
    opacity.expression = "25"
    assert opacity.value == 25.0
    assert opacity.expression_error == ""


@needs_node
def test_host_bug_is_logged_not_reported(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(self: object, *args: object) -> float:
        raise KeyError("broken")

    monkeypatch.setattr(host.EvalContext, "_noise", broken)
    opacity = _opacity(parse_project_fresh(_EXPRESSION))
    opacity.expression = "noise(1) * 10"
    with caplog.at_level(logging.WARNING, logger="py_aep.expressions"):
        assert opacity.value == 100.0
    assert opacity.expression_error == ""
    assert caplog.records[0].exc_info is not None
    monkeypatch.undo()
    opacity.expression = "25"
    assert opacity.value == 25.0


def test_without_node_reads_stored_value(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(expressions, "_engine", lambda: None)
    monkeypatch.setattr(expressions, "_unavailable_logged", False)
    opacity = _opacity(parse_project_fresh(_EXPRESSION))
    opacity.expression = "25"
    with caplog.at_level(logging.WARNING, logger="py_aep.expressions"):
        assert opacity.value == 100.0
        assert opacity.value_at_time(1.0, pre_expression=False) == 100.0
    assert len(caplog.records) == 1
    assert opacity.expression_error == ""
    assert not expressions.available()


def test_keyed_value_reads_at_comp_time() -> None:
    project = parse_project_fresh(
        SAMPLES_DIR / "models" / "property" / "keyframe_LINEAR.aep"
    )
    comp = project.compositions[0]
    position = comp.layers[0].transform["Position"]
    comp.time = 2.5
    assert position.value == position.value_at_time(2.5)
    assert position.value != position.value_at_time(0.0)


@needs_node
def test_text_expression_returns_a_copy() -> None:
    project = parse_project_fresh(_MASKS)
    layer = next(lay for lay in project.compositions[0].layers if lay.name == "text")
    source_text = cast("Property", layer.property("ADBE Text Properties")[0])
    stored = cast("TextDocument", source_text.value)
    source_text.expression = 'value + "!"'
    value = source_text.value
    assert isinstance(value, TextDocument)
    assert value.text == stored.text + "!"
    assert value.font == stored.font
    assert cast("TextDocument", source_text.value_at_time(0.0)).text == stored.text


@needs_node
def test_path_expression_returns_shape() -> None:
    project = parse_project_fresh(_MASKS)
    layer = next(lay for lay in project.compositions[0].layers if lay.name == "solid")
    path = cast("Property", cast("PropertyGroup", layer.masks)[0]["ADBE Mask Shape"])
    path.expression = "createPath([[0, 0], [10, 0], [10, 10]], [], [], false)"
    value = path.value
    assert isinstance(value, Shape)
    assert value.vertices == [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0]]
    assert not value.closed


def _read_values(group: PropertyGroup) -> None:
    for child in group:
        if isinstance(child, Property):
            child.value  # noqa: B018
        elif isinstance(child, PropertyGroup):
            _read_values(child)


@pytest.mark.parametrize(
    "path",
    [_EXPRESSION, SAMPLES_DIR / "bugs" / "29.97_fps_time_scale_3.125.aep"],
    ids=lambda p: p.stem,
)
def test_reading_values_keeps_bytes(path: Path) -> None:
    project = parse_project_fresh(path)
    before = project_bytes(project)
    for comp in project.compositions:
        for layer in comp.layers:
            _read_values(layer)
    assert project_bytes(project) == before
