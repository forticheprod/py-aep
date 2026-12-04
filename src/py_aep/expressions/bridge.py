"""JSON marshalling between the JavaScript engine and the Python host."""

from __future__ import annotations

import math
import os
from typing import TYPE_CHECKING

from .host import MISSING, HostFn, HostObject, MissingMember, missing_member
from .ops import ExprError, js_str

if TYPE_CHECKING:
    from typing import Callable

    from .host import EvalContext

JS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "js")
_VENDOR = os.path.join(JS_DIR, "vendor")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def js_sources() -> list[str]:
    """acorn (UMD), astring (CommonJS, wrapped) and the prelude, in order."""
    astring = _read(os.path.join(_VENDOR, "astring.js"))
    return [
        _read(os.path.join(_VENDOR, "acorn.js")),
        "(function (global) { var exports = {}; var module = {exports: exports};\n"
        + astring
        + "\nglobal.astring = exports; })(this);",
        _read(os.path.join(JS_DIR, "prelude.js")),
    ]


class Bridge:
    def __init__(self, ctx: EvalContext) -> None:
        self.ctx = ctx
        self.objs: dict[int, HostObject | HostFn] = {}
        self.ids: dict[int, int] = {}

    def ref(self, obj: HostObject | HostFn) -> dict:
        key = id(obj)
        hid = self.ids.get(key)
        if hid is None:
            hid = len(self.objs) + 1
            self.objs[hid] = obj
            self.ids[key] = hid
        # What the JS side needs to know of it without asking.
        out: dict = {"__h": hid}
        if getattr(obj, "js_type", "function") == "object":
            out["__o"] = 1
        if isinstance(obj, HostFn):
            out["__f"] = 1
        kind = getattr(obj, "legacy_type", None)
        if kind:
            out["__t"] = kind
        return out

    def out(self, v: object) -> object:
        if v is MISSING:
            return {"__u": 1}
        if isinstance(v, (HostObject, HostFn)):
            return self.ref(v)
        if isinstance(v, bool) or v is None or isinstance(v, str):
            return v
        if isinstance(v, (int, float)):
            f = float(v)
            if math.isnan(f):
                return {"__n": "NaN"}
            if math.isinf(f):
                return {"__n": "Infinity" if f > 0 else "-Infinity"}
            return f
        if isinstance(v, (list, tuple)):
            return [self.out(x) for x in v]
        if isinstance(v, dict):
            return {k: self.out(x) for k, x in v.items()}
        return str(v)

    def inp(self, v: object) -> object:
        if isinstance(v, dict):
            if "__h" in v:
                return self.objs[int(v["__h"])]
            if "__u" in v:
                return MISSING
            if "__n" in v:
                return {"NaN": math.nan, "Infinity": math.inf, "-Infinity": -math.inf}[
                    v["__n"]
                ]
            return {k: self.inp(x) for k, x in v.items()}
        if isinstance(v, list):
            return [self.inp(x) for x in v]
        if isinstance(v, str):
            # A lone surrogate reads as U+FFFD, as in AE's text (AE 2026).
            return v.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
        return v

    def _guard(self, fn: Callable[[], object]) -> object:
        try:
            return self.out(fn())
        except MissingMember as e:
            # `in` reads a missing member as absent, a refused one as there.
            return {"__e": str(e), "__m": 1}
        except ExprError as e:
            return {"__e": str(e)}
        except (
            KeyError,
            IndexError,
            TypeError,
            ValueError,
            AttributeError,
            NotImplementedError,
        ) as e:
            return {"__e": f"{type(e).__name__}: {e}"}

    # entry points the JS side calls
    def get(self, hid: int, name: str) -> object:
        # A HostFn has no members, its AttributeError goes back to JS.
        return self._guard(lambda: self._member(self.objs[hid], name))  # ty: ignore[invalid-argument-type]

    def text(self, hid: int) -> object:
        """The text of an object that has no value."""
        return self._guard(lambda: js_str(self.objs[hid]))

    def _member(self, obj: HostObject, name: str) -> object:
        v = obj.get(name)
        # The JS side reads a missing member of a text property off its
        # string, and `value` of any object to turn it into a primitive.
        if (
            v is MISSING
            and self.ctx.legacy
            and name != "value"
            and obj.legacy_class != "TextProperty"
        ):
            raise missing_member(name, obj.legacy_class)
        return v

    def call(self, hid: int, args: list) -> object:
        values = [self.inp(a) for a in args]
        return self._guard(lambda: self.objs[hid].call(values))

    def scope_get(self, name: str) -> object:
        return self._guard(lambda: self.ctx.lookup(name))

    def scope_has(self, name: str) -> bool:
        return self.ctx.has(name)

    def result(self, value: object) -> object:
        return self.inp(value)
