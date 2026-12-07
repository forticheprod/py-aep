"""Expression value semantics. AE's array arithmetic, the vector-maths
globals, and the coercion of an expression result into a property value
(measured on AE 2026, both engines)."""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING

from ..resolvers.transform import _vec3_cross

if TYPE_CHECKING:
    from typing import Callable, Iterable

    from typing_extensions import TypeGuard

MISSING = object()  # JS undefined


class ExprError(Exception):
    """The expression failed. AE then shows the pre-expression value."""

    # What the legacy engine writes before the message, the bridge adds it.
    legacy_prefix = ""


class MethodArgsError(ExprError):
    """Arguments a host function refuses."""

    legacy_prefix = "Bad method arguments: "


class BadArgumentError(ExprError):
    """An argument a host function cannot use."""

    legacy_prefix = "Bad argument: "


class UnsupportedError(ExprError):
    """What py_aep cannot evaluate. It fails the evaluation even when the
    expression catches it, and a nested read passes it on."""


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
    """`Array.prototype.join`, null and undefined elements empty."""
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
# Nearly every numeric argument goes through one check, on both engines
# (AE 2026).
UNDEFINED_MSG = (
    "Undefined value used in expression (could be an out of range array subscript?)"
)
NUMERIC_MSG = "couldn’t turn result into numeric value"
LEGACY_NUMERIC_MSG = "invalid numeric result (divide by zero?)"
ARRAY_PIECE_MSG = "array piece can’t expand to more than one value"


def object_msg(kind: str = "") -> str:
    return f"Object of type {kind} found where a Number, Array, or Property is needed"


def dimension_msg(dims: int, n: int) -> str:
    return f"expression result must be of dimension {dims}, not {n}"


def arg_num(v: object, legacy: bool, position: int = 1, fn: str = "") -> float:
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
        if legacy:
            return 0.0
        raise ExprError(UNDEFINED_MSG)
    if not (isinstance(v, (bool, str)) or is_num(v)):
        raise ExprError(object_msg(type(v).__name__ if not callable(v) else ""))
    x = to_num(v)
    if math.isnan(x) or math.isinf(x):
        raise ExprError(LEGACY_NUMERIC_MSG if legacy else NUMERIC_MSG)
    return x


def arg_flag(v: object, legacy: bool, position: int = 1, fn: str = "") -> bool:
    """A flag argument, the scalar check, then nonzero is true."""
    return arg_num(v, legacy, position, fn) != 0.0


def arg_vec(v: object, legacy: bool) -> list[float]:
    """A scalar-or-vector argument. A scalar is a one-element vector, each
    element goes through the scalar check (`[NaN, 1]` and `[]` are
    errors, a null element is 0 on the legacy engine only)."""
    v = _unwrap(v)
    while isinstance(v, list) and len(v) == 1 and isinstance(_unwrap(v[0]), list):
        v = _unwrap(v[0])
    if not isinstance(v, list):
        return [arg_num(v, legacy)]
    if not v:
        raise ExprError(UNDEFINED_MSG)
    return [arg_num(x, legacy) for x in v]


def arg_value(v: object, legacy: bool) -> float | list[float]:
    """A scalar-or-vector argument that keeps its shape, the checked number
    for a scalar, the checked elements for an array."""
    v = _unwrap(v)
    if isinstance(v, list):
        return arg_vec(v, legacy)
    return arg_num(v, legacy)


def _unwrap(v: object) -> object:
    getter = getattr(v, "expr_value", None)
    return getter() if callable(getter) else v


def _pair(
    a: float | list[float],
    b: float | list[float],
    fn: Callable[[float, float], float],
    name: str,
) -> object:
    """AE's array arithmetic on checked numbers and non-empty arrays. `+`
    and `-` run element-wise over the longer operand, a scalar counting as
    a 1-element array (`[1,2]+5 = [6,2]`, `5-[1,2] = [4,-2]`). `*` and `/`
    broadcast a scalar or a 1-element array, and refuse array*array and
    number/array."""
    if name in ("*", "/"):
        if isinstance(a, list) and len(a) == 1:
            a = a[0]
        if isinstance(b, list) and len(b) == 1:
            b = b[0]
        if name == "/" and isinstance(b, list):
            raise MethodArgsError("second argument to div() must be a scalar")
        if isinstance(a, list):
            if isinstance(b, list):
                raise MethodArgsError("one argument to mul() must be a scalar")
            return [fn(x, b) for x in a]
        if isinstance(b, list):
            return [fn(a, x) for x in b]
        return fn(a, b)
    if not isinstance(a, list) and not isinstance(b, list):
        return fn(a, b)
    a_list = _vec(a)
    b_list = _vec(b)
    out = []
    for i in range(max(len(a_list), len(b_list))):
        x = a_list[i] if i < len(a_list) else 0.0
        y = b_list[i] if i < len(b_list) else 0.0
        out.append(fn(x, y))
    return out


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
    if v is MISSING:
        return "undefined"
    if isinstance(v, dict):
        return "[object Object]"
    cls = getattr(v, "legacy_class", None)
    if cls is not None:
        # A host object.
        return f"[object {cls}]"
    return str(v)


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
def _vec(v: float | list[float]) -> list[float]:
    return v if isinstance(v, list) else [v]


def v_add(a: float | list[float], b: float | list[float]) -> object:
    return _pair(a, b, lambda x, y: x + y, "+")


def v_sub(a: float | list[float], b: float | list[float]) -> object:
    return _pair(a, b, lambda x, y: x - y, "-")


def v_mul(a: float | list[float], b: float | list[float]) -> object:
    return _pair(a, b, lambda x, y: x * y, "*")


def v_div(a: float | list[float], b: float | list[float]) -> object:
    if to_num(b) == 0.0:
        # Both engines word it as the legacy engine's maths (AE 2026).
        raise ExprError(LEGACY_NUMERIC_MSG)
    return _pair(a, b, _js_div, "/")


def total(values: Iterable[float]) -> float:
    """`values` added left to right, as AE adds them. Python's `sum` of
    floats compensates the rounding from Python 3.12 on."""
    result = 0.0
    for value in values:
        result += value
    return result


def v_dot(a: float | list[float], b: float | list[float]) -> float:
    x, y = _vec(a), _vec(b)
    return total(x[i] * y[i] for i in range(min(len(x), len(y))))


def is_vec23(v: object) -> TypeGuard[list[float]]:
    """An array of 2 or 3 numbers, which cross and lookAt take."""
    return isinstance(v, list) and 2 <= len(v) <= 3


def vec3(v: list[float]) -> list[float]:
    """`v` with z padded with 0."""
    return v + [0.0] * (3 - len(v))


def v_cross(a: list[float], b: list[float]) -> list[float]:
    return _vec3_cross(vec3(a), vec3(b))


def v_length(a: float | list[float], b: float | list[float] | None = None) -> float:
    x = _vec(a)
    if b is not None:
        y = _vec(b)
        n = max(len(x), len(y))
        x = [
            (x[i] if i < len(x) else 0.0) - (y[i] if i < len(y) else 0.0)
            for i in range(n)
        ]
    return math.sqrt(total(c * c for c in x))


def v_normalize(a: float | list[float]) -> object:
    """A zero vector gives NaN, a scalar a scalar (AE 2026)."""
    x = _vec(a)
    n = math.sqrt(total(c * c for c in x))
    out = [_js_div(c, n) for c in x]
    return out if isinstance(a, list) else out[0]


def clamp(
    v: float | list[float], lo: float | list[float], hi: float | list[float]
) -> object:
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
    """Only a string is read, white space trimmed, one `0x` then one `#`
    stripped. Up to six digits read as RRGGBB, more as RRGGBBAA of the low
    32 bits (AE 2026)."""
    s = _unwrap(text)
    if not isinstance(s, str):
        raise BadArgumentError("Bad argument")
    s = s.strip()
    if s[:2] in ("0x", "0X"):
        s = s[2:]
    if s[:1] == "#":
        s = s[1:]
    if not s:
        # AE returns a colour that changes from run to run, any will do.
        return [0.0, 0.0, 0.0, 1.0]
    if not _HEX_DIGITS.match(s):
        raise BadArgumentError("Bad argument")
    n = int(s, 16) & 0xFFFFFFFF
    if len(s) <= 6:
        n = (n << 8) | 255
    return [((n >> k) & 255) / 255.0 for k in (24, 16, 8, 0)]


# ------------------------------------------------- result into a property
def _result_number(x: object, legacy: bool) -> float:
    """One number of an expression result. A property stands for its value
    and a one-element array for its element (`[[0], 5]` is `[0, 5]`), `null`
    is 0 on the legacy engine only (AE 2026)."""
    v = _unwrap(x)
    if v is not x and not (isinstance(v, (bool, list)) or is_num(v)):
        # A text, path or marker property, named by its class.
        raise ExprError(object_msg(getattr(x, "legacy_class", "")))
    while isinstance(v, list) and len(v) == 1:
        v = _unwrap(v[0])
    if isinstance(v, list):
        raise ExprError(ARRAY_PIECE_MSG)
    if v is None and legacy:
        return 0.0
    if v is MISSING or v is None:
        raise ExprError(UNDEFINED_MSG)
    if not (isinstance(v, (bool, str)) or is_num(v)):
        # A plain object is an Object to the legacy engine only.
        plain_object = legacy and isinstance(v, dict)
        raise ExprError(
            object_msg("Object" if plain_object else getattr(v, "legacy_class", ""))
        )
    n = to_num(v)
    if math.isnan(n) or math.isinf(n):
        raise ExprError(LEGACY_NUMERIC_MSG if legacy else NUMERIC_MSG)
    return n


def coerce_result(value: object, dims: int, legacy: bool) -> list[float] | float:
    """What AE stores when an expression returns `value` on a property with
    `dims` live dimensions. The numbers are checked before the dimensions,
    a scalar on a vector property and a short array are errors, a long one
    is truncated (AE 2026)."""
    unwrapped = _unwrap(value)
    if isinstance(unwrapped, list):
        if not unwrapped:
            raise ExprError(UNDEFINED_MSG)
        n = len(unwrapped)
        out = [_result_number(x, legacy) for x in unwrapped][:dims]
    else:
        n = 1
        out = [_result_number(value, legacy)]
    # A three-component property takes two components too.
    short = n < dims and not (dims == 3 and n == 2)
    if short or (dims == 1 and n > 1):
        raise ExprError(dimension_msg(dims, n))
    return out[0] if dims == 1 else out
