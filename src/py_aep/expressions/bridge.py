"""JSON marshalling between the JavaScript engine and the Python host."""

from __future__ import annotations

import math
import os
from typing import TYPE_CHECKING

from .host import (
    MISSING,
    HostFn,
    HostObject,
    MissingMember,
    missing_member,
)
from .ops import ExprError, UnsupportedError

if TYPE_CHECKING:
    from typing import Callable

    from .host import EvalContext

JS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "js")
_VENDOR = os.path.join(JS_DIR, "vendor")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def js_sources() -> list[str]:
    """acorn and the prelude as one script, in a function whose names stay
    out of the realm's globals. Only `__glue` is a name of the realm, and a
    lexical one, which AE's list of globals does not show (AE 2026). acorn
    takes its CommonJS branch into a local `module`."""
    return [
        "const __glue = (function () {\n"
        "var exports = {}, module = { exports: exports };\n"
        + _read(os.path.join(_VENDOR, "acorn.js"))
        + "\nvar acorn = module.exports;\n"
        + _read(os.path.join(JS_DIR, "prelude.js"))
        + "\nreturn __glue;\n})();\n"
    ]


class Bridge:
    def __init__(self, ctx: EvalContext) -> None:
        self.ctx = ctx
        self.objs: dict[int, HostObject | HostFn] = {}
        self.ids: dict[int, int] = {}
        # The first exception a host call raised that is not an expression
        # error. The evaluation fails with it once it ends.
        self.bug: Exception | None = None
        # The first error for what py_aep cannot evaluate. The evaluation
        # fails with it.
        self.unsupported: UnsupportedError | None = None
        # Methods by the object they were read off and their name.
        self.methods: dict[tuple[int, str], HostFn] = {}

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
        if isinstance(obj, HostObject):
            out["__t"] = obj.legacy_class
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
                return {
                    "NaN": math.nan,
                    "Infinity": math.inf,
                    "-Infinity": -math.inf,
                    "-0": -0.0,
                }[v["__n"]]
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
            if isinstance(e, UnsupportedError) and self.unsupported is None:
                self.unsupported = e
            prefix = e.legacy_prefix if self.ctx.legacy else ""
            return {"__e": prefix + str(e)}
        except Exception as e:
            self._note_bug(e)
            return {"__e": "internal error"}

    def _note_bug(self, e: Exception) -> None:
        # A py_aep bug. Node lives on, and the evaluation fails with it.
        if self.bug is None:
            self.bug = e

    # entry points the JS side calls
    def get(self, hid: int, name: str) -> object:
        return self._guard(lambda: self._member(self.objs[hid], name))

    def text(self, hid: int) -> object:
        """The text of an object that has no value."""
        return self._guard(lambda: self._text(self.objs[hid]))

    def _text(self, obj: HostObject | HostFn) -> str:
        if isinstance(obj, HostFn):
            return obj.source(self.ctx.legacy)
        return obj.text()

    def _member(self, obj: HostObject | HostFn, name: str) -> object:
        if isinstance(obj, HostFn):
            v = obj.member(name, self.ctx.legacy)
        else:
            # A method read twice off one object is one function (AE 2026).
            v = self.methods.get((id(obj), name))
            if v is None:
                v = _named(obj.get(name), name)
                if isinstance(v, HostFn):
                    self.methods[(id(obj), name)] = v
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
        return self._guard(lambda: self.objs[hid].call([self.inp(a) for a in args]))

    def scope_get(self, name: str) -> object:
        return self._guard(lambda: _named(self.ctx.lookup(name), name))

    def scope_has(self, name: str) -> bool:
        # A name whose read fails is there. The read reports the failure, and
        # a variable of that name shadows it.
        try:
            return self.ctx.has(name)
        except ExprError:
            return True
        except Exception as e:
            self._note_bug(e)
            return True


def _named(value: object, name: str) -> object:
    """`value`, a host function given the name it was read as."""
    if isinstance(value, HostFn) and not value.name:
        value.name = name
    return value
