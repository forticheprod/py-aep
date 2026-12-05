"""V8 in a Node subprocess, the host calls answered over a pipe."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from typing import TYPE_CHECKING, cast

from ..enums.property import PropertyValueType
from .bridge import JS_DIR, Bridge, js_sources
from .ops import ExprError

if TYPE_CHECKING:
    from typing import IO

    from .host import EvalContext

_HOST = os.path.join(JS_DIR, "node_host.js")
_PROFILES = os.path.join(JS_DIR, "profiles.json")


class NodeEngine:
    """One Node process. `profile` names the JavaScript engine's profile in
    `js/profiles.json`, `js25` for AE 2025-2026 and `js22` for older."""

    # Seconds an expression may run before the Node process is ended.
    TIMEOUT = 5.0

    def __init__(self, profile: str = "js25") -> None:
        self.profile = profile
        self.depth = 0
        self.timed_out = False
        # When the running expression must stop, or None between them.
        self.deadline: float | None = None
        self._start()
        threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self) -> None:
        while True:
            time.sleep(0.1)
            deadline = self.deadline
            if deadline is not None and time.monotonic() > deadline:
                self.deadline = None
                self.timed_out = True
                self.proc.kill()

    def _start(self) -> None:
        # The permission model refuses child processes, workers and file
        # access beyond the host script.
        self.proc = subprocess.Popen(
            ["node", "--permission", f"--allow-fs-read={_HOST}", _HOST],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        self.stdin = cast("IO[bytes]", self.proc.stdin)
        self.stdout = cast("IO[bytes]", self.proc.stdout)
        with open(_PROFILES, encoding="utf-8") as f:
            data = json.load(f)
        profile = data["profiles"][self.profile]
        keep = []
        for name in data["globals"]:
            if name not in profile["drop"]:
                keep.append(name)
        self._send(
            {
                "op": "load",
                "sources": js_sources(),
                "ecma": profile["ecma"],
                "keep": keep,
                "mask": profile["hide"],
            }
        )
        self._read()

    def _send(self, msg: dict) -> None:
        try:
            self.stdin.write(json.dumps(msg).encode("utf-8") + b"\n")
            self.stdin.flush()
        except OSError:
            raise ExprError(self._gone()) from None

    def _read(self) -> dict:
        line = self.stdout.readline()
        if not line:
            raise ExprError(self._gone())
        return json.loads(line.decode("utf-8"))

    def _gone(self) -> str:
        return "expression timeout" if self.timed_out else "node host exited"

    def evaluate(self, expr: str, ctx: EvalContext) -> object:
        if self.depth == 0:
            if self.proc.poll() is not None:
                self._start()
            self.timed_out = False
            self.deadline = time.monotonic() + self.TIMEOUT
        self.depth += 1
        try:
            return self._evaluate(expr, ctx)
        finally:
            self.depth -= 1
            if self.depth == 0:
                self.deadline = None

    def _evaluate(self, expr: str, ctx: EvalContext) -> object:
        # An expression can read a property that carries one. The nested
        # evaluation has its own bridge.
        bridge = Bridge(ctx)
        self._send(
            {
                "op": "eval",
                "src": expr,
                "legacy": ctx.legacy,
                "text": ctx.prop.property_value_type == PropertyValueType.TEXT_DOCUMENT,
            }
        )
        while True:
            m = self._read()
            op = m["op"]
            if op == "result":
                return bridge.result(m["value"])
            if op == "error":
                # Some AE errors carry no type name.
                text = m["message"]
                if m["name"]:
                    text = f"{m['name']}: {text}"
                raise ExprError(text[:200])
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
            self._send({"op": "reply", "value": value})
