"""V8 in a Node subprocess, the host calls answered over a pipe."""

from __future__ import annotations

import functools
import importlib.util
import json
import os
import shutil
import subprocess
import threading
import time
import weakref
from typing import TYPE_CHECKING, cast

from ..enums.property import PropertyValueType
from .bridge import JS_DIR, Bridge, js_sources
from .ops import ExprError

if TYPE_CHECKING:
    from typing import IO

    from .host import EvalContext

_HOST = os.path.join(JS_DIR, "node_host.js")
_PROFILES = os.path.join(JS_DIR, "profiles.json")

# Names the Node executable, searched before the nodejs-wheel-binaries
# package and PATH.
NODE_ENV = "PY_AEP_NODE"


def _accepts_permission(path: str) -> bool:
    """Node 22.13 and later run with `--permission`, older ones refuse it."""
    try:
        done = subprocess.run(
            [path, "--permission", "-e", ""],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


def find_node() -> str | None:
    """The Node executable expressions run in, or None without Node 22.13
    or later."""
    paths = []
    named = os.environ.get(NODE_ENV)
    if named:
        paths.append(named)
    spec = importlib.util.find_spec("nodejs_wheel")
    if spec is not None and spec.origin is not None:
        root = os.path.dirname(spec.origin)
        if os.name == "nt":
            paths.append(os.path.join(root, "node.exe"))
        else:
            paths.append(os.path.join(root, "bin", "node"))
    found = shutil.which("node")
    if found:
        paths.append(found)
    for path in paths:
        if _accepts_permission(path):
            return path
    return None


@functools.lru_cache(maxsize=None)
def get_engine() -> NodeEngine | None:
    """The process's engine, or None without Node 22.13 or later."""
    node = find_node()
    if node is None:
        return None
    return NodeEngine(node)


def _end(proc: subprocess.Popen, pid: int) -> None:
    # A forked child leaves its parent's Node alone.
    if os.getpid() != pid:
        return
    proc.kill()
    proc.wait()
    cast("IO[bytes]", proc.stdin).close()
    cast("IO[bytes]", proc.stdout).close()


def _watch(ref: weakref.ref[NodeEngine], wake: threading.Event) -> None:
    """Ends Node once an evaluation has run out of JavaScript time. Holds the
    engine weakly and returns once it is freed."""
    timeout = None
    while True:
        wake.wait(timeout)
        wake.clear()
        engine = ref()
        if engine is None:
            return
        timeout = engine._check()
        del engine


class NodeEngine:
    """One Node process, started on first use and again after a timeout or a
    crash. Each profile in `js/profiles.json` runs in a realm of its own,
    `js25` for AE 2025-2026 and `js22` for older."""

    # Seconds of JavaScript an evaluation may run before Node is ended. The
    # time Python spends answering host calls does not count.
    TIMEOUT = 5.0
    # Failed starts in a row after which the engine stays off.
    MAX_FAILURES = 3

    def __init__(self, node: str) -> None:
        self.node = node
        self.depth = 0
        self.failures = 0
        self.timed_out = False
        self.proc: subprocess.Popen | None = None
        # The Python process that started Node.
        self.pid = 0
        self.realms: set[str] = set()
        # A host call can evaluate another property on the same thread.
        self._lock = threading.RLock()
        self._finalizer: weakref.finalize | None = None
        # JavaScript seconds the running evaluation has spent, and when the
        # JavaScript side last took over, None while Python has the turn.
        self.armed = False
        self.spent = 0.0
        self.js_since: float | None = None
        self._wake = threading.Event()
        self._watcher: threading.Thread | None = None

    def _check(self) -> float | None:
        """Ends Node when the evaluation is out of time, else the seconds it
        has left."""
        if not self.armed:
            return None
        spent = self.spent
        since = self.js_since
        if since is not None:
            spent += time.monotonic() - since
        left = self.TIMEOUT - spent
        if left > 0:
            return left
        self.armed = False
        self.timed_out = True
        self._kill()
        return None

    def _kill(self) -> None:
        # Waits, so the next evaluation sees it gone and starts another.
        if self.proc is not None:
            try:
                self.proc.kill()
            except ProcessLookupError:
                # Node ended on its own, or the timer's kill came first.
                pass
            self.proc.wait()

    def _start(self) -> None:
        if self.failures >= self.MAX_FAILURES:
            raise ExprError("node host cannot start")
        if self._finalizer is not None:
            self._finalizer()
        self.realms = set()
        if self._watcher is None or not self._watcher.is_alive():
            # A forked child has no watchdog, and its copy of the event may
            # hold the parent's waiter.
            wake = self._wake = threading.Event()
            ref = weakref.ref(self, lambda _ref: wake.set())
            self._watcher = threading.Thread(
                target=_watch, args=(ref, wake), daemon=True
            )
            self._watcher.start()
        # The permission model refuses child processes, workers and file
        # access beyond the host script.
        try:
            self.proc = subprocess.Popen(
                [self.node, "--permission", f"--allow-fs-read={_HOST}", _HOST],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
            )
        except OSError:
            self.failures += 1
            self.proc = None
            raise ExprError("node host cannot start") from None
        self.pid = os.getpid()
        self._finalizer = weakref.finalize(self, _end, self.proc, self.pid)
        self.stdin = cast("IO[bytes]", self.proc.stdin)
        self.stdout = cast("IO[bytes]", self.proc.stdout)

    def _realm(self, ctx: EvalContext) -> None:
        profile = ctx.profile
        with open(_PROFILES, encoding="utf-8") as f:
            data = json.load(f)
        spec = data["profiles"][profile]
        keep = []
        for name in data["globals"]:
            if name not in spec["drop"]:
                keep.append(name)
        # AE's host classes, the members the profile's AE versions lack left out.
        classes = {}
        for name, cls in data["classes"].items():
            drop = spec.get("class_drop", {}).get(name, [])
            members = [m for m in cls["members"] if m not in drop]
            classes[name] = {"parent": cls["parent"], "members": members}
        self._send(
            {
                "op": "realm",
                "name": profile,
                "sources": js_sources(),
                "ecma": spec["ecma"],
                "keep": keep,
                "mask": spec["hide"],
                "names": ctx.scope_names(),
                "classes": classes,
            }
        )
        self._read()
        self.realms.add(profile)

    def _ready(self, ctx: EvalContext) -> None:
        """Starts Node if it is not running for this process, and the
        profile's realm if it has none."""
        if self.proc is None or self.proc.poll() is not None or self.pid != os.getpid():
            self._start()
            try:
                self._realm(ctx)
            except ExprError:
                self.failures += 1
                raise
            self.failures = 0
        elif ctx.profile not in self.realms:
            self._realm(ctx)

    def _write(self, data: bytes) -> None:
        try:
            self.stdin.write(data)
            self.stdin.flush()
        except OSError:
            raise ExprError(self._gone()) from None
        if self.armed:
            self.js_since = time.monotonic()

    def _send(self, msg: dict) -> None:
        self._write(json.dumps(msg).encode("utf-8") + b"\n")

    def _read(self) -> dict:
        line = self.stdout.readline()
        since = self.js_since
        if since is not None:
            # In this order the watchdog never counts a stretch twice.
            self.js_since = None
            self.spent += time.monotonic() - since
        if not line:
            raise ExprError(self._gone())
        return json.loads(line.decode("utf-8"))

    def _gone(self) -> str:
        return "expression timeout" if self.timed_out else "node host exited"

    def evaluate(self, expr: str, ctx: EvalContext) -> object:
        with self._lock:
            if self.depth == 0:
                self.timed_out = False
                self._ready(ctx)
                self.spent = 0.0
                self.js_since = None
                self.armed = True
                self._wake.set()
            self.depth += 1
            try:
                return self._evaluate(expr, ctx)
            finally:
                self.depth -= 1
                if self.depth == 0:
                    self.armed = False

    def _evaluate(self, expr: str, ctx: EvalContext) -> object:
        # An expression can read a property that carries one. The nested
        # evaluation has its own bridge.
        bridge = Bridge(ctx)
        try:
            self._send(
                {
                    "op": "eval",
                    "profile": ctx.profile,
                    "src": expr,
                    "legacy": ctx.legacy,
                    "text": ctx.prop.property_value_type
                    == PropertyValueType.TEXT_DOCUMENT,
                }
            )
            while True:
                m = self._read()
                op = m["op"]
                if op in ("result", "error"):
                    break
                if op == "get":
                    value = bridge.get(m["hid"], m["name"])
                elif op == "call":
                    value = bridge.call(m["hid"], m["args"])
                elif op == "text":
                    value = bridge.text(m["hid"])
                elif op == "scope_get":
                    value = bridge.scope_get(m["name"])
                else:
                    value = bridge.scope_has(m["name"])
                # A reply is "R" and the value.
                self._write(b"R" + json.dumps(value).encode("utf-8") + b"\n")
        except BaseException:
            # Node may wait for a reply that will not come.
            self._kill()
            raise
        # A py_aep bug or what py_aep cannot evaluate fails the evaluation,
        # even when the expression caught it.
        if bridge.bug is not None:
            raise bridge.bug
        if bridge.unsupported is not None:
            raise bridge.unsupported
        if op == "result":
            return bridge.inp(m["value"])
        # Some AE errors carry no type name, and the legacy engine prints none.
        text = m["message"]
        if m["name"] and not ctx.legacy:
            text = f"{m['name']}: {text}"
        raise ExprError(text[:200])
