"""Expression value semantics. AE's array arithmetic, the vector-maths
globals, and the coercion of an expression result into a property value
(measured on AE 2026, both engines)."""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING

from ..resolvers.transform import _vec3_cross

if TYPE_CHECKING:
    from typing import Callable

    from typing_extensions import TypeGuard

MISSING = object()  # JS undefined


class ExprError(Exception):
    """The expression failed. AE then shows the pre-expression value."""


def is_num(v: object) -> TypeGuard[float]:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


_DECIMAL = re.compile(r"[+-]?(?:Infinity|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\Z")
_HEX = re.compile(r"0[xX][0-9a-fA-F]+\Z")


def _str_to_num(s: str) -> float:
    """JS StringToNumber, decimal, hex or `Infinity` between white space."""
    s = s.strip(" \t\n\r\v\f   ﻿")
    if not s:
        return 0.0
    if _HEX.match(s):
        return float(int(s[2:], 16))
    if not _DECIMAL.match(s):
        return math.nan
    return float(s.replace("Infinity", "inf"))


def _join(v: list) -> str:
    """`Array.prototype.join`: null and undefined elements are empty."""
    parts = []
    for x in v:
        x = _unwrap(x)
        if x is None or x is MISSING:
            parts.append("")
        elif isinstance(x, list):
            parts.append(_join(x))
        else:
            parts.append(js_str(x))
    return ",".join(parts)


def to_num(v: object) -> float:
    """JS ToNumber for the values expressions produce. A property reads as
    its value, an array as its joined string (`[5]` is 5, `[1, 2]` NaN)."""
    v = _unwrap(v)
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if is_num(v):
        return float(v)
    if isinstance(v, str):
        return _str_to_num(v)
    if v is None:
        return 0.0
    if isinstance(v, list):
        return _str_to_num(_join(v))
    return math.nan


# ------------------------------------------- arguments of globals and methods
# AE 2026, probe batches p5 and p6 (ae_truth_p5/rules_*.md): nearly every
# numeric argument goes through one check, on both engines.
UNDEFINED_MSG = (
    "Undefined value used in expression (could be an out of range array subscript?)"
)
NUMERIC_MSG = "couldn’t turn result into numeric value"


def object_msg(kind: str = "") -> str:
    return f"Object of type {kind} found where a Number, Array, or Property is needed"


def arg_num(v: object, engine: str, position: int = 1, fn: str = "") -> float:
    """One scalar argument. A property reads as its value and one-element
    arrays stand for their element, then ToNumber. An explicit undefined
    and `[]` are errors, longer arrays too, `null` is 0 on the legacy
    engine only, objects are errors, and so is NaN or +-Infinity."""
    v = _unwrap(v)
    while isinstance(v, list) and len(v) == 1:
        v = _unwrap(v[0])
    if v is MISSING or (isinstance(v, list) and not v):
        raise ExprError(UNDEFINED_MSG)
    if isinstance(v, list):
        raise ExprError(f"argument {position} to {fn}() must be scalar")
    if v is None:
        if engine == "extendscript":
            return 0.0
        raise ExprError(UNDEFINED_MSG)
    if not (isinstance(v, (bool, str)) or is_num(v)):
        raise ExprError(object_msg(type(v).__name__ if not callable(v) else ""))
    x = to_num(v)
    if math.isnan(x) or math.isinf(x):
        raise ExprError(NUMERIC_MSG)
    return x


def arg_flag(v: object, engine: str, position: int = 1, fn: str = "") -> bool:
    """A flag argument, the scalar check, then nonzero is true."""
    return arg_num(v, engine, position, fn) != 0.0


def arg_vec(v: object, engine: str) -> list[float]:
    """A scalar-or-vector argument. A scalar is a one-element vector, each
    element goes through the scalar check (`[NaN, 1]` and `[]` are
    errors, a null element is 0 on the legacy engine only)."""
    v = _unwrap(v)
    while isinstance(v, list) and len(v) == 1 and isinstance(_unwrap(v[0]), list):
        v = _unwrap(v[0])
    if not isinstance(v, list):
        return [arg_num(v, engine)]
    if not v:
        raise ExprError(UNDEFINED_MSG)
    return [arg_num(x, engine) for x in v]


def arg_value(v: object, engine: str) -> float | list[float]:
    """A scalar-or-vector argument that keeps its shape, the checked number
    for a scalar, the checked elements for an array."""
    v = _unwrap(v)
    if isinstance(v, list):
        return arg_vec(v, engine)
    return arg_num(v, engine)


def _unwrap(v: object) -> object:
    getter = getattr(v, "expr_value", None)
    return getter() if callable(getter) else v


def _pair(
    a: object, b: object, fn: Callable[[float, float], float], name: str
) -> object:
    """AE's array arithmetic. `+` and `-` run element-wise over the longer
    operand, a scalar counting as a 1-element array (`[1,2]+5 = [6,2]`,
    `5-[1,2] = [4,-2]`). `*` and `/` broadcast a scalar (or a 1-element
    array) but refuse array*array and number/array. Empty arrays and
    strings are errors."""
    a = _unwrap(a)
    b = _unwrap(b)
    a_arr = isinstance(a, list)
    b_arr = isinstance(b, list)
    if not a_arr and not b_arr:
        return fn(to_num(a), to_num(b))
    if (a_arr and not a) or (b_arr and not b):
        raise ExprError("empty array in arithmetic")
    if name in ("*", "/"):
        if a_arr and len(a) == 1:
            a, a_arr = to_num(a[0]), False
        if b_arr and len(b) == 1:
            b, b_arr = to_num(b[0]), False
        if a_arr and b_arr:
            raise ExprError(f"array {name} array")
        if not a_arr and b_arr and name == "/":
            raise ExprError("number / array")
        if isinstance(a, list):
            k = to_num(b)
            return [fn(to_num(x), k) for x in a]
        if isinstance(b, list):
            k = to_num(a)
            return [fn(k, to_num(x)) for x in b]
        return fn(to_num(a), to_num(b))
    if isinstance(a, str) or isinstance(b, str):
        raise ExprError(f"array {name} string")
    n = max(len(a) if isinstance(a, list) else 1, len(b) if isinstance(b, list) else 1)
    out = []
    for i in range(n):
        if isinstance(a, list):
            x = to_num(a[i]) if i < len(a) else 0.0
        else:
            x = to_num(a) if i == 0 else 0.0
        if isinstance(b, list):
            y = to_num(b[i]) if i < len(b) else 0.0
        else:
            y = to_num(b) if i == 0 else 0.0
        out.append(fn(x, y))
    return out


def mul(a: object, b: object) -> object:
    return _pair(a, b, lambda x, y: x * y, "*")


def div(a: object, b: object) -> object:
    return _pair(a, b, _js_div, "/")


def _js_div(x: float, y: float) -> float:
    if y == 0.0:
        if x == 0.0 or math.isnan(x):
            return math.nan
        return math.copysign(math.inf, x) * (1.0 if math.copysign(1.0, y) > 0 else -1.0)
    return x / y


def js_str(v: object) -> str:
    v = _unwrap(v)
    if isinstance(v, bool):
        return "true" if v else "false"
    if is_num(v):
        return num_to_str(float(v))
    if v is None:
        return "null"
    if isinstance(v, list):
        return _join(v)
    return str(v)


def legacy_str(v: object) -> str:
    """`js_str` as the legacy engine prints, numbers to 15 digits."""
    v = _unwrap(v)
    if is_num(v) and not isinstance(v, bool):
        return legacy_num_str(float(v))
    if isinstance(v, list):
        return ",".join("" if x is None else legacy_str(x) for x in v)
    return js_str(v)


def legacy_num_str(x: float) -> str:
    """A number as the legacy engine prints it, 14 decimals below 1 and 15
    significant digits otherwise, trailing zeros dropped (AE 2026)."""
    if math.isnan(x) or math.isinf(x) or x == 0:
        return num_to_str(x)
    if 1e-6 <= abs(x) < 1:
        return f"{x:.14f}".rstrip("0").rstrip(".")
    mantissa, _, exponent = f"{x:.15g}".partition("e")
    if not exponent:
        return mantissa
    sign = "+" if int(exponent) >= 0 else "-"
    return f"{mantissa}e{sign}{abs(int(exponent))}"


def num_to_str(x: float) -> str:
    if math.isnan(x):
        return "NaN"
    if math.isinf(x):
        return "Infinity" if x > 0 else "-Infinity"
    if x == int(x) and abs(x) < 9007199254740992.0:
        return str(int(x))
    # ECMAScript Number::toString over Python's shortest round-trip digits.
    sign = "-" if x < 0 else ""
    mantissa, _, exponent = repr(abs(x)).partition("e")
    whole, _, frac = mantissa.partition(".")
    raw = whole + frac
    digits = raw.lstrip("0")
    n = len(whole) + (int(exponent) if exponent else 0) - (len(raw) - len(digits))
    digits = digits.rstrip("0")
    k = len(digits)
    if k <= n <= 21:
        return sign + digits + "0" * (n - k)
    if 0 < n <= 21:
        return sign + digits[:n] + "." + digits[n:]
    if -6 < n <= 0:
        return sign + "0." + "0" * (-n) + digits
    e = n - 1
    tail = ("e+" if e >= 0 else "e-") + str(abs(e))
    if k == 1:
        return sign + digits + tail
    return sign + digits[0] + "." + digits[1:] + tail


# --------------------------------------------------------- vector globals
def _vec(v: object) -> list[float]:
    v = _unwrap(v)
    if isinstance(v, list):
        return [to_num(x) for x in v]
    return [to_num(v)]


def v_add(a: object, b: object) -> object:
    return _pair(a, b, lambda x, y: x + y, "+")


def v_sub(a: object, b: object) -> object:
    return _pair(a, b, lambda x, y: x - y, "-")


def v_mul(a: object, b: object) -> object:
    return mul(a, b)


def v_div(a: object, b: object) -> object:
    if to_num(b) == 0.0:
        raise ExprError("div() by zero")
    return div(a, b)


def v_dot(a: object, b: object) -> float:
    x, y = _vec(a), _vec(b)
    return sum(x[i] * y[i] for i in range(min(len(x), len(y))))


def vec3(v: object, fn: str) -> list[float]:
    """An array of 2 or 3 numbers, z padded with 0. Scalars and other
    lengths are errors (AE 2026, cross and lookAt)."""
    if not isinstance(v, list) or not 2 <= len(v) <= 3:
        raise ExprError(f"{fn}() needs arrays of 2 or 3 numbers")
    return v + [0.0] * (3 - len(v))


def v_cross(a: object, b: object) -> list[float]:
    return _vec3_cross(vec3(a, "cross"), vec3(b, "cross"))


def v_length(a: object, b: object = None) -> float:
    x = _vec(a)
    if b is not None:
        y = _vec(b)
        n = max(len(x), len(y))
        x = [
            (x[i] if i < len(x) else 0.0) - (y[i] if i < len(y) else 0.0)
            for i in range(n)
        ]
    return math.sqrt(sum(c * c for c in x))


def v_normalize(a: object) -> object:
    """A zero vector gives NaN, a scalar a scalar (AE 2026)."""
    x = _vec(a)
    n = math.sqrt(sum(c * c for c in x))
    out = [_js_div(c, n) for c in x]
    return out if isinstance(a, list) else out[0]


def clamp(v: object, lo: object, hi: object) -> object:
    """Element-wise over the longest operand, scalars as 1-element arrays
    and every operand padded with 0. The two limits of an element are
    sorted (measured on AE 2026)."""
    x, a, b = _vec(v), _vec(lo), _vec(hi)
    n = max(len(x), len(a), len(b))
    out = []
    for i in range(n):
        xi = x[i] if i < len(x) else 0.0
        ai = a[i] if i < len(a) else 0.0
        bi = b[i] if i < len(b) else 0.0
        out.append(min(max(xi, min(ai, bi)), max(ai, bi)))
    if isinstance(v, list) or isinstance(lo, list) or isinstance(hi, list):
        return out
    return out[0]


_HEX_DIGITS = re.compile(r"[0-9a-fA-F]+\Z")


def hex_to_rgb(text: object) -> list[float]:
    """White space trimmed, one `0x` then one `#` stripped. Up to six
    digits read as RRGGBB, more as RRGGBBAA of the low 32 bits (AE 2026)."""
    s = str(_unwrap(text)).strip()
    if s[:2] in ("0x", "0X"):
        s = s[2:]
    if s[:1] == "#":
        s = s[1:]
    if not s:
        # AE reads unspecified memory here, any colour will do.
        return [0.0, 0.0, 0.0, 1.0]
    if not _HEX_DIGITS.match(s):
        raise ExprError("hexToRgb() needs hex digits")
    n = int(s, 16) & 0xFFFFFFFF
    if len(s) <= 6:
        n = (n << 8) | 255
    return [((n >> k) & 255) / 255.0 for k in (24, 16, 8, 0)]


# ------------------------------------------------- result into a property
def _result_element(x: object, engine: str) -> float:
    """One number of an expression result. A one-element array stands for
    its element (`[[0], 5]` is `[0, 5]`), a longer or empty one is an
    error, `null` is 0 on the legacy engine only (AE 2026)."""
    x = _unwrap(x)
    while isinstance(x, list) and len(x) == 1:
        x = _unwrap(x[0])
    if isinstance(x, list):
        raise ExprError("array result element is an array")
    if x is None:
        if engine == "extendscript":
            return 0.0
        raise ExprError("array result element is null")
    return to_num(x)


def coerce_result(value: object, dims: int, engine: str) -> list[float] | float:
    """What AE stores when an expression returns `value` on a property with
    `dims` live dimensions (AE 2026: a scalar on a vector property is an
    error, a short array too, a long one is truncated, `null` is 0 only on
    the legacy engine)."""
    value = _unwrap(value)
    if value is None:
        if engine == "extendscript" and dims == 1:
            return 0.0
        raise ExprError("expression result is null or undefined")
    if isinstance(value, list) and dims == 1:
        if len(value) != 1:
            raise ExprError("expression result must be of dimension 1")
        value = _result_element(value, engine)
    if isinstance(value, list):
        # Two components on a three-component property keep its third.
        if len(value) < dims and not (dims == 3 and len(value) == 2):
            raise ExprError("array result shorter than the property")
        out = [_result_element(x, engine) for x in value[:dims]]
        if any(math.isnan(x) or math.isinf(x) for x in out):
            raise ExprError("array result is not finite")
        return out
    if dims != 1:
        raise ExprError("scalar result on a vector property")
    x = to_num(value)
    if math.isnan(x) or math.isinf(x):
        raise ExprError("result is not a finite number")
    return x
