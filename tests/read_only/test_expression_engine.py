"""The Node engine's life cycle: start, realms, timeout, crash, desync, fork,
nested evaluation and release."""

from __future__ import annotations

import gc
import os
import sys
import time
import weakref
from typing import TYPE_CHECKING

import pytest
from helpers import SAMPLES_DIR, parse_project

from py_aep.expressions import host
from py_aep.expressions.engine import NodeEngine, find_node
from py_aep.expressions.ops import ExprError

if TYPE_CHECKING:
    from py_aep.models.properties.property import Property

NODE = find_node()
pytestmark = pytest.mark.skipif(NODE is None, reason="needs Node 22.13 or later")


def _transform(name: str) -> Property:
    project = parse_project(SAMPLES_DIR / "models" / "property" / "expression.aep")
    comp = next(c for c in project.compositions if c.name == "expression_enabled")
    return comp.layers[0].transform[name]


@pytest.fixture
def engine() -> NodeEngine:
    return NodeEngine(str(NODE))


def _run(engine: NodeEngine, expr: str, profile: str = "js25") -> object:
    opacity = _transform("Opacity")
    return host.evaluate_property(
        engine, opacity, 0.0, "javascript-1.0", expr=expr, profile=profile
    )


def test_starts_on_first_use(engine: NodeEngine) -> None:
    assert engine.proc is None
    assert _run(engine, "1 + 1") == 2.0
    assert engine.proc is not None
    assert engine.proc.poll() is None


def test_profiles_run_in_their_own_realm(engine: NodeEngine) -> None:
    assert _run(engine, "[].findLast ? 1 : 0", "js25") == 1.0
    assert _run(engine, "[].findLast ? 1 : 0", "js22") == 0.0
    # A built-in changed by one expression stays in its realm.
    assert _run(engine, "Math.max = function () { return 7; }; 1", "js22") == 1.0
    assert _run(engine, "Math.max(1, 2)", "js25") == 2.0
    assert engine.realms == {"js25", "js22"}


def test_node_globals_are_out_of_reach(engine: NodeEngine) -> None:
    expr = "(typeof process + typeof require + typeof Buffer).length"
    assert _run(engine, expr) == len("undefined") * 3


def test_timeout_ends_node_and_restarts(engine: NodeEngine) -> None:
    engine.TIMEOUT = 0.5
    with pytest.raises(ExprError, match="expression timeout"):
        _run(engine, "while (true) {}")
    assert _run(engine, "3") == 3.0


def test_python_time_does_not_count(
    engine: NodeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine.TIMEOUT = 0.5
    lookup = host.EvalContext.lookup

    def slow(self: host.EvalContext, name: str) -> object:
        time.sleep(0.2)
        return lookup(self, name)

    monkeypatch.setattr(host.EvalContext, "lookup", slow)
    assert _run(engine, "time + time + time + time + time") == 0.0


def test_crash_restarts(engine: NodeEngine) -> None:
    assert _run(engine, "1") == 1.0
    assert engine.proc is not None
    engine.proc.kill()
    engine.proc.wait()
    assert _run(engine, "2") == 2.0


def test_python_error_in_host_call_restarts(
    engine: NodeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(self: host.EvalContext, name: str) -> object:
        raise RuntimeError("host bug")

    assert _run(engine, "1") == 1.0
    first = engine.proc
    monkeypatch.setattr(host.EvalContext, "lookup", broken)
    with pytest.raises(RuntimeError, match="host bug"):
        _run(engine, "time")
    monkeypatch.undo()
    assert _run(engine, "4") == 4.0
    assert engine.proc is not first


def test_failed_starts_stop_trying() -> None:
    engine = NodeEngine(os.path.join(str(SAMPLES_DIR), "no-node-here"))
    for _ in range(NodeEngine.MAX_FAILURES + 2):
        with pytest.raises(ExprError, match="node host cannot start"):
            _run(engine, "1")
    assert engine.failures == NodeEngine.MAX_FAILURES


def test_nested_evaluation(engine: NodeEngine) -> None:
    position = _transform("Position")
    expected = host.evaluate_property(engine, position, 0.0, "javascript-1.0")
    assert _run(engine, "transform.position[0]") == expected[0]


def test_freed_engine_ends_node() -> None:
    engine = NodeEngine(str(NODE))
    assert _run(engine, "1") == 1.0
    proc = engine.proc
    assert proc is not None
    ref = weakref.ref(engine)
    del engine
    gc.collect()
    assert ref() is None
    assert proc.poll() is not None


@pytest.mark.skipif(sys.platform == "win32", reason="needs os.fork")
def test_forked_child_starts_its_own_node(engine: NodeEngine) -> None:
    assert _run(engine, "1") == 1.0
    parent = engine.proc
    pid = os.fork()
    if pid == 0:
        ok = _run(engine, "5") == 5.0 and engine.proc is not parent
        os._exit(0 if ok else 1)
    _, status = os.waitpid(pid, 0)
    assert os.WEXITSTATUS(status) == 0
    assert parent is not None
    assert parent.poll() is None
    assert _run(engine, "6") == 6.0
