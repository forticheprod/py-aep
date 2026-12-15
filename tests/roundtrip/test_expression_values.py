"""Expression evaluation through `Property.value`: errors, the fallback
without Node, text and path results, and reads that leave the file alone."""

from __future__ import annotations

import logging
import math
import types
from typing import TYPE_CHECKING, cast

import pytest
from helpers import SAMPLES_DIR, get_comp, parse_project_fresh, project_bytes

from py_aep import expressions
from py_aep.expressions import host
from py_aep.expressions.engine import get_engine
from py_aep.expressions.ops import ExprError
from py_aep.models.properties.property import Property
from py_aep.models.properties.property_group import PropertyGroup
from py_aep.models.properties.shape import Shape
from py_aep.models.text.text_document import TextDocument
from py_aep.svg.fonts import font_version_string

if TYPE_CHECKING:
    from pathlib import Path

    from py_aep.models.items.composition import CompItem
    from py_aep.models.items.footage import FootageItem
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
            for prop in layer._leaf_properties():
                prop.value  # noqa: B018
    assert project_bytes(project) == before


# What AE 2026 reports for these, on probe.aep, measured headless with
# valueAtTime(0, false) and expressionError on both engines. A string
# starting with "E:" is the error, the rest a value.
_PROBE = SAMPLES_DIR / "expressions" / "probe.aep"
_JS = "javascript-1.0"
_ES = "extendscript"
_UNDEFINED = (
    "Undefined value used in expression (could be an out of range array subscript?)"
)


@pytest.fixture
def comp_f() -> CompItem:
    return get_comp(parse_project_fresh(_PROBE), "F")


def _prop(comp: CompItem, layer: str, *path: str) -> Property:
    node = comp.layer(name=layer)
    for key in path:
        node = node[key]
    return cast("Property", node)


def _run(prop: Property, expr: str, ae_engine: str, time: float = 0.0) -> object:
    try:
        return host.evaluate_property(get_engine(), prop, time, ae_engine, expr)
    except ExprError as e:
        return f"E:{e}"


_OPACITY = ("FZ", "ADBE Transform Group", "ADBE Opacity")
_POSITION = ("FZ", "ADBE Transform Group", "ADBE Position")
_SCALAR = ("FZ", "ADBE Transform Group", "ADBE Rotate Z")
_TEXT = ("FZT", "ADBE Text Properties", "ADBE Text Document")
_SOURCE_TEXT = ("FT", "ADBE Text Properties", "ADBE Text Document")
# The font of layer FT.
_TEXT_FONT = "MyriadPro-Regular"
_CAMERA = ("FCAM", "ADBE Transform Group", "ADBE Position")
_BAD_METHOD = "E:Bad method arguments: "
_NOT_FOUND = (
    "is missing or does not exist. It may have been renamed, moved, deleted, or "
    "the name may have been mistyped"
)
_OBJECT = "Object of type %s found where a Number, Array, or Property is needed"
_ELSE = "SyntaxError: Unexpected token 'else'"
_PIECE = "array piece can’t expand to more than one value"
_POSITION_3D = ("FZ3", "ADBE Transform Group", "ADBE Position")


@needs_node
@pytest.mark.parametrize(
    ("target", "expr", "js", "es"),
    [
        (_OPACITY, "posterizeTime(); 30", 30.0, 30.0),
        (_OPACITY, "random(1,2,3); 30", 30.0, 30.0),
        (
            _OPACITY,
            "add(1); 30",
            "E:add() needs exactly two arguments",
            _BAD_METHOD + "add() needs exactly two arguments",
        ),
        (
            _OPACITY,
            "thisComp.layer(1, 2, 3); 30",
            "E:layer() requires 1 or 2 arguments",
            _BAD_METHOD + "layer() requires 1 or 2 arguments",
        ),
        (
            _OPACITY,
            "thisLayer.toComp(); 30",
            "E:toComp needs 1 or 2 arguments",
            _BAD_METHOD + "toComp needs 1 or 2 arguments",
        ),
        (
            _OPACITY,
            "valueAtTime()",
            "E:valueAtTime() needs exactly one argument",
            _BAD_METHOD + "valueAtTime() needs exactly one argument",
        ),
        (
            _OPACITY,
            "linear(0.5, 0, 100, 7)",
            "E:linear() needs 3 or 5 arguments",
            _BAD_METHOD + "linear() needs 3 or 5 arguments",
        ),
        (
            _OPACITY,
            "timeToFrames(1, 24, false, 9)",
            "E:timeToFrames() needs between 0 and 3 arguments",
            _BAD_METHOD + "timeToFrames() needs between 0 and 3 arguments",
        ),
        (_SOURCE_TEXT, "thisLayer(1.5).name", "Marker", "Marker"),
        (_SOURCE_TEXT, "thisLayer(true).name", "Marker", "Marker"),
        (_SOURCE_TEXT, "thisLayer('Transform').name", "Transform", "Transform"),
        (
            _SOURCE_TEXT,
            "thisLayer([1]).name",
            "Marker",
            "E:Bad argument: index out of range",
        ),
        (
            _SOURCE_TEXT,
            "thisLayer(-1).name",
            "E:index out of range",
            "E:Bad argument: index out of range",
        ),
        (
            _SOURCE_TEXT,
            "thisLayer(0).name",
            "E:index out of range",
            "E:Bad argument: index out of range",
        ),
        (
            _SOURCE_TEXT,
            "thisLayer(NaN).name",
            "E:index out of range",
            "E:Bad argument: index out of range",
        ),
        (
            _SOURCE_TEXT,
            "thisLayer().name",
            "E:parentheses should contain exactly one argument (the index)",
            _BAD_METHOD + "parentheses should contain exactly one argument (the index)",
        ),
        (
            _SOURCE_TEXT,
            "'' + thisComp.layer",
            "function () { [native code] }",
            "E:Object of type Function found where a Number, Array, or Property "
            "is needed",
        ),
        (
            _SOURCE_TEXT,
            "thisComp.layer + 1",
            "E:Object of type  found where a Number, Array, or Property is needed",
            "E:Object of type Function found where a Number, Array, or Property "
            "is needed",
        ),
        (
            _SOURCE_TEXT,
            "String(thisLayer.toComp)",
            "function () { [native code] }",
            "\rfunction toComp() {\r    [native code]\r}\r",
        ),
        (_SOURCE_TEXT, "thisComp.layer.length", "0", "0"),
        (
            _SOURCE_TEXT,
            "var source = 'abc'; source",
            "abc",
            "E:this layer has no source",
        ),
        (_OPACITY, "var r = 7; try { r = metal } catch (e) { r = 9 } r", 9.0, 9.0),
        (
            _OPACITY,
            "var orientation = 40; orientation",
            40.0,
            "E:layer property named orientation only exists for 3D layers",
        ),
        (_OPACITY, "var text = 5; text", 5.0, 5.0),
        (
            _POSITION,
            " // nothing",
            "E:" + _UNDEFINED,
            "E:" + _UNDEFINED,
        ),
        (
            _CAMERA,
            "typeof thisLayer.effect == 'undefined' ? [1,2,3] : [4,5,6]",
            [1.0, 2.0, 3.0],
            [1.0, 2.0, 3.0],
        ),
        (
            _CAMERA,
            "thisLayer.mask(1); value",
            "E:TypeError: thisLayer.mask is not a function",
            "E:Function thisLayer.mask is undefined",
        ),
        # The fuzz run of 2026-12-06, `None` where the run has no legacy case.
        (
            _TEXT,
            '"" + thisComp.layer("FFX")(0).name',
            "E:index out of range",
            "E:Bad argument: index out of range",
        ),
        (_TEXT, '"" + thisComp.layer("FFX").effect(1)(0).name', "FFX", "FFX"),
        (
            _TEXT,
            '"" + thisLayer.transform(0).name',
            "E:index out of range",
            "E:Bad argument: index out of range",
        ),
        (
            _TEXT,
            '"" + thisLayer("transform").name',
            f"E:property or method named ‘transform’ in Class ‘Group’ {_NOT_FOUND}",
            f"E:property or method named ‘transform’ in Class ‘Layer’ {_NOT_FOUND}",
        ),
        (
            _SCALAR,
            "thisComp.layer(1, 2); 7",
            "E:when layer() has two arguments, the first must be a layer",
            "E:Bad argument: when layer() has two arguments, the first must be a layer",
        ),
        (_SCALAR, "hexToRgb(1); 7", "E:Bad argument", "E:Bad argument: Bad argument"),
        (
            _TEXT,
            '"" + typeof parent',
            "E:layer has no parent, can’t use .parent",
            "E:layer has no parent, can’t use .parent",
        ),
        (_TEXT, '"" + (add.name)', "bound ", "add"),
        (_TEXT, '"" + (typeof add)', "function", "function"),
        (_TEXT, '"" + (thisComp.layer.name)', "", None),
        (_TEXT, '"" + (add.call)', "function call() { [native code] }", None),
        (
            _SCALAR,
            "var r = 1; try { r = thisComp + 0; r = 2 } catch (e) { r = 3 } r",
            3.0,
            3.0,
        ),
        (_SCALAR, "var velocity = 5; velocity", 5.0, None),
        (_SCALAR, "posterizeTime(1, 2); 7", 7.0, 7.0),
        (_SCALAR, "thisProperty.smooth(1, 2, 3, 4); 7", 7.0, 7.0),
        (
            _SCALAR,
            "div([0, 0], [1, 2])",
            "E:second argument to div() must be a scalar",
            _BAD_METHOD + "second argument to div() must be a scalar",
        ),
        (
            _SCALAR,
            "mul([0, 0], [1, 2, 3])",
            "E:one argument to mul() must be a scalar",
            _BAD_METHOD + "one argument to mul() must be a scalar",
        ),
        (
            _SCALAR,
            "degreesToRadians(NaN)",
            "E:couldn’t turn result into numeric value",
            "E:invalid numeric result (divide by zero?)",
        ),
        # Probe p21.
        (_SOURCE_TEXT, 'if (true) "a" else "b"', f"E:{_ELSE}", "a"),
        (_SOURCE_TEXT, 'if (time > 99) loopOut("cycle") else "b"', f"E:{_ELSE}", "b"),
        (_OPACITY, "if (time >= 0) 30 else 40", f"E:{_ELSE}", 30.0),
        (
            _SOURCE_TEXT,
            '"" + thisComp.layer("FZ").transform.opacity[0]',
            "100",
            "100",
        ),
        (
            _SCALAR,
            'thisComp.layer("FZ").transform.opacity[1] + 1',
            "E:index 1 out of range for stream of dimension 1",
            "E:Bad argument: index 1 out of range for stream of dimension 1",
        ),
        (
            _SCALAR,
            "var r; try { r = thisComp - 1; r = 2 } catch (e) { r = 3 } r",
            3.0,
            3.0,
        ),
        (
            _SCALAR,
            "var r; try { r = thisLayer * 2; r = 2 } catch (e) { r = 3 } r",
            3.0,
            3.0,
        ),
        (_SCALAR, "var r; try { r = add - 1; r = 2 } catch (e) { r = 3 } r", 3.0, 3.0),
        (
            _SCALAR,
            "var r; try { var x = isNaN + 0; r = 6 } catch (e) { r = 7 } r",
            7.0,
            7.0,
        ),
        (
            _SOURCE_TEXT,
            '"" + (sourceRectAtTime() + 0)',
            f"E:{_OBJECT % 'Object'}",
            f"E:{_OBJECT % 'Object'}",
        ),
        (
            _SOURCE_TEXT,
            '"" + (thisComp + 1)',
            f"E:{_OBJECT % 'Comp'}",
            f"E:{_OBJECT % 'Comp'}",
        ),
        (_SCALAR, "typeof thisProject == 'object' ? 2 : 3", 2.0, 2.0),
        # Fuzz round 2.
        (_TEXT, '"" + (({}) + 1)', f"E:{_OBJECT % ''}", f"E:{_OBJECT % 'Object'}"),
        (
            _TEXT,
            '"" + (new Number(2) - 1)',
            f"E:{_OBJECT % ''}",
            f"E:{_OBJECT % 'Number'}",
        ),
        (
            _TEXT,
            '"" + ([thisComp] + 1)',
            f"E:{_OBJECT % 'Comp'}",
            f"E:{_OBJECT % 'Comp'}",
        ),
        (_TEXT, '"" + (-thisComp)', f"E:{_OBJECT % 'Comp'}", f"E:{_OBJECT % 'Comp'}"),
        (_TEXT, '"" + (-isNaN)', f"E:{_OBJECT % ''}", f"E:{_OBJECT % 'Function'}"),
        (
            _TEXT,
            '"" + (thisLayer.text.sourceText - 1)',
            f"E:{_OBJECT % 'TextProperty'}",
            f"E:{_OBJECT % 'TextProperty'}",
        ),
        (_TEXT, '"" + (thisLayer.text.sourceText + [1, 2])', "x1,2", "x1,2"),
        (_TEXT, '"" + ([] + 1)', f"E:{_UNDEFINED}", f"E:{_UNDEFINED}"),
        (
            _TEXT,
            '"" + thisComp.layer("FZ").transform.opacity[5]',
            "undefined",
            "E:Bad argument: index 5 out of range for stream of dimension 1",
        ),
        (
            _TEXT,
            '"" + thisComp.layer("FZ").transform.position[2]',
            "E:index 2 out of range for stream of dimension 2",
            "E:Bad argument: index 2 out of range for stream of dimension 2",
        ),
        (
            _TEXT,
            '"" + thisComp.layer("FT").text.sourceText[1]',
            "E:index 1 out of range for stream of dimension 1",
            "u",
        ),
        (_TEXT, '"" + thisComp.layer("FT").text.sourceText[5]', "undefined", "T"),
        (
            _TEXT,
            '"" + typeof thisComp.layer("FZ").layerStyle',
            "undefined",
            "undefined",
        ),
        (
            _TEXT,
            '"" + typeof thisComp.layer("FZ").materialOption',
            "undefined",
            "undefined",
        ),
        (
            _TEXT,
            '"" + typeof thisComp.layer("FZ3").materialOption',
            "function",
            "object",
        ),
        (_TEXT, '"" + typeof thisComp.layer("FCAM").audio', "undefined", "undefined"),
        (_SCALAR, "null", f"E:{_UNDEFINED}", 0.0),
        (_SCALAR, "[[1, 2], 3]", f"E:{_PIECE}", f"E:{_PIECE}"),
        (_SCALAR, "thisComp", f"E:{_OBJECT % 'Comp'}", f"E:{_OBJECT % 'Comp'}"),
        (
            _SCALAR,
            'thisComp.layer("FT").text.sourceText',
            f"E:{_OBJECT % 'TextProperty'}",
            f"E:{_OBJECT % 'TextProperty'}",
        ),
        (
            _POSITION_3D,
            "NaN",
            "E:couldn’t turn result into numeric value",
            "E:invalid numeric result (divide by zero?)",
        ),
        (
            _POSITION_3D,
            "5",
            "E:expression result must be of dimension 3, not 1",
            "E:expression result must be of dimension 3, not 1",
        ),
        (
            _POSITION_3D,
            "[1, 2, 3, 4, 5]",
            "E:expression result must be of dimension 3, not 5",
            "E:expression result must be of dimension 3, not 5",
        ),
        (
            _SCALAR,
            "div(-1, 0)",
            "E:invalid numeric result (divide by zero?)",
            "E:invalid numeric result (divide by zero?)",
        ),
        (
            _SCALAR,
            'hexToRgb("G0000000")',
            "E:Bad argument",
            "E:Bad argument: Bad argument",
        ),
        (
            _SCALAR,
            "cross([0, 0], 2.5)",
            "E:argument to cross() must be either 2d or 3d",
            _BAD_METHOD + "argument to cross() must be either 2d or 3d",
        ),
        (
            _SCALAR,
            "cross(1, [4, 5, 6])",
            "E:argument to cross() must be either 2d or 3d",
            "E:Bad argument: argument to cross() must be either 2d or 3d",
        ),
        (
            _TEXT,
            "footage(null).name",
            "E:couldn’t find footage named ‘’",
            "E:Bad argument: couldn’t find footage named ‘null’",
        ),
        (
            _SCALAR,
            "var r = 1; do r++ while (r < 3); r",
            "E:SyntaxError: Unexpected token 'while'",
            3.0,
        ),
        (_SCALAR, "if (true) 10 else", f"E:{_ELSE}", 10.0),
        # Fuzz round 3.
        (
            _TEXT,
            '"" + ([[thisComp]] - [1, 2])',
            f"E:{_OBJECT % 'Comp'}",
            f"E:{_OBJECT % 'Comp'}",
        ),
        (_TEXT, '"" + ([[1, 2]] * [1, 2])', f"E:{_PIECE}", f"E:{_PIECE}"),
        (_TEXT, '"" + (undefined - [1, 2])', f"E:{_UNDEFINED}", f"E:{_UNDEFINED}"),
        (
            _TEXT,
            '"" + ([1, 2] * [1, 2])',
            "E:one argument to mul() must be a scalar",
            "E:Bad argument: one argument to mul() must be a scalar",
        ),
        (_TEXT, '"" + ("a" + ({}))', "a[object Object]", f"E:{_OBJECT % 'Object'}"),
        (_TEXT, '"" + (+({}))', "NaN", f"E:{_OBJECT % 'Object'}"),
        (
            _TEXT,
            '"" + ("a" + thisComp.layer("FN").transform.rotation.key(1))',
            "a0",
            "E:invalid numeric result (divide by zero?)",
        ),
        (_SCALAR, 'thisComp.layer("FN").transform.rotation.key(1)', 0.0, 0.0),
        (
            _SCALAR,
            "[1, NaN]",
            "E:couldn’t turn result into numeric value",
            "E:invalid numeric result (divide by zero?)",
        ),
        (
            _SCALAR,
            "lookAt(null, [NaN, 1])",
            "E:argument 1 to lookAt must be a vector of length 2 or 3",
            _BAD_METHOD + "argument 1 to lookAt must be a vector of length 2 or 3",
        ),
        (
            ("FMSK", "ADBE Mask Parade", "ADBE Mask Atom", "ADBE Mask Shape"),
            "[1, 2]",
            "E:Object of type  found where a Property is needed",
            "E:Object of type Array found where a Property is needed",
        ),
    ],
)
def test_matches_after_effects(
    comp_f: CompItem, target: tuple, expr: str, js: object, es: object
) -> None:
    if "sourceRectAtTime" in expr and font_version_string(_TEXT_FONT) is None:
        # The text is measured before the result is refused.
        pytest.skip(f"{_TEXT_FONT} not installed")
    prop = _prop(comp_f, *target)
    assert _run(prop, expr, _JS) == js
    if es is not None:
        assert _run(prop, expr, _ES) == es


@needs_node
@pytest.mark.parametrize("ae_engine", [_JS, _ES])
def test_nested_expression_keeps_its_globals(comp_f: CompItem, ae_engine: str) -> None:
    opacity = _prop(comp_f, *_OPACITY)
    rotation = _prop(comp_f, *_SCALAR)
    rotation.expression = "x = 99; 5"
    assert _run(opacity, "x = 10; r = rotation + 0; x", ae_engine) == 10.0
    rotation.expression = "typeof x == 'undefined' ? 1 : 2"
    assert _run(opacity, "x = thisComp; r = rotation + 0; r", ae_engine) == 1.0


@needs_node
@pytest.mark.parametrize("ae_engine", [_JS, _ES])
@pytest.mark.parametrize(
    ("reader", "read", "want"),
    [
        ("rotation + 0", "undefinedThing", 0.0),
        (
            "var r; try { r = rotation + 0 } catch (e) { r = 55 } r",
            "undefinedThing",
            0.0,
        ),
        ("rotation.value + 1", "throw new Error('x')", 1.0),
        ("rotation + 1", " ", 1.0),
    ],
)
def test_failing_expression_reads_its_stored_value(
    comp_f: CompItem, ae_engine: str, reader: str, read: str, want: float
) -> None:
    rotation = _prop(comp_f, *_SCALAR)
    rotation.expression = read
    assert _run(_prop(comp_f, *_OPACITY), reader, ae_engine) == want


@needs_node
@pytest.mark.parametrize("ae_engine", [_JS, _ES])
@pytest.mark.parametrize(
    ("expr", "time", "want"),
    [
        ('loopOutDuration("continue")', 1.5, [399.9282, 249.9641, 0.0]),
        ('loopOutDuration("continue")', 2.0, [499.8564, 299.9282, 0.0]),
        ('loopOutDuration(type = "continue")', 1.5, [399.9282, 249.9641, 0.0]),
        ('loopInDuration("continue")', -1.0, [-99.8661, 0.067, 0.0]),
    ],
)
def test_duration_loops_continue(
    comp_f: CompItem, ae_engine: str, expr: str, time: float, want: list
) -> None:
    position = _prop(comp_f, *_POSITION)
    position.set_value_at_time(0, [100, 100, 0])
    position.set_value_at_time(1, [300, 200, 0])
    got = _run(position, expr, ae_engine, time)
    assert got == pytest.approx(want, abs=1e-4)


@needs_node
@pytest.mark.parametrize("ae_engine", [_JS, _ES])
def test_failing_expression_has_its_stored_velocity(
    comp_f: CompItem, ae_engine: str
) -> None:
    rotation = _prop(comp_f, *_SCALAR)
    rotation.set_value_at_time(0, 10)
    rotation.set_value_at_time(2, 90)
    rotation.expression = "time >= 1 ? undefinedThing : time * 10"
    opacity = _prop(comp_f, *_OPACITY)
    assert _run(opacity, "rotation.velocity + 1", ae_engine, 0.0) == 11.0
    # AE 2026 reads 41 at the last key, where the stream's own velocity is 40.
    assert _run(opacity, "rotation.velocity + 1", ae_engine, 2.0) == 41.0


@needs_node
@pytest.mark.parametrize("ae_engine", [_JS, _ES])
def test_kept_value_follows_the_running_expressions(
    comp_f: CompItem, ae_engine: str
) -> None:
    rotation = _prop(comp_f, "FN", "ADBE Transform Group", "ADBE Rotate Z")
    opacity = _prop(comp_f, *_OPACITY)
    rotation.expression = (
        'time > 0.5 ? thisComp.layer("FZ").transform.opacity.valueAtTime(0) : 7'
    )
    opacity.expression = 'thisComp.layer("FN").transform.rotation.valueAtTime(0) + 1'
    reader = (
        'var a = thisComp.layer("FZ").transform.opacity.valueAtTime(0); '
        'thisComp.layer("FN").transform.rotation.valueAtTime(1)'
    )
    # Read alone, FN's Rotation at 1 s cuts the Opacity that reads it back.
    assert _run(rotation, rotation.expression, ae_engine, 1.0) == 1.0
    assert _run(_prop(comp_f, *_SCALAR), reader, ae_engine) == 1.0


@needs_node
def test_caught_unsupported_member_fails(comp_f: CompItem) -> None:
    expr = 'var r; try { footage("fuzz_data.json").sourceData; r = 2 } catch (e) { r = 3 } r'
    assert _run(_prop(comp_f, *_OPACITY), expr, _JS) == (
        "E:sourceData of a JSON file is not supported"
    )


@needs_node
@pytest.mark.parametrize("ae_engine", [_JS, _ES])
def test_failing_unkeyed_stream_stands_still(comp_f: CompItem, ae_engine: str) -> None:
    scale = _prop(comp_f, "FZ", "ADBE Transform Group", "ADBE Scale")
    scale.expression = "undefinedThing"
    reader = '"" + thisComp.layer("FZ").transform.scale.velocity'
    assert _run(_prop(comp_f, *_TEXT), reader, ae_engine) == "0,0"


@needs_node
def test_audio_levels_expression_value_is_the_stored_value(comp_f: CompItem) -> None:
    levels = _prop(comp_f, "FZ", "ADBE Audio Group", "ADBE Audio Levels")
    levels.value = [1.0, 2.0]
    assert _run(levels, "value", _JS) == [1.0, 2.0]


@needs_node
def test_audio_levels_velocity_swaps_the_channels(comp_f: CompItem) -> None:
    levels = _prop(comp_f, "FZ", "ADBE Audio Group", "ADBE Audio Levels")
    levels.set_value_at_time(1, [0, 0])
    levels.set_value_at_time(3, [10, 20])
    # AE 2026 gives [5, 10] and [0, 10].
    assert _run(levels, "velocityAtTime(time)", _JS, 2.0) == pytest.approx([5, 10])
    got = _run(levels, "[velocityAtTime(time)[0], 0]", _JS, 2.0)
    assert got == pytest.approx([0, 10])


@needs_node
def test_flat_position_moves_at_its_stored_3d_rate(comp_f: CompItem) -> None:
    position = _prop(comp_f, *_POSITION)
    position.set_value_at_time(1, [0, 0, 0])
    position.set_value_at_time(3, [10, 20, 30])
    # AE 2026, the X and Y direction at the rate along the stored Z.
    got = _run(position, "velocityAtTime(time)", _JS, 2.0)
    assert got == pytest.approx([8.364586803314394, 16.729173606628787, 0.0])
    got = _run(position, "[speedAtTime(time), 0]", _JS, 2.0)
    assert got == pytest.approx([18.70378469590865, 0.0, 0.0])


@needs_node
def test_flat_z_only_motion_keeps_its_speed(comp_f: CompItem) -> None:
    position = _prop(comp_f, *_POSITION)
    position.set_value_at_time(1, [100, 100, 0])
    position.set_value_at_time(3, [100, 100, 30])
    got = _run(position, "[speedAtTime(time), 0]", _JS, 2.0)
    assert got == pytest.approx([14.996389909239952, 0.0, 0.0])


@needs_node
@pytest.mark.parametrize("ae_engine", [_JS, _ES])
def test_two_value_result_sets_z(comp_f: CompItem, ae_engine: str) -> None:
    # AE 2026 whatever the stored Z, on a 2-D or a 3-D layer.
    assert _run(_prop(comp_f, *_CAMERA), "[50, 60]", ae_engine) == [50.0, 60.0, 0.0]
    scale = _prop(comp_f, "FZ", "ADBE Transform Group", "ADBE Scale")
    assert _run(scale, "[50, 60]", ae_engine) == [50.0, 60.0, 100.0]


@needs_node
def test_text_animator_3d_value_ignores_z(comp_f: CompItem) -> None:
    layer = comp_f.layer(name="FZT")
    animators = layer["ADBE Text Properties"]["ADBE Text Animators"]
    animator = cast("PropertyGroup", animators.add_property("ADBE Text Animator"))
    group = cast("PropertyGroup", animator["ADBE Text Animator Properties"])
    scale = cast("Property", group.add_property("ADBE Text Scale 3D"))
    scale.set_value_at_time(1, [100, 100, 100])
    scale.set_value_at_time(3, [110, 120, 130])
    # AE 2026 without per-character 3D, on a 2-D or a 3-D layer.
    assert scale.value_at_time(2) == pytest.approx([105, 110, 100])
    assert _run(scale, "[50, 60, 70]", _JS, 2.0) == [50.0, 60.0, 100.0]
    assert _run(scale, "value[2]", _JS, 2.0) == f"E:{_UNDEFINED}"
    layer.three_d_per_char = True
    assert scale.value_at_time(2) == pytest.approx([105, 110, 115])
    assert _run(scale, "[50, 60]", _JS, 2.0) == [50.0, 60.0, 100.0]


@needs_node
def test_expression_selector_amount_ignores_its_expression(comp_f: CompItem) -> None:
    layer = comp_f.layer(name="FZT")
    animators = layer["ADBE Text Properties"]["ADBE Text Animators"]
    animator = cast("PropertyGroup", animators.add_property("ADBE Text Animator"))
    selectors = cast("PropertyGroup", animator["ADBE Text Selectors"])
    selector = cast(
        "PropertyGroup", selectors.add_property("ADBE Text Expressible Selector")
    )
    amount = cast("Property", selector["ADBE Text Expressible Amount"])
    # AE 2026 reports the Amount itself, with no error.
    assert _run(amount, "[10, 20, 30]", _JS) == [100.0, 100.0, 100.0]
    assert _run(amount, "time * 10", _JS) == [100.0, 100.0, 100.0]
    amount.set_value_at_time(1, [0, 0, 0])
    amount.set_value_at_time(3, [50, 60, 70])
    rotation = _prop(comp_f, "FZT", "ADBE Transform Group", "ADBE Rotate Z")
    reader = "text.animator(1).selector(1).amount.velocity[0]"
    assert _run(rotation, reader, _JS, 2.0) == pytest.approx(25.0)
    # Read from elsewhere, an Amount with an expression stands still.
    amount.expression = "[10, 20, 30]"
    assert _run(rotation, reader, _JS, 2.0) == 0.0


@needs_node
def test_changed_builtin_does_not_reach_the_next_evaluation(comp_f: CompItem) -> None:
    opacity = _prop(comp_f, *_OPACITY)
    assert _run(opacity, "Math = 5; 1", _JS) == 1.0
    assert _run(opacity, "Math.max(1, 4)", _ES) == 4.0


@needs_node
@pytest.mark.parametrize(
    ("text", "fields"),
    [
        ("2020-01-15", "1920, 7, 11"),
        ("2020/01/15 10:30", "1920, 7, 11, 10, 30"),
        ("2020-01-01T12:34:56Z", "1906, 7, 12, 12, 34, 56"),
        ("1999-12-31", "2097, 6, 12"),
        ("2020-12-15", "2083, 3, 12"),
        ("2020-13-01", "2069, 3, 13"),
        ("31/12/2020", "2022, 6, 12"),
        ("1/2/20", "1920, 0, 2"),
        ("Jan 1 20", "1920, 0, 1"),
        ("5", "1970, 0, 5"),
        ("99", "1999, 0, 1"),
        ("2020", "2020, 0, 1"),
        ("x", "1970, 0, 1"),
        ("2020-01", None),
        ("Jan 1 2020 10:00:00.5", None),
        ("2020-01-01T12:34:56.789Z", None),
        ("2020-01-01T00:00:00+02:00", None),
        ("+002020-01-01", None),
    ],
)
def test_legacy_date_text(comp_f: CompItem, text: str, fields: str | None) -> None:
    # Against a local time, so the check holds in any time zone.
    expr = f'"" + Date.parse("{text}")'
    if fields is not None:
        expr = f'"" + (Date.parse("{text}") - new Date({fields}).getTime())'
    want = "NaN" if fields is None else "0"
    assert _run(_prop(comp_f, *_TEXT), expr, _ES) == want


@needs_node
@pytest.mark.parametrize(
    ("expr", "want"),
    [
        ("pointOnPath(0.49)", [98.0054132515173, 0.0]),
        # Within 0.1 % of a segment's end, the end.
        ("pointOnPath(0.4995)", [100.0, 0.0]),
        ("pointOnPath(0.50005)", [100.0, 0.0033041138911163188]),
        ("pointOnPath(0.999)", [100.0, 99.80723597112471]),
        ("pointOnPath(0.9999)", [100.0, 100.0]),
        ("pointOnPath(0.25)", [50.000000000000014, 0.0]),
        ("tangentOnPath(0.5)", [0.0, 1.0]),
    ],
)
def test_path_walk_matches_after_effects(
    comp_f: CompItem, expr: str, want: list[float]
) -> None:
    # The values AE 2026 reports for the same open path on a 400 x 400 solid.
    layer = comp_f.layer(name="FZ")
    mask = cast(
        "PropertyGroup", layer["ADBE Mask Parade"].add_property("ADBE Mask Atom")
    )
    mask["ADBE Mask Shape"].value = Shape([[0, 0], [100, 0], [100, 100]], closed=False)
    reader = _prop(comp_f, *_SCALAR)
    for k in (0, 1):
        got = _run(reader, f'thisComp.layer("FZ").mask(1).maskPath.{expr}[{k}]', _JS)
        assert got == want[k]


@needs_node
@pytest.mark.parametrize(
    ("expr", "want"),
    [
        # The camera's own origin through its matrix and that matrix's inverse.
        (
            'thisComp.layer("FCAM").toComp([0, 0, 0])',
            "-3.3651303965598344e-13,-6.139089236967266e-14,-1.0000000000002274",
        ),
        (
            'thisComp.layer("FLGT").toComp([-3, 4], 0.5)',
            "-50.605382795792465,92.98457550781211,2164.1207890382675",
        ),
        (
            'thisComp.layer("FLGT").fromComp([1, 2], 2.9999)',
            "784.8701792263681,255.89777012003492,-475.8989989065703",
        ),
        (
            'thisComp.layer("FCAM").fromWorld([3, 4, 12])',
            "-952.8745347049028,-525.4291765900862,1376.2715217204707",
        ),
        (
            'thisComp.layer("FCAM").fromCompToSurface([-3, 4], 1e5)',
            "-277.943559184952,-102.76320655625315",
        ),
    ],
)
def test_space_conversions_match_after_effects(
    comp_f: CompItem, expr: str, want: str
) -> None:
    # The values AE 2026 reports, to the last digit.
    assert _run(_prop(comp_f, *_TEXT), f'"" + {expr}', _JS) == want


@pytest.mark.parametrize(
    ("layer", "time", "want"),
    [
        # LINEAR keys, the share of ticks gone at the time snapped to a tick.
        ("GO2", 1.9, [26.999511718750004, 0.0, 90.0]),
        # Eased keys.
        ("GO3", 0.25, [0.0, 0.0, 5.156896036472376]),
        ("GO3", 0.5, [0.0, 0.0, 18.75126562500142]),
    ],
)
def test_orientation_blend_matches_after_effects(
    layer: str, time: float, want: list[float]
) -> None:
    # The values AE 2026 reports, to the last bit.
    comp = get_comp(parse_project_fresh(_PROBE), "G")
    orientation = _prop(comp, layer, "ADBE Transform Group", "ADBE Orientation")
    assert orientation.value_at_time(time) == want


@needs_node
def test_path_rates_are_not_evaluated(comp_f: CompItem) -> None:
    expr = '"" + thisComp.layer("FMSK").mask(1).maskPath.velocity'
    text = _prop(comp_f, *_TEXT)
    # A path has no velocity (AE 2026).
    assert _run(text, expr, _JS) == "undefined"
    assert _run(text, expr, _ES) == (
        f"E:property or method named ‘velocity’ in Class ‘PathProperty’ {_NOT_FOUND}"
    )


@needs_node
def test_nested_read_is_in_expression_units(comp_f: CompItem) -> None:
    layer = comp_f.layer(name="FZ")
    shadow = layer["ADBE Effect Parade"].add_property("ADBE Drop Shadow")
    opacity = cast("Property", shadow["ADBE Drop Shadow-0002"])
    reader = 'effect("Drop Shadow")("Opacity") + 0'
    rotation = _prop(comp_f, *_SCALAR)
    assert _run(rotation, reader, _JS) == 50.0
    opacity.expression = "40"
    assert _run(rotation, reader, _JS) == 40.0


@needs_node
def test_unsupported_member_fails_the_reader(comp_f: CompItem) -> None:
    rotation = _prop(comp_f, *_SCALAR)
    rotation.expression = 'footage("fuzz_data.json").sourceData; 5'
    assert _run(_prop(comp_f, *_OPACITY), "rotation + 1", _JS) == (
        "E:sourceData of a JSON file is not supported"
    )


@needs_node
def test_long_chain_evaluates(comp_f: CompItem) -> None:
    nulls = [comp_f.add_null() for _ in range(70)]
    opacities = []
    for i, layer in enumerate(nulls):
        layer.name = f"N{i}"
        opacities.append(layer.transform["Opacity"])
    opacities[0].value = 37.0
    for i in range(1, len(opacities)):
        opacities[i].expression = f'thisComp.layer("N{i - 1}").transform.opacity'
    # AE evaluates at least 40 deep, py_aep stops at 64.
    assert _run(opacities[40], opacities[40].expression, _JS) == 37.0
    assert _run(opacities[69], opacities[69].expression, _JS) == (
        "E:expression reference chain too deep"
    )


@needs_node
def test_infinite_time_is_held(comp_f: CompItem) -> None:
    opacity = _prop(comp_f, *_OPACITY)
    opacity.expression = "time * 10"
    assert opacity.value_at_time(math.inf, pre_expression=False) == 100.0
    assert opacity.value_at_time(-math.inf, pre_expression=False) == 0.0


@needs_node
def test_blank_expression_reports_the_stored_value(comp_f: CompItem) -> None:
    position = _prop(comp_f, *_POSITION)
    stored = position.value
    position.expression = " "
    assert position.value == stored
    assert position.expression_error == _UNDEFINED


@needs_node
def test_host_bug_in_a_try_still_fails(
    comp_f: CompItem,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(self: object, *args: object) -> float:
        raise KeyError("broken")

    opacity = _prop(comp_f, *_OPACITY)
    opacity.expression = "x"
    assert opacity.value == 100.0
    assert opacity.expression_error
    engine = get_engine()
    assert engine is not None and engine.proc is not None
    pid = engine.proc.pid
    monkeypatch.setattr(host.EvalContext, "_noise", broken)
    opacity.expression = "var r = 5; try { r = noise(1) } catch (e) {} r"
    with caplog.at_level(logging.WARNING, logger="py_aep.expressions"):
        assert opacity.value == 100.0
    assert opacity.expression_error == ""
    assert caplog.records[-1].exc_info is not None
    # The bug fails the evaluation without ending Node.
    assert engine.proc.pid == pid


def test_missing_json_footage_is_an_expression_error() -> None:
    item = types.SimpleNamespace(file=str(SAMPLES_DIR / "missing" / "data.json"))
    source = host.HSource(cast("host.EvalContext", None), cast("FootageItem", item))
    with pytest.raises(ExprError, match="cannot read the footage file"):
        source.get("sourceText")
