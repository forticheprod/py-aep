"""The expression host, AE's object model (comp, layer, property) over
py_aep models, plus the evaluation context (time, random state, scope).

The engine maps JavaScript member access and calls onto
`HostObject.get(name)`, `HostObject.call(args)` and `HostFn.call(args)`.
Values crossing the boundary are plain Python (float, str, bool, None for
null, list for an array, MISSING for undefined) or host objects.
"""

from __future__ import annotations

import contextlib
import functools
import math
import re
import weakref
from fractions import Fraction
from typing import TYPE_CHECKING, cast

from ..binary.misc_chunks import (
    BooleanPardChunk,
    EnumPardChunk,
    IntegerPardChunk,
    ScalarPardChunk,
)
from ..enums import (
    AutoKernType,
    BaselineDirection,
    DigitSet,
    FontBaselineOption,
    FontCapsOption,
    LayerType,
    LeadingType,
    LineJoinType,
    LineOrientation,
    ParagraphDirection,
    ParagraphJustification,
)
from ..enums.property import KeyframeInterpolationType as KIT
from ..enums.property import PropertyValueType as PVT
from ..models.layers.layer import Layer
from ..models.properties.property import _PERCENT_MATCH_NAMES, Property
from ..models.properties.property_group import PropertyGroup
from ..models.properties.shape import _fixed_point
from ..models.text.ranges import _parse_color
from ..resolvers.interpolation import (
    _DEFAULT_INFLUENCE,
    _progress_easing,
    color_distance,
)
from ..resolvers.roto_bezier import _f4, to_absolute
from ..resolvers.transform import (
    _RIG_TYPES,
    Mat4,
    _euler_xyz,
    _look_at_rotation,
    build_world_matrix,
    default_camera_zoom,
)
from . import color as ae_color
from . import core, ops
from . import keys as ae_keys
from . import time_format as ae_time
from .ops import ExprError

if TYPE_CHECKING:
    from typing import Any, Callable, Generator

    from ..binary.chunk import Chunk, ListChunk
    from ..binary.property_chunks import TdmnChunk
    from ..models.items.composition import CompItem
    from ..models.items.footage import FootageItem
    from ..models.project import Project
    from ..models.properties.marker import MarkerValue
    from ..models.properties.property_base import PropertyBase
    from ..models.properties.shape import Shape
    from ..models.text.text_document import TextDocument
    from .engine import NodeEngine

MISSING = ops.MISSING
ABSENT = object()  # an argument the call left out, unlike an explicit undefined


class HostFn:
    def __init__(self, fn: Callable[..., object]) -> None:
        self.fn = fn

    def call(self, args: list) -> object:
        return self.fn(*args)

    def text(self) -> str:
        raise ExprError("result is not a string")


class HostObject:
    # The class the legacy engine names for a member the object does not
    # have (AE 2026).
    legacy_class = "Object"

    def get(self, name: str) -> object:
        return MISSING

    def call(self, args: list) -> object:
        raise ExprError("object is not callable")

    def text(self) -> str:
        """What the JavaScript engine prints for the object when it has no
        value."""
        raise ExprError("result is not a string")


# --------------------------------------------------------------- helpers
def snap_round(t: float, tb: int) -> float:
    """A script time becomes a comp tick, half a tick rounding up (AE 2026
    reports valueAtTime(0.1234) at 3033/24576 in a 24 fps comp)."""
    return ae_time.snap_tick(t, tb) / tb


def _frame_duration(comp: CompItem) -> float:
    """One frame of the comp's ticks, exact where the 16.16 rate is not."""
    cdta = comp._cdta
    units = cdta.time_scale_integer * 256 + cdta.time_scale_fractional
    return units / cdta.internal_timebase


@contextlib.contextmanager
def _at_layer_tick(prop: Property, tu: int, ts: float) -> Generator[None, None, None]:
    """`prop` reads layer tick `tu` whatever the time it is asked for. Going
    through a comp time would snap twice and can land a tick away on a
    stretched layer."""
    prop.__dict__["_evaluated_layer_time"] = lambda _time: tu / ts
    try:
        yield
    finally:
        del prop.__dict__["_evaluated_layer_time"]


def _held_time(t: float) -> float:
    """A time AE reads a stream or a noise at, held to [-10800, 10800] s, NaN
    reading as the end (AE 2026)."""
    if not t <= 10800.0:
        return 10800.0
    return max(t, -10800.0)


_SEPARATED_DIMENSIONS = ("ADBE Position_0", "ADBE Position_1", "ADBE Position_2")


def stream_components(prop: Property) -> list:
    """The stream path AE hashes for a property. Match names, with masks
    and effects as 0-based indices and effect parameters 1-based."""
    chain = []
    p = prop
    while p is not None and not isinstance(p, Layer):
        chain.append(p)
        p = p.parent_property
    chain.reverse()
    comps: list = []
    for i, node in enumerate(chain):
        parent = chain[i - 1] if i else None
        if node.is_effect or node.is_mask:
            comps.append(node.property_index)
        elif parent is not None and parent.is_effect:
            comps.append(cast("int", node.property_index) + 1)
        else:
            comps.append(node.match_name)
    return comps


def plain(value: object) -> object:
    if isinstance(value, list):
        return [float(v) if isinstance(v, (int, float)) else v for v in value]
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return float(value)
    return value


def live_dims(prop: Property, value: object) -> int:
    """Dimensions an expression result must supply. A 2-D layer's
    position, anchor and scale take 2 of their 3 stored components."""
    if not isinstance(value, list):
        return 1
    n = len(value)
    if n == 3 and prop.match_name in (
        "ADBE Position",
        "ADBE Anchor Point",
        "ADBE Scale",
    ):
        if not prop._containing_layer.is_3d:
            return 2
    return n


def finish_result(
    prop: Property, pre_value: object, result: object, legacy: bool
) -> object:
    """Turn an expression result into what AE reports for the property:
    coerce, clamp to the property range, round-trip through AE's stored
    representation (percent properties are stored as fractions)."""
    if hasattr(pre_value, "vertices"):
        result = ops._unwrap(result)
        if not isinstance(result, HShape):
            raise ExprError("result is not a path")
        return result.recentred(mask_size(prop)).as_dict()
    pre = plain(pre_value)
    dims = live_dims(prop, pre)
    # A point takes two or three values, a colour exactly four (AE 2026).
    if (
        isinstance(result, list)
        and isinstance(pre, list)
        and len(result) > max(len(pre), 3)
    ):
        raise ExprError("array result longer than the property")
    coerced = nice_reverse(prop, ops.coerce_result(result, dims, legacy))
    if isinstance(pre, list):
        out = list(pre)
        vals = coerced if isinstance(coerced, list) else [coerced]
        for i in range(min(dims, len(vals))):
            out[i] = vals[i]
        clamped = prop._clamp_to_range(out)
        if prop._color and len(clamped) == 4:
            # A colour's alpha stays within [0, 1] (AE 2026).
            clamped[3] = min(1.0, max(0.0, clamped[3]))
    else:
        clamped = prop._clamp_to_range(coerced)
    return report_round_trip(prop, clamped)


def mask_size(prop: Property) -> tuple[float, float] | None:
    """The mask space size of a mask path's layer, 0 x 0 for a shape path
    (AE 2026 recentres a path assigned between the two), else `None`."""
    if prop.match_name == "ADBE Vector Shape":
        return 0.0, 0.0
    if prop.match_name != "ADBE Mask Shape":
        return None
    return prop._containing_layer._mask_scale


def report_round_trip(prop: Property, value: list[float] | float) -> object:
    if prop.match_name in _PERCENT_MATCH_NAMES:
        if isinstance(value, list):
            out = [v * 0.01 * 100.0 for v in value]
            if prop._scale_z_override is not None and len(out) >= 3:
                out[2] = float(prop._scale_z_override)
            return out
        return value * 0.01 * 100.0
    if prop.match_name == "ADBE Orientation" and isinstance(value, list):
        # Orientation keeps its angles in [0, 360), lookAt's are not wrapped
        return [v % 360.0 for v in value]
    return value


# ------------------------------------------------ effect parameter units
# An effect parameter's stream value is converted for the expression (and
# the result converted back) by its parameter definition. A fixed-point
# slider displayed as a percentage maps its valid range onto 0-100 (Drop
# Shadow's Opacity is 0-255 to ExtendScript and 0-100 to expressions), and
# a result is clamped to the valid range on the way back (AE 2026).
_PARAM_DEFS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def param_def(prop: Property) -> Chunk | None:
    """The `pard` of an effect parameter, else `None`."""
    if prop in _PARAM_DEFS:
        return _PARAM_DEFS[prop]
    pard = None
    effect = prop.parent_property
    parade = effect.parent_property if effect is not None else None
    if (
        parade is not None
        and cast("PropertyGroup", effect).is_effect
        and parade._tdgp is not None
    ):
        sspc = cast("PropertyGroup", effect)._backing_list_chunk(parade._tdgp)
        if sspc.list_type == "sspc":
            pard = _pard_in(sspc, prop.match_name)
        if pard is None:
            # A layer may keep no definitions for an effect the project
            # defines (a third-party effect in e209): the project's EfdG.
            project = prop._containing_layer.containing_comp._project
            for match, _name, entry in project._effect_definitions():
                if match == cast("PropertyGroup", effect).match_name:
                    pard = _pard_in(entry, prop.match_name)
                    break
    _PARAM_DEFS[prop] = pard
    return pard


def _pard_in(list_chunk: ListChunk, match_name: str) -> Chunk | None:
    """The `pard` after `tdmn` `match_name` in a `parT` under `list_chunk`."""
    stack = [list_chunk]
    while stack:
        node = stack.pop()
        if getattr(node, "list_type", None) == "parT":
            current = None
            for chunk in node.chunks:
                if chunk.chunk_type == "tdmn":
                    current = cast("TdmnChunk", chunk).value
                elif chunk.chunk_type == "pard" and current == match_name:
                    return chunk
            continue
        stack.extend(c for c in getattr(node, "chunks", ()) if hasattr(c, "chunks"))
    return None


def _fixed_range(pard: Chunk | None) -> tuple[float, float, float | None] | None:
    """`(min, max, percent scale)` of a fixed slider, the scale `None`
    unless the slider displays a percentage."""
    if not isinstance(pard, ScalarPardChunk):
        return None
    vmin = pard.valid_min_raw / 65536.0
    vmax = pard.valid_max_raw / 65536.0
    tail = pard._trailing
    percent = len(tail) >= 4 and bool(int.from_bytes(tail[2:4], "big") & 1)
    return vmin, vmax, (100.0 / (vmax - vmin)) if percent else None


def nice_forward(prop: Property, value: object) -> object:
    """A stream value as the expression sees it."""
    if (
        prop.match_name == "ADBE Audio Levels"
        and isinstance(value, list)
        and len(value) >= 2
    ):
        value = [value[1], value[0]] + value[2:]
    rng = _fixed_range(param_def(prop))
    if rng is not None and rng[2] is not None and isinstance(value, (int, float)):
        return (value - rng[0]) * rng[2]
    return value


def nice_reverse(prop: Property, value: object) -> object:
    """An expression result as the stream stores it. A checkbox, popup or
    integer slider rounds half up into its range (AE 2026, both engines)."""
    pard = param_def(prop)
    if isinstance(value, (int, float)):
        if isinstance(pard, BooleanPardChunk):
            return float(min(1, max(0, math.floor(value + 0.5))))
        if isinstance(pard, EnumPardChunk):
            return float(min(pard.nb_options, max(1, math.floor(value + 0.5))))
        if isinstance(pard, IntegerPardChunk):
            rounded = math.floor(value + 0.5)
            return float(min(pard.valid_max, max(pard.valid_min, rounded)))
    rng = _fixed_range(pard)
    if rng is None or not isinstance(value, (int, float)):
        return value
    vmin, vmax, scale = rng
    if scale is not None:
        value = value / scale + vmin
    return min(vmax, value) if vmin < value else vmin


def evaluate_property(
    engine: NodeEngine,
    prop: Property,
    time: float,
    ae_engine: str,
    expr: str | None = None,
    profile: str = "js25",
) -> object:
    """Evaluate `prop`'s expression (or `expr`) at comp `time` with
    `engine` and return what AE reports for the property. `ae_engine` is the
    project's expression engine, "extendscript" or "javascript-1.0", and
    `profile` the AE versions to evaluate as, a name in `js/profiles.json`."""
    run = Run(engine, ae_engine == "extendscript", profile)
    return _evaluate(run, prop, time, expr, ())


def _evaluate(
    run: Run, prop: Property, time: float, expr: str | None, active: tuple
) -> object:
    """`evaluate_property` inside the evaluations of `active`, the
    properties whose expressions are already running."""
    legacy = run.legacy
    text = prop.expression if expr is None else expr
    ctx = EvalContext(prop, time, run, active + (prop,))
    if not text.strip():
        return ctx.pre_value(prop, ctx.time)
    raw = run.engine.evaluate(text, ctx)
    if prop.property_value_type == PVT.TEXT_DOCUMENT:
        if isinstance(raw, HStyle):
            return raw.text_of(cast("str", ctx.pre_value(prop, ctx.time)))
        return text_result(raw, legacy)
    return finish_result(prop, prop.value_at_time(ctx.time), raw, legacy)


def text_result(raw: object, legacy: bool) -> str:
    """What a Source Text expression's result becomes, its string form
    with each newline a return. The runtime has already turned a legacy
    number, array or plain-valued property into its text. Otherwise the
    legacy engine names an object by its class, and the JavaScript engine
    prints its value or its text (AE 2026)."""
    if isinstance(raw, HostObject):
        if legacy:
            return f"[object {raw.legacy_class}]"
        value = raw.get("value")
        if value is MISSING:
            return raw.text()
        return text_result(value, legacy)
    if raw is None:
        return "null" if legacy else ""
    if raw is MISSING:
        return "undefined" if legacy else ""
    if isinstance(raw, HostFn):
        raise ExprError("result is not a string")
    return ops.js_str(raw).replace("\n", "\r")


# ------------------------------------------------------------- context
class Run:
    """What the evaluations inside one top-level evaluation share."""

    def __init__(self, engine: NodeEngine, legacy: bool, profile: str) -> None:
        self.engine = engine
        self.legacy = legacy
        self.profile = profile
        # Property values by property id, time and, for an evaluated value,
        # the expressions running around it.
        self.memo: dict = {}


class EvalContext:
    """One evaluation of one property at one time."""

    def __init__(
        self,
        prop: Property,
        time: float,
        run: Run,
        active: tuple,
    ) -> None:
        self.prop = prop
        self.layer = prop._containing_layer
        self.comp = self.layer.containing_comp
        self.tb = int(self.comp._cdta.internal_timebase)
        self.run = run
        # The JavaScript engine, which a property read evaluates again with.
        self.engine = run.engine
        self.legacy = run.legacy
        self.profile = run.profile
        # The properties whose expressions are running, this one last.
        self.active = active
        # The evaluation time is the layer time AE lands on, seen from the
        # comp, snapped at the layer's own timebase, twice (AE 2026, a
        # 200 % and a -100 % layer).
        if prop._time_stretch == 1.0 and prop._start_time_offset == 0.0:
            self.time = snap_round(time, self.tb)
        else:
            # Exact arithmetic, as the layer time often lands on a half tick,
            # where a float decides the rounding by its noise.
            base = int(prop._layer_timebase)
            stretch = Fraction(prop._time_stretch)
            offset = Fraction(prop._start_time_offset).limit_denominator(1000000)
            snapped = Fraction(ae_time.snap_tick(time, base), base)
            layer_ticks = math.floor(
                (snapped - offset) / stretch * base + Fraction(1, 2)
            )
            self.time = float(Fraction(layer_ticks, base) * stretch + offset)
        self._key_cache: dict = {}
        self.random_seed: float | None = None
        self.layer_id = int(self.layer._ldta.layer_id)
        self.stream = stream_components(prop)
        self.sid = core.stream_id(self.stream)
        self._rng: core.ExprRandom | None = None
        self.this_comp = HComp(self, self.comp)
        self.this_layer = HLayer(self, self.layer)
        self.this_prop = HProp(self, prop)
        self._globals = self._build_globals()

    @property
    def rng(self) -> core.ExprRandom:
        if self._rng is None:
            self._rng = core.ExprRandom.seeded(self.layer_id, self.sid, self.time, 0.0)
        return self._rng

    @rng.setter
    def rng(self, value: core.ExprRandom) -> None:
        self._rng = value

    def scope_names(self) -> list[str]:
        """The names the scope holds in every evaluation."""
        return ["time", "value", *self._globals]

    # -- property values -------------------------------------------------
    def prop_value_at(
        self, prop: Property, t: float, allow_expression: bool = True
    ) -> object:
        # A property whose expression is already running reads as its
        # value before the expression (AE 2026, two expressions reading
        # each other).
        running = any(prop is p for p in self.active)
        evaluated = allow_expression and prop.expression_enabled and not running
        key = (id(prop), t, tuple(id(p) for p in self.active) if evaluated else None)
        memo = self.run.memo
        if key in memo:
            return memo[key][1]
        if evaluated:
            if len(self.active) > 9:
                raise ExprError("expression reference cycle")
            value = _evaluate(self.run, prop, t, None, self.active)
            if isinstance(value, dict) and value.get("shape"):
                # A path expression's result, back to a path value.
                return HShape(
                    value["vertices"],
                    value["inTangents"],
                    value["outTangents"],
                    value["closed"],
                    mask_size(prop),
                )
        else:
            value = self.pre_value(prop, t)
        # A host object keeps its identity per read. The entry holds the
        # property, so no other object takes its id during the run.
        if not isinstance(value, HostObject):
            memo[key] = (prop, value)
        return value

    def pre_value_at_tick(self, prop: Property, tu: int, ts: float) -> object:
        """`pre_value` at layer tick `tu`."""
        with _at_layer_tick(prop, tu, ts):
            return self.pre_value(prop, prop.keyframes[0].time)

    def _keys(self, prop: Property) -> ae_keys.KeyList:
        keys = self._key_cache.get(id(prop))
        if keys is None:
            keys = self._key_cache[id(prop)] = ae_keys.KeyList(prop.keyframes)
        return keys

    def raw_value_at_tick(self, prop: Property, tu: int, ts: float) -> list:
        """The stream's stored value at layer tick `tu`, as a list."""
        if ae_keys.supported(prop):
            return ae_keys.value_at_tick(self._keys(prop), ts, tu)
        with _at_layer_tick(prop, tu, ts):
            v = prop.value_at_time(prop.keyframes[0].time)
        return list(v) if isinstance(v, list) else [v]

    def pre_value(self, prop: Property, t: float) -> object:
        """The stream's own (pre-expression) value, in expression units."""
        if ae_keys.supported(prop):
            tu, ts = ae_keys.tick(prop, t)
            raw = ae_keys.value_at_tick(self._keys(prop), ts, tu)
            scalar = not isinstance(prop.keyframes[0]._extract_raw_value(), list)
            value = prop._resolve_value(raw[0] if scalar else raw)
            value = prop._mask_inert_z(prop._clamp_to_range(value))
        else:
            value = prop.value_at_time(t)
            if prop.property_value_type == PVT.TEXT_DOCUMENT:
                return cast("TextDocument", value).text
            if hasattr(value, "vertices"):
                return HShape.from_shape(cast("Shape", value), mask_size(prop))
        value = plain(value)
        if prop.match_name == "ADBE Camera Zoom" and isinstance(value, float):
            value = ae_zoom(value, prop._containing_layer.containing_comp)
        # A 2-D layer's Position, Anchor Point and Scale have two components.
        if isinstance(value, list):
            value = value[: live_dims(prop, value)]
        return nice_forward(prop, value)

    def velocity(self, prop: Property, t: float) -> tuple[list, float | None]:
        """AE's `(velocity, speed)` of `prop` at comp time `t`, in expression
        units, the speed only for a motion path differentiated analytically.

        The stream being evaluated differentiates its own (pre-expression)
        values across one tick, another expression-driven stream its
        evaluated values, and a plain stream is differentiated analytically."""
        if not prop.keyframes and not prop.expression_enabled:
            v = prop._own_value()
            return [0.0] * live_dims(prop, plain(v)), None
        speed = None
        if prop is self.prop:
            tu, ts = ae_keys.tick(prop, t)
            return self.velocity_at_tick(prop, tu, ts), None
        if prop.expression_enabled:
            ts = float(self.tb)
            tu = ae_time.snap_tick(t, ts)

            def evaluated(k: int) -> list:
                v = self.prop_value_at(prop, k / ts)
                return list(v) if isinstance(v, list) else [v]

            vel = ae_keys.forward_difference(evaluated, tu, ts)
        elif prop._has_motion_path:
            vel, speed = ae_keys.spatial_velocity(prop, t)
        elif ae_keys.supported(prop):
            tu, ts = ae_keys.tick(prop, t)
            raw = ae_keys.velocity_at_tick(self._keys(prop), ts, tu)
            vel = [x * prop._speed_factor for x in raw]
        else:
            v = prop._own_value()
            return [0.0] * (len(v) if isinstance(v, list) else 1), None
        # Two components on a 2-D layer, like the value.
        vel = vel[: live_dims(prop, vel)]
        return [nice_forward(prop, x) for x in vel], speed

    def velocity_at_tick(self, prop: Property, tu: int, ts: float) -> list:
        """The one-tick forward difference of `prop`'s own values at layer
        tick `tu`, in expression units: the velocity of the stream being
        evaluated."""
        raw = ae_keys.forward_difference(
            lambda k: self.raw_value_at_tick(prop, k, ts), tu, ts
        )
        # Stored units for a stream ae_keys reads, display units otherwise.
        factor = prop._speed_factor if ae_keys.supported(prop) else 1.0
        vel = [x * factor for x in raw]
        vel = vel[: live_dims(prop, vel)]
        return [nice_forward(prop, x) for x in vel]

    def wiggle_seed(self) -> float:
        if self.random_seed is not None:
            return self.random_seed
        return float(self.layer.index)

    # -- scope ------------------------------------------------------------
    def lookup(self, name: str) -> object:
        if name == "time":
            return self.time
        if name == "value":
            return self.prop_value_at(self.prop, self.time, allow_expression=False)
        v = self._globals.get(name, MISSING)
        if v is not MISSING:
            return v
        # The layer's own members come before the property's, its children
        # by name after them (AE 2026).
        v = self.this_layer.get(name, children=False)
        if v is not MISSING:
            return v
        v = self.this_prop.get(name)
        if v is not MISSING:
            return v
        return self.this_layer.get(name)

    def has(self, name: str) -> bool:
        return self.lookup(name) is not MISSING

    # -- globals ----------------------------------------------------------
    def _build_globals(self) -> dict:
        fn = HostFn
        return {
            "thisComp": self.this_comp,
            "thisLayer": self.this_layer,
            "thisProperty": self.this_prop,
            "comp": fn(self._comp_by_name),
            "add": fn(lambda a, b: ops.v_add(self._val(a), self._val(b))),
            "sub": fn(lambda a, b: ops.v_sub(self._val(a), self._val(b))),
            "mul": fn(lambda a, b: ops.v_mul(self._val(a), self._val(b))),
            "div": fn(lambda a, b: ops.v_div(self._val(a), self._val(b))),
            "dot": fn(lambda a, b: ops.v_dot(self._val(a), self._val(b))),
            "cross": fn(lambda a, b: ops.v_cross(self._val(a), self._val(b))),
            "length": fn(self._length),
            "normalize": fn(self._normalize),
            "clamp": fn(
                lambda v, lo, hi: ops.clamp(self._val(v), self._val(lo), self._val(hi))
            ),
            "linear": fn(lambda *a: self._interp("linear", None, *a)),
            "ease": fn(lambda *a: self._interp("ease", core.ease_curve, *a)),
            "easeIn": fn(lambda *a: self._interp("easeIn", core.ease_in_curve, *a)),
            "easeOut": fn(lambda *a: self._interp("easeOut", core.ease_out_curve, *a)),
            "degreesToRadians": fn(
                lambda d: (
                    ops.arg_num(d, self.legacy, 1, "degreesToRadians")
                    * (math.pi / 180.0)
                )
            ),
            "radiansToDegrees": fn(
                lambda r: (
                    ops.arg_num(r, self.legacy, 1, "radiansToDegrees")
                    * (180.0 / math.pi)
                )
            ),
            "timeToFrames": fn(self._time_to_frames),
            "timeToTimecode": fn(self._time_to_timecode),
            "timeToNTSCTimecode": fn(self._time_to_ntsc),
            "timeToFeetAndFrames": fn(self._time_to_feet),
            "timeToCurrentFormat": fn(self._time_to_current),
            "lookAt": fn(self._look_at),
            "framesToTime": fn(self._frames_to_time),
            "seedRandom": fn(self._seed_random),
            "random": fn(self._random),
            "gaussRandom": fn(self._gauss_random),
            "noise": fn(self._noise),
            "posterizeTime": fn(self._posterize_time),
            "hexToRgb": fn(ops.hex_to_rgb),
            "rgbToHsl": fn(_rgb_to_hsl),
            "hslToRgb": fn(_hsl_to_rgb),
            "footage": fn(self._footage),
            "thisProject": HProject(self.comp._project),
            "colorDepth": float(int(self.comp._project.bits_per_channel)),
        }

    def _comp_by_name(self, name: str) -> object:
        for comp in self.comp._project.compositions:
            if comp.name == name:
                return HComp(self, comp)
        raise ExprError(f"comp {name!r} not found")

    def _footage(self, name: object = MISSING) -> HSource:
        """A footage item by name, any argument read as a string."""
        key = "undefined" if name is MISSING else ops.js_str(name)
        for item in self.comp._project.footages:
            if item.name == key:
                return HSource(self, item)
        raise _bad_argument(self, f"couldn’t find footage named ‘{key}’")

    def _val(self, v: object) -> float | list[float]:
        return ops.arg_value(v, self.legacy)

    def _length(self, a: object, b: object = ABSENT) -> float:
        return ops.v_length(self._val(a), None if b is ABSENT else self._val(b))

    def _normalize(self, a: object) -> object:
        """A zero vector gives NaN, except an array on the legacy engine."""
        v = self._val(a)
        if self.legacy and isinstance(v, list) and ops.v_length(v) == 0.0:
            raise ExprError("invalid numeric result (divide by zero?)")
        return ops.v_normalize(v)

    def _noise(self, *args: object) -> float:
        if len(args) != 1:
            raise _bad_method_args(self, "noise() needs exactly 1 argument")
        x = self._val(args[0])
        if isinstance(x, list) and len(x) > 3:
            raise ExprError("noise() takes 1 to 3 coordinates")
        return core.noise(x)

    def _interp(
        self, name: str, curve: Callable[[float], float] | None, *args: object
    ) -> object:
        """The times are scalars, the two values scalars or vectors."""
        if len(args) == 3:
            t = ops.arg_num(args[0], self.legacy, 1, name)
            tmin, tmax, v1, v2 = 0.0, 1.0, args[1], args[2]
        elif len(args) == 5:
            t = ops.arg_num(args[0], self.legacy, 1, name)
            tmin = ops.arg_num(args[1], self.legacy, 2, name)
            tmax = ops.arg_num(args[2], self.legacy, 3, name)
            v1, v2 = args[3], args[4]
        else:
            raise ExprError("linear/ease take 3 or 5 arguments")
        a = self._val(v1)
        b = self._val(v2)
        out = core.interpolate(
            t,
            tmin,
            tmax,
            a if isinstance(a, list) else [a],
            b if isinstance(b, list) else [b],
            curve,
        )
        return (
            out
            if (isinstance(a, list) or isinstance(b, list)) and len(out) > 1
            else out[0]
        )

    # -- time formatting -------------------------------------------------------
    def _ticks(self, t: object, fn: str) -> int:
        """A time argument as an int32 count of the comp's ticks, the current
        time plus the comp's start time when absent."""
        if t is ABSENT:
            tt = self.time + self.comp.display_start_time
        else:
            tt = ops.arg_num(t, self.legacy, 1, fn)
        return ae_time.round_double(tt * self.tb)

    def _fps(self, fps: object, fn: str) -> float:
        """A rate argument, `fn` as AE names it in the message. The inverse
        of the comp's frame duration when absent."""
        if fps is ABSENT:
            return 1.0 / _frame_duration(self.comp)
        f = ops.arg_num(fps, self.legacy, 2, fn.replace("()", ""))
        if not 0.0 < f < 1000.0:
            raise ExprError(
                f"fps argument to {fn} must be between 0 and 1000 exclusive"
            )
        return f

    def _flag(self, v: object, position: int, fn: str) -> bool:
        return v is not ABSENT and ops.arg_flag(v, self.legacy, position, fn)

    def _time_to_frames(
        self, t: object = ABSENT, fps: object = ABSENT, is_duration: object = ABSENT
    ) -> float:
        ticks = self._ticks(t, "timeToFrames")
        f = self._fps(fps, "timeToFrames()")
        dur = self._flag(is_duration, 3, "timeToFrames")
        fx = ae_time.fixed(f)
        if fx == 0:
            return 0.0
        return float(ae_time.frame_count(ticks, self.tb, dur, fx))

    def _time_to_timecode(
        self, t: object = ABSENT, base: object = ABSENT, is_duration: object = ABSENT
    ) -> str:
        ticks = self._ticks(t, "timeToTimecode")
        b = 30
        if base is not ABSENT:
            b = int(ops.arg_num(base, self.legacy, 2, "timeToTimecode"))
        if not 1 <= b <= 999:
            raise ExprError(
                "timecodeBase argument to timeToTimecode() must be between 1 and "
                "999 inclusive"
            )
        dur = self._flag(is_duration, 3, "timeToTimecode")
        return ae_time.timecode(ticks, self.tb, dur, 0, b, False)

    def _time_to_ntsc(
        self, t: object = ABSENT, drop: object = ABSENT, is_duration: object = ABSENT
    ) -> str:
        ticks = self._ticks(t, "timeToNTSCTimecode")
        dropping = self._flag(drop, 2, "timeToNTSCTimecode")
        dur = self._flag(is_duration, 3, "timeToNTSCTimecode")
        return ae_time.timecode(ticks, self.tb, dur, 0x1DF852, 30, dropping)

    def _time_to_feet(
        self,
        t: object = ABSENT,
        fps: object = ABSENT,
        per_foot: object = ABSENT,
        is_duration: object = ABSENT,
    ) -> str:
        ticks = self._ticks(t, "timeToFeetAndFrames")
        f = self._fps(fps, "timeToFeetAndFrames")
        p = 16
        if per_foot is not ABSENT:
            p = ae_time.int32(
                ops.arg_num(per_foot, self.legacy, 3, "timeToFeetAndFrames")
            )
        dur = self._flag(is_duration, 4, "timeToFeetAndFrames")
        fx = ae_time.fixed(f)
        if fx == 0:
            # a rate of 0 in 16.16 prints a timecode at 6 fps
            return ae_time.timecode(ticks, self.tb, dur, 0, 6, False)
        return ae_time.feet_and_frames(ticks, self.tb, dur, fx, p)

    def _time_to_current(
        self,
        t: object = ABSENT,
        fps: object = ABSENT,
        is_duration: object = ABSENT,
        drop: object = ABSENT,
    ) -> str:
        """The project's time display, taken as timecode (the default). The
        comp's drop frame setting when `drop` is absent."""
        ticks = self._ticks(t, "timeToCurrentFormat")
        f = self._fps(fps, "timeToCurrentFormat()")
        dur = self._flag(is_duration, 3, "timeToCurrentFormat")
        dropping = self._flag(drop, 4, "timeToCurrentFormat")
        if drop is ABSENT:
            dropping = bool(self.comp.drop_frame)
        # a rate of 0 in 16.16 prints a timecode at 6 fps
        return ae_time.timecode(ticks, self.tb, dur, ae_time.fixed(f), 6, dropping)

    def _look_at(self, origin: object, target: object) -> list:
        """The Orientation that aims a layer at `target` from `origin`,
        angles not wrapped (AE 2026)."""
        a = ops.vec3(self._val(origin), "lookAt")
        b = ops.vec3(self._val(target), "lookAt")
        m = _look_at_rotation(a, b)
        angles = _euler_xyz(
            m[0][0], m[0][1], m[0][2], m[1][0], m[1][1], m[1][2], m[2][2]
        )
        return list(angles)

    def _frames_to_time(self, frames: object = ABSENT, fps: object = ABSENT) -> float:
        if frames is ABSENT:
            raise ExprError("framesToTime() needs between 1 and 2 arguments")
        n = ops.arg_num(frames, self.legacy, 1, "framesToTime")
        return n / self._fps(fps, "framesToTime()")

    def _seed_random(self, seed: object = ABSENT, timeless: object = ABSENT) -> object:
        if seed is ABSENT:
            raise ExprError("seedRandom() needs between 1 and 2 arguments")
        s = ops.arg_num(seed, self.legacy, 1, "seedRandom")
        timeless_flag = self._flag(timeless, 2, "seedRandom")
        self.random_seed = s
        self.rng = core.ExprRandom.seeded(
            self.layer_id, self.sid, 0.0 if timeless_flag else self.time, s
        )
        return MISSING

    def _rand_pair(
        self,
        draw: Callable[[float, float], float],
        a: object = ABSENT,
        b: object = ABSENT,
    ) -> object:
        # random(max) / random(min, max): the base is the second argument
        # (0 when absent), the span runs to the first (1 when absent).
        hi = None if a is ABSENT else self._val(a)
        lo = None if b is ABSENT else self._val(b)
        hi_arr = hi if isinstance(hi, list) else ([] if hi is None else [hi])
        lo_arr = lo if isinstance(lo, list) else ([] if lo is None else [lo])
        n = max(len(hi_arr), len(lo_arr), 1)
        out = []
        for i in range(n):
            lo_i = lo_arr[i] if i < len(lo_arr) else 0.0
            hi_i = hi_arr[i] if i < len(hi_arr) else 1.0
            out.append(draw(lo_i, hi_i))
        if isinstance(hi, list) or isinstance(lo, list):
            return out
        return out[0]

    def _random(self, *args: object) -> object:
        if len(args) > 2:
            raise ExprError("random() takes at most 2 arguments")
        return self._rand_pair(self.rng.uniform, *args)

    def _gauss_random(self, *args: object) -> object:
        if len(args) > 2:
            raise ExprError("gaussRandom() takes at most 2 arguments")
        return self._rand_pair(
            lambda lo, hi: ((1.96 + self.rng.gaussian()) / 3.92) * (hi - lo) + lo, *args
        )

    def _posterize_time(self, fps: object) -> object:
        # A negative rate counts as its magnitude.
        f = abs(ops.arg_num(fps, self.legacy, 1, "posterizeTime"))
        # a rate of 0 sets the time to 0
        if f == 0.0:
            self.time = 0.0
        else:
            self.time = snap_round(math.floor(self.time * f) / f, self.tb)
        self.rng = core.ExprRandom.seeded(
            self.layer_id, self.sid, self.time, self.random_seed or 0.0
        )
        return MISSING


def _color_args(value: object, name: str) -> list:
    c = ops._unwrap(value)
    if not isinstance(c, list) or len(c) != 4:
        raise ExprError(f"{name}() takes a 4-element array")
    return [ops.to_num(x) for x in c]


def _rgb_to_hsl(rgba: object) -> list:
    return ae_color.rgb_to_hsl(_color_args(rgba, "rgbToHsl"))


def _hsl_to_rgb(hsla: object) -> list:
    return ae_color.hsl_to_rgb(_color_args(hsla, "hslToRgb"))


# --------------------------------------------------------- host objects
_TRANSFORM_ALIASES = {
    "anchorPoint": "ADBE Anchor Point",
    "position": "ADBE Position",
    "scale": "ADBE Scale",
    "rotation": "ADBE Rotate Z",
    "zRotation": "ADBE Rotate Z",
    "xRotation": "ADBE Rotate X",
    "yRotation": "ADBE Rotate Y",
    "orientation": "ADBE Orientation",
    "opacity": "ADBE Opacity",
    "pointOfInterest": "ADBE Anchor Point",
}


def ae_zoom(value: float, comp: CompItem) -> float:
    """A camera's zoom, a value within 1e-6 of the comp's default camera zoom
    read as that default."""
    default = default_camera_zoom(comp.width, comp.pixel_aspect)
    if abs(value - default) < 1e-6:
        return default
    return value


_CONVERSIONS = {
    "toComp": (True, "to"),
    "fromComp": (True, "from"),
    "toCompVec": (True, "to_vec"),
    "fromCompVec": (True, "from_vec"),
    "toWorld": (False, "to"),
    "fromWorld": (False, "from"),
    "toWorldVec": (False, "to_vec"),
    "fromWorldVec": (False, "from_vec"),
}


def _apply4(m: Mat4, v: list) -> list:
    out = []
    for i in range(4):
        row = m[i]
        out.append(row[0] * v[0] + row[1] * v[1] + row[2] * v[2] + row[3] * v[3])
    return out


def _transpose4(m: Mat4) -> Mat4:
    return Mat4([[m[j][i] for j in range(4)] for i in range(4)])


def _inverse4(m: Mat4) -> Mat4:
    """Gauss-Jordan inverse: `Mat4.inverse` judges singularity on the
    affine part, which a projection does not have."""
    a = [list(m[i]) + [1.0 if i == j else 0.0 for j in range(4)] for i in range(4)]
    for col in range(4):
        pivot = max(range(col, 4), key=lambda r: abs(a[r][col]))
        if a[pivot][col] == 0.0:
            raise ExprError("singular transform")
        a[col], a[pivot] = a[pivot], a[col]
        scale = 1.0 / a[col][col]
        a[col] = [x * scale for x in a[col]]
        for r in range(4):
            if r != col and a[r][col] != 0.0:
                f = a[r][col]
                a[r] = [x - f * y for x, y in zip(a[r], a[col])]
    return Mat4([row[4:] for row in a])


@functools.lru_cache(maxsize=None)
def camel(name: str) -> str:
    """A property's display name as expressions spell it: `Mask Opacity`
    is `maskOpacity`."""
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", name) if p]
    if not parts:
        return ""
    head = parts[0][0].lower() + parts[0][1:]
    return head + "".join(p[0].upper() + p[1:] for p in parts[1:])


# Light Options expressions do not name (AE 2026).
_UNNAMED = frozenset({"ADBE Light Falloff Start", "ADBE Light Falloff Distance"})


def find_child(group: PropertyGroup, name: str) -> PropertyBase | None:
    """The child of `group` whose display name spells `name`, else `None`."""
    for child in group.properties:
        if child.match_name in _UNNAMED:
            continue
        spelled = camel(child.name)
        # `Compositing Options` is `compositingOption`, like `cameraOption`.
        if spelled == name or spelled == name + "s":
            return child
    return None


# Layer-level names that are not a camel-cased display name.
_LAYER_GROUPS = {
    "transform": "ADBE Transform Group",
    "cameraOption": "ADBE Camera Options Group",
    "lightOption": "ADBE Light Options Group",
    "materialOption": "ADBE Material Options Group",
    "text": "ADBE Text Properties",
    "marker": "ADBE Marker",
    "timeRemap": "ADBE Time Remapping",
    "audio": "ADBE Audio Group",
}
# The Material Options a 3-D layer exposes by these names (AE 2026).
_MATERIAL_ATTRS = {
    "acceptsLights": "ADBE Accepts Lights",
    "acceptsShadows": "ADBE Accepts Shadows",
    "ambient": "ADBE Ambient Coefficient",
    "castsShadows": "ADBE Casts Shadows",
    "diffuse": "ADBE Diffuse Coefficient",
    "lightTransmission": "ADBE Light Transmission",
    "metal": "ADBE Metal Coefficient",
    "shininess": "ADBE Shininess Coefficient",
    "specular": "ADBE Specular Coefficient",
}
_LAYER_ROTATIONS = {
    "rotationX": "ADBE Rotate X",
    "rotationY": "ADBE Rotate Y",
    "rotationZ": "ADBE Rotate Z",
}
# Members a camera or a light does not have, a light keeping castsShadows.
_AV_ONLY = frozenset(
    ["width", "height", "anchorPoint", "scale", "opacity", "audioLevels"]
    + ["source", "timeRemap"]
    + list(_MATERIAL_ATTRS)
)
# The class the legacy engine names for a member a layer does not have.
_LEGACY_LAYER_CLASS = {LayerType.CAMERA: "Camera", LayerType.LIGHT: "Light"}
# Groups whose children a layer exposes directly (`layer.zoom`).
_LAYER_SHORTCUT_GROUPS = (
    "ADBE Transform Group",
    "ADBE Camera Options Group",
    "ADBE Light Options Group",
    "ADBE Material Options Group",
    "ADBE Audio Group",
)


def wrap(ctx: EvalContext, node: object) -> object:
    if isinstance(node, Layer):
        return HLayer(ctx, node)
    if isinstance(node, PropertyGroup):
        return HGroup(ctx, node)
    if isinstance(node, Property):
        if node.property_value_type == PVT.LAYER_INDEX:
            # A layer parameter reads as the layer it names (AE 2026).
            layer = _layer_param_target(node)
            if layer is not None:
                return HLayer(ctx, layer)
        return HProp(ctx, node)
    return node


def _layer_param_target(prop: Property) -> Layer | None:
    """The layer a layer parameter names, `None` for none."""
    layers = prop._containing_layer.containing_comp.layers
    index = int(cast("float", prop._own_value()))
    return layers[index - 1] if 1 <= index <= len(layers) else None


def wrap_named(ctx: EvalContext, node: PropertyBase) -> object:
    """A child reached by its spelled name. `xPosition` and its kin hash as
    two indices, the transform group's in the layer and their own in the
    group, where the property's own expression hashes the match names. A
    2-D layer has no `zPosition` (AE 2026)."""
    if node.match_name == "ADBE Position_2" and not node._containing_layer.is_3d:
        return MISSING
    obj = wrap(ctx, node)
    if isinstance(obj, HProp) and node.match_name in _SEPARATED_DIMENSIONS:
        group = cast("PropertyGroup", node.parent_property)
        obj.index_stream = [group.property_index, node.property_index]
    return obj


# ------------------------------------------------- index arguments (AE 2026)
_NOT_FOUND = (
    "is missing or does not exist. It may have been renamed, moved, deleted, "
    "or the name may have been mistyped"
)


class MissingMember(ExprError):
    """A member the object does not have, read on the legacy engine, which
    `typeof` reads as undefined (AE 2026)."""


def missing_member(name: str, cls: str) -> MissingMember:
    return MissingMember(
        f"property or method named ‘{name}’ in Class ‘{cls}’ {_NOT_FOUND}"
    )


def _bad_argument(ctx: EvalContext, msg: str) -> ExprError:
    return ExprError(("Bad argument: " if ctx.legacy else "") + msg)


def _bad_method_args(ctx: EvalContext, msg: str) -> ExprError:
    return ExprError(("Bad method arguments: " if ctx.legacy else "") + msg)


def _index_arg(ctx: EvalContext, v: object, position: int, native: str) -> int:
    """A layer, effect, mask or param index. The legacy engine takes only an
    integral Number inside int32 that is not -0. The JS engine takes
    ToNumber truncated to int32, NaN, +-Infinity and out of range values
    giving INT_MIN."""
    if not ctx.legacy:
        return ae_time.int32(ops.to_num(v))
    if (
        ops.is_num(v)
        and float(v).is_integer()
        and -(2**31) <= v < 2**31
        and not (v == 0 and math.copysign(1.0, v) < 0)
    ):
        return int(v)
    if isinstance(v, HProp):
        shown = "[object Property]"
    elif isinstance(v, HostObject):
        shown = f"[object {v.legacy_class}]"
    elif v is MISSING:
        shown = "undefined"
    else:
        shown = ops.js_str(v)
    raise ExprError(
        f"Bad method arguments: Incorrect type for argument {position} "
        f"(expected: '{native}'  provided: '{shown}')"
    )


def _group_index(ctx: EvalContext, v: object) -> int:
    """The index of a group call, `effect(1)(i)`. JS takes ToInt32 of
    ToNumber. Legacy truncates numbers and booleans, reads any other value
    as 0 and refuses a property or a layer."""
    if ctx.legacy:
        if isinstance(v, (HProp, HLayer)):
            raise _bad_argument(ctx, "index out of range")
        if not (isinstance(v, bool) or ops.is_num(v)):
            return 0
    x = ops.to_num(v)
    if math.isnan(x) or math.isinf(x):
        return 0
    return ae_time.wrap32(int(x))


def _property_group(ctx: EvalContext, node: PropertyBase, n: object) -> object:
    """`propertyGroup(countUp)`, 1 being the parent and the layer the last."""
    chain = []
    p = node.parent_property
    while p is not None:
        chain.append(p)
        if isinstance(p, Layer):
            break
        p = p.parent_property
    k = 1 if n is ABSENT else int(ops.arg_num(n, ctx.legacy, 1, "marker"))
    if not 1 <= k <= len(chain):
        raise _bad_method_args(
            ctx,
            "countUp argument to propertyGroup() must be between 1 and "
            f"{len(chain)} inclusive",
        )
    group = wrap(ctx, chain[k - 1])
    if isinstance(group, HGroup):
        group.from_child = True
    return group


class HComp(HostObject):
    js_type = "object"
    legacy_class = "Comp"

    def __init__(self, ctx: EvalContext, comp: CompItem) -> None:
        self.ctx = ctx
        self.comp = comp

    def text(self) -> str:
        return "[object Comp]"

    def get(self, name: str) -> object:
        c = self.comp
        if name == "layer":
            return HostFn(self._layer)
        if name == "numLayers":
            return float(len(c.layers))
        if name == "width":
            return float(c.width)
        if name == "height":
            return float(c.height)
        if name == "duration":
            return float(c.duration)
        if name == "frameDuration":
            return _frame_duration(c)
        if name == "pixelAspect":
            return float(c.pixel_aspect)
        if name == "name":
            return c.name
        if name == "displayStartTime":
            return float(c.display_start_time)
        if name == "ntscDropFrame":
            return bool(c.drop_frame)
        if name == "shutterAngle":
            return float(c.shutter_angle)
        if name == "shutterPhase":
            return float(c.shutter_phase)
        if name == "bgColor":
            return [float(x) for x in c.bg_color] + [1.0]
        if name == "activeCamera":
            cam = c._active_camera_at(self.ctx.time)
            if cam is not None:
                return HLayer(self.ctx, cam)
            # A comp with a 3-D layer renders through AE's default camera.
            if any(layer._ldta.three_d_layer for layer in c.layers):
                return HDefaultCamera(c)
            raise ExprError("no active camera")
        if name == "marker":
            prop = c.marker_property
            return HProp(self.ctx, prop) if prop is not None else MISSING
        if name == "layerByComment":
            return HostFn(self._layer_by_comment)
        return MISSING

    def _layer(self, key: object = ABSENT, rel: object = ABSENT) -> object:
        """By name, by 1-based index, or a layer plus an offset, the sum not
        wrapped (AE 2026)."""
        layers = self.comp.layers
        if isinstance(key, str) or isinstance(rel, str):
            if rel is not ABSENT:
                raise ExprError('layer("name") can only take one argument')
            return self._layer_named(cast("str", key))
        if isinstance(key, HLayer) and rel is not ABSENT:
            idx = key.layer.index + 1 + _index_arg(self.ctx, rel, 2, "int")
        else:
            # A layer alone is not an index, JS reads it as NaN.
            idx = _index_arg(self.ctx, key, 1, "int")
        if not 1 <= idx <= len(layers):
            raise _bad_argument(self.ctx, f"layer index {idx} out of range")
        return HLayer(self.ctx, layers[idx - 1])

    def _layer_named(self, name: str) -> HLayer:
        for layer in self.comp.layers:
            if layer.name == name:
                return HLayer(self.ctx, layer)
        raise ExprError(f"layer named ‘{name}’ {_NOT_FOUND}")

    def _layer_by_comment(self, text: object = ABSENT) -> HLayer:
        """The first layer whose comment contains `text`, case sensitive."""
        if not isinstance(text, str):
            raise ExprError("Unexpected arguments in layerByComment")
        for layer in self.comp.layers:
            if text in layer.comment:
                return HLayer(self.ctx, layer)
        raise ExprError(f"layer named ‘{text}’ {_NOT_FOUND}")


class HDefaultCamera(HostObject):
    """The camera AE adds to a comp with 3-D layers and no camera layer.
    Members other than these four are unprobed (AE 2026)."""

    legacy_class = "Camera"

    def __init__(self, comp: CompItem) -> None:
        self.comp = comp

    def text(self) -> str:
        return "Default"

    def get(self, name: str) -> object:
        c = self.comp
        zoom = default_camera_zoom(c.width, c.pixel_aspect)
        if name == "name":
            return "Default"
        if name == "zoom":
            return zoom
        if name == "position":
            return [c.width / 2, c.height / 2, -zoom]
        if name == "index":
            return float(-(2**31) + 1)
        return MISSING


class HLayer(HostObject):
    @property
    def legacy_class(self) -> str:
        return _LEGACY_LAYER_CLASS.get(self.layer._ldta.layer_type, "Layer")

    def __init__(self, ctx: EvalContext, layer: Layer) -> None:
        self.ctx = ctx
        self.layer = layer

    def text(self) -> str:
        return self.layer.name

    def get(self, name: str, children: bool = True) -> object:
        L = self.layer
        ctx = self.ctx
        kind = L._ldta.layer_type
        if kind in _RIG_TYPES and name in _AV_ONLY:
            if name == "castsShadows" and kind == LayerType.LIGHT:
                options = cast("PropertyGroup", L["ADBE Light Options Group"])
                return HProp(ctx, cast("Property", options["ADBE Casts Shadows"]))
            return MISSING
        if name in ("xRotation", "yRotation"):
            return MISSING
        if kind == LayerType.LIGHT and name in ("falloff", "falloffDistance", "radius"):
            return MISSING
        if name in _MATERIAL_ATTRS or name == "orientation":
            if not self._is_3d():
                raise ExprError(
                    f"layer property named {name} only exists for 3D layers"
                )
            if name == "orientation":
                transform = cast("PropertyGroup", L["ADBE Transform Group"])
                return HProp(ctx, cast("Property", transform["ADBE Orientation"]))
            group = cast("PropertyGroup", L["ADBE Material Options Group"])
            return HProp(ctx, cast("Property", group[_MATERIAL_ATTRS[name]]))
        if name in _LAYER_ROTATIONS:
            transform = cast("PropertyGroup", L["ADBE Transform Group"])
            return HProp(ctx, cast("Property", transform[_LAYER_ROTATIONS[name]]))
        if name == "timeRemap" and not L.time_remap_enabled:
            raise ExprError(
                "Layer doesn’t have time remapping on; can’t use timeRemap property"
            )
        if name == "audioActive":
            return kind not in _RIG_TYPES and L.audio_active_at_time(ctx.time)
        if name == "index":
            return float(L.index + 1)
        if name == "name":
            return L.name
        if name == "width":
            return float(L.width)
        if name == "height":
            return float(L.height)
        if name == "inPoint":
            return float(L.in_point)
        if name == "outPoint":
            return float(L.out_point)
        if name == "startTime":
            return float(L.start_time)
        if name == "hasParent":
            return L.parent is not None
        if name == "parent":
            return HLayer(ctx, L.parent) if L.parent is not None else None
        if name == "enabled":
            return bool(L.enabled)
        if name == "active":
            return bool(L.active_at_time(ctx.time))
        if name == "hasVideo":
            return bool(L.has_video)
        if name == "hasAudio":
            return kind not in _RIG_TYPES and bool(L.has_audio)
        if name == "sourceTime":
            return HostFn(self._source_time)
        if name in _LAYER_GROUPS:
            try:
                return wrap(ctx, L[_LAYER_GROUPS[name]])
            except (KeyError, TypeError):
                return MISSING
        if name in _TRANSFORM_ALIASES:
            transform = cast("PropertyGroup", L["ADBE Transform Group"])
            return HProp(ctx, cast("Property", transform[_TRANSFORM_ALIASES[name]]))
        if name == "effect":
            return HostFn(
                lambda key=ABSENT: self._child_of(
                    "ADBE Effect Parade", key, "effect", "unsigned int"
                )
            )
        if name == "mask":
            return HostFn(
                lambda key=ABSENT: self._child_of(
                    "ADBE Mask Parade", key, "mask", "int"
                )
            )
        if name == "essentialProperty":
            return HostFn(
                lambda key=ABSENT: self._child_of(
                    "ADBE Layer Overrides", key, "essentialProperty", "int"
                )
            )
        if name == "sourceRectAtTime":
            return HostFn(self._source_rect)
        if name in _CONVERSIONS:
            in_comp, kind = _CONVERSIONS[name]
            return HostFn(
                lambda p=MISSING, t=ABSENT: self._convert(
                    self._vector_arg(p, name), self._space_time(t, name), in_comp, kind
                )
            )
        if name == "fromCompToSurface":
            return HostFn(self._from_comp_to_surface)
        if name == "source":
            source = L.source
            if source is None:
                raise ExprError("this layer has no source")
            if hasattr(source, "layers"):
                return HComp(ctx, source)
            return HSource(ctx, source)
        if name == "propertyIndex":
            raise _bad_method_args(ctx, "propertyIndex can’t be used on this Property")
        if name == "propertyGroup":
            return HostFn(self._property_group)
        if not children:
            return MISSING
        try:
            return wrap(ctx, L[name])
        except (KeyError, TypeError):
            pass
        child = find_child(L, name)
        if child is not None:
            return wrap_named(ctx, child)
        for match_name in _LAYER_SHORTCUT_GROUPS:
            try:
                group = cast("PropertyGroup", L[match_name])
            except (KeyError, TypeError):
                continue
            child = find_child(group, name)
            if child is not None:
                return wrap_named(ctx, child)
        return MISSING

    def _source_time(self, t: object = ABSENT) -> float:
        """The layer's source time at comp time `t`: the Time Remap value
        when enabled, else the stretched layer time. AE holds `t` to
        [-10800, 10800] s and snaps it to the layer's ticks, half up, before
        mapping it (AE 2026)."""
        L = self.layer
        tt = self._t(t, 1, "sourceTime")
        tt = snap_round(min(max(tt, -10800.0), 10800.0), L._layer_timebase())
        if getattr(L, "time_remap_enabled", False):
            remap = cast("Property", L["ADBE Time Remapping"])
            value = float(cast("float", self.ctx.pre_value(remap, tt)))
            source = L.source
            if source is not None and hasattr(source, "layers"):
                return snap_round(value, int(source._cdta.internal_timebase))
            return value
        transform = cast("PropertyGroup", L["ADBE Transform Group"])
        anchor = cast("Property", transform["ADBE Opacity"])
        return anchor._layer_time_from_comp(tt)

    def call(self, args: list) -> object:
        return self._child(self.layer, args[0])

    def _property_group(self, n: object = ABSENT) -> object:
        raise _bad_method_args(
            self.ctx, "Layer-level property groups don't have enclosing groups"
        )

    def _child(self, group: PropertyGroup, key: object) -> object:
        key = ops._unwrap(key)
        try:
            if isinstance(key, str):
                return wrap(self.ctx, group[key])
            return wrap(self.ctx, group[int(ops.to_num(key)) - 1])
        except (KeyError, IndexError):
            raise ExprError(f"property {key!r} not found") from None

    def _child_of(self, parade: str, key: object, kind: str, native: str) -> object:
        """`effect(i)` or `mask(i)`, by name or by 1-based index."""
        group = cast("PropertyGroup", self.layer[parade])
        if isinstance(key, str):
            try:
                return wrap(self.ctx, group[key])
            except (KeyError, IndexError):
                raise ExprError(f"{kind} named ‘{key}’ {_NOT_FOUND}") from None
        i = _index_arg(self.ctx, key, 1, native)
        children = group.properties
        if not 1 <= i <= len(children):
            raise _bad_argument(self.ctx, f"{kind}() index out of range")
        return wrap(self.ctx, children[i - 1])

    def _t(self, t: object, position: int, fn: str) -> float:
        """A time argument, the current time when absent."""
        if t is ABSENT:
            return self.ctx.time
        return ops.arg_num(t, self.ctx.legacy, position, fn)

    def _source_rect(self, t: object = ABSENT, extents: object = ABSENT) -> object:
        """A camera or a light has an empty rect. With `extents`, paragraph
        text reports its text box, not its ink (AE 2026, expressions only)."""
        L = self.layer
        tt = self._t(t, 1, "sourceRectAtTime")
        ext = extents is not ABSENT and ops.arg_flag(
            extents, self.ctx.legacy, 2, "sourceRectAtTime"
        )
        if L._ldta.layer_type in _RIG_TYPES:
            return HDict({"top": 0.0, "left": 0.0, "width": 0.0, "height": 0.0})
        if ext and L._ldta.layer_type == LayerType.TEXT:
            text = cast("PropertyGroup", L["ADBE Text Properties"])
            document = cast("Property", text["ADBE Text Document"])
            doc = cast("TextDocument", document.value_at_time(tt))
            if doc.box_text:
                (left, top), (width, height) = (
                    cast("list[float]", doc.box_text_pos),
                    cast("list[float]", doc.box_text_size),
                )
                return HDict(
                    {"top": top, "left": left, "width": width, "height": height}
                )
        layer_time = (tt - L.start_time) / (L.stretch / 100.0)
        return HDict(L.source_rect_at_time(layer_time, ext))

    # -- space conversions --------------------------------------------------
    # One 4x4 per space (AE 2026). A point goes through the matrix, or its
    # inverse, with a perspective divide. A vector goes through the
    # inverse transpose on the way out and the transpose on the way back,
    # undivided. A 3-D layer's comp matrix is the active camera's
    # projection, whose depth is `zoom - zoom / z_camera`.

    def _is_3d(self) -> bool:
        layer = self.layer
        return bool(layer._ldta.three_d_layer) or layer._ldta.layer_type in _RIG_TYPES

    def _world_m(self, tt: float) -> Mat4:
        layer = self.layer
        if layer._ldta.layer_type in _RIG_TYPES:
            return build_world_matrix(layer, tt, as_parent=True)
        if self._is_3d():
            return layer._world_matrix(tt)
        w = layer._world_matrix(tt)
        return Mat4(
            [
                [w[0][0], w[0][1], 0.0, w[0][3]],
                [w[1][0], w[1][1], 0.0, w[1][3]],
                [0.0, 0.0, 1.0, 0.0],
                [0.0, 0.0, 0.0, 1.0],
            ]
        )

    def _comp_m(self, tt: float) -> Mat4:
        world = self._world_m(tt)
        if not self._is_3d():
            return world
        comp = self.layer.containing_comp
        cx = comp.width / 2.0
        cy = comp.height / 2.0
        camera = comp._active_camera_at(tt)
        if camera is None:
            zoom = default_camera_zoom(comp.width, comp.pixel_aspect)
            view = Mat4(
                [
                    [1.0, 0.0, 0.0, -cx],
                    [0.0, 1.0, 0.0, -cy],
                    [0.0, 0.0, 1.0, zoom],
                    [0.0, 0.0, 0.0, 1.0],
                ]
            )
        else:
            options = cast("PropertyGroup", camera["ADBE Camera Options Group"])
            zoom_prop = cast("Property", options["ADBE Camera Zoom"])
            zoom = ae_zoom(float(cast("float", zoom_prop.value_at_time(tt))), comp)
            view = build_world_matrix(camera, tt, as_parent=True).inverse()
        project = Mat4(
            [
                [1.0, 0.0, cx / zoom, 0.0],
                [0.0, 1.0, cy / zoom, 0.0],
                [0.0, 0.0, 1.0, -1.0],
                [0.0, 0.0, 1.0 / zoom, 0.0],
            ]
        )
        return project @ view @ world

    def _space_num(self, v: object, position: int, fn: str) -> float:
        """The scalar check, the message naming `fn` without parentheses."""
        try:
            return ops.arg_num(v, self.ctx.legacy, position, fn)
        except ExprError as e:
            raise ExprError(str(e).replace(f"{fn}()", fn)) from None

    def _space_time(self, t: object, fn: str) -> float:
        return self.ctx.time if t is ABSENT else self._space_num(t, 2, fn)

    def _vector_arg(self, p: object, fn: str) -> list:
        """The point or vector of a space conversion, an array of 2 or 3
        numbers, a one-element array not unwrapped (AE 2026)."""
        v = ops._unwrap(p)
        if isinstance(v, list):
            if not v:
                raise ExprError(ops.UNDEFINED_MSG)
            if len(v) in (2, 3):
                return [self._space_num(x, 1, fn) for x in v]
        elif not (
            v is None or v is MISSING or isinstance(v, (bool, str)) or ops.is_num(v)
        ):
            # an object, a function or a layer
            self._space_num(v, 1, fn)
        raise _bad_argument(
            self.ctx, f"First argument to {fn} must be a vector of length 2 or 3"
        )

    def _from_comp_to_surface(self, p: object = MISSING, t: object = ABSENT) -> list:
        """The point of the layer's z = 0 plane under comp point `p`, the
        active camera's ray met with the plane on a 3-D layer. The active
        camera itself, or a plane met behind it, cannot be projected onto
        (AE 2026)."""
        fn = "fromCompToSurface"
        x, y = self._vector_arg(p, fn)[:2]
        tt = self._space_time(t, fn)
        if not self._is_3d():
            return self._convert([x, y], tt, True, "from")[:2]
        error = ExprError("Couldn’t project comp point onto layer in " + fn)
        if self.layer.containing_comp._active_camera_at(tt) is self.layer:
            raise error
        m = self._comp_m(tt)
        # The layer point (u, v, 0) lands on (x, y): two linear equations.
        a = [m[0][i] - x * m[3][i] for i in (0, 1, 3)]
        b = [m[1][i] - y * m[3][i] for i in (0, 1, 3)]
        det = a[0] * b[1] - a[1] * b[0]
        if det == 0.0:
            raise error
        u = (a[1] * b[2] - a[2] * b[1]) / det
        v = (a[2] * b[0] - a[0] * b[2]) / det
        if m[3][0] * u + m[3][1] * v + m[3][3] <= 0.0:
            raise error
        return [u, v]

    def _convert(self, pt: list, tt: float, comp: bool, kind: str) -> list:
        pt = pt + [0.0] * (3 - len(pt))
        m = self._comp_m(tt) if comp else self._world_m(tt)
        if kind in ("from", "to_vec"):
            m = _inverse4(m)
        if kind in ("to_vec", "from_vec"):
            m = _transpose4(m)
            out = _apply4(m, pt[:3] + [0.0])
        else:
            out = _apply4(m, pt[:3] + [1.0])
            w = out[3]
            if w >= 1e-12 or w <= -1e-12:
                inv = 1.0 / w
                out = [out[0] * inv, out[1] * inv, out[2] * inv]
        if not self._is_3d():
            return out[:2]
        return out[:3]


class HSource(HostObject):
    """A footage item, a layer's source or `footage(name)`."""

    js_type = "object"
    legacy_class = "Footage"

    def __init__(self, ctx: EvalContext, item: FootageItem) -> None:
        self.ctx = ctx
        self.item = item

    def text(self) -> str:
        return "[object Footage]"

    def get(self, name: str) -> object:
        item = self.item
        if name == "width":
            return float(item.width)
        if name == "height":
            return float(item.height)
        if name == "name":
            return item.name
        if name == "duration":
            return float(item.duration)
        if name == "frameDuration":
            return 1.0 / item.frame_rate if item.frame_rate else 0.0
        if name == "pixelAspect":
            return float(item.pixel_aspect)
        if name == "ntscDropFrame":
            return bool(item.main_source._sspc.drop_frame)
        # A JSON file has its text and data, read from disk like AE, any
        # other footage none.
        is_json = item.file is not None and item.file.lower().endswith(".json")
        if name == "sourceText":
            if not is_json:
                return None
            with open(item.file, encoding="utf-8") as f:
                return f.read()
        if name == "sourceData":
            if not is_json:
                return None
            raise ExprError("sourceData of a JSON file is not supported")
        if name in ("dataValue", "dataKeyCount", "dataKeyTimes", "dataKeyValues"):

            def data(*args: object) -> object:
                if is_json:
                    raise ExprError(f"{name} of a JSON file is not supported")
                return MISSING if self.ctx.legacy else None

            return HostFn(data)
        return MISSING


class HProject(HostObject):
    """`thisProject`, the project's colour settings."""

    legacy_class = "Project"

    def __init__(self, project: Project) -> None:
        self.project = project

    def get(self, name: str) -> object:
        if name == "bitsPerChannel":
            return float(int(self.project.bits_per_channel))
        if name == "linearBlending":
            return bool(self.project.linear_blending)
        return MISSING


# The JavaScript engine's Source Text members (AE 2026).
_TEXT_MEMBERS = (
    "style",
    "getStyleAt",
    "createStyle",
    "isHorizontalText",
    "isVerticalText",
    "isPointText",
    "isParagraphText",
)

# TextStyle getters read from the character range of the style's character.
_STYLE_FIELDS = {
    "fontSize": "font_size",
    "font": "font",
    "tracking": "tracking",
    "baselineShift": "baseline_shift",
    "applyFill": "apply_fill",
    "applyStroke": "apply_stroke",
    "strokeWidth": "stroke_width",
    "isFauxBold": "faux_bold",
    "isFauxItalic": "faux_italic",
    "isLigature": "ligature",
    "isHangingRoman": "hanging_roman",
    "isEveryLineComposer": "every_line_composer",
    "firstLineIndent": "first_line_indent",
    "leftMargin": "start_indent",
    "rightMargin": "end_indent",
    "spaceBefore": "space_before",
    "spaceAfter": "space_after",
    "tsume": "tsume",
}

# The strings of the enumerated getters and setters, the defaults measured
# on AE 2026, the others from the expression reference.
_STYLE_ENUMS = {
    "justification": (
        "justification",
        {
            ParagraphJustification.LEFT_JUSTIFY: "alignLeft",
            ParagraphJustification.RIGHT_JUSTIFY: "alignRight",
            ParagraphJustification.CENTER_JUSTIFY: "alignCenter",
            ParagraphJustification.FULL_JUSTIFY_LASTLINE_LEFT: "justifyLastLeft",
            ParagraphJustification.FULL_JUSTIFY_LASTLINE_RIGHT: "justifyLastRight",
            ParagraphJustification.FULL_JUSTIFY_LASTLINE_CENTER: "justifyLastCenter",
            ParagraphJustification.FULL_JUSTIFY_LASTLINE_FULL: "justifyFull",
        },
    ),
    "direction": (
        "direction",
        {
            ParagraphDirection.DIRECTION_LEFT_TO_RIGHT: "left-to-right",
            ParagraphDirection.DIRECTION_RIGHT_TO_LEFT: "right-to-left",
        },
    ),
    "baselineDirection": (
        "baseline_direction",
        {
            BaselineDirection.BASELINE_WITH_STREAM: "default",
            BaselineDirection.BASELINE_VERTICAL_ROTATED: "rotated",
            BaselineDirection.BASELINE_VERTICAL_CROSS_STREAM: "tate-chuu-yoko",
        },
    ),
    "baselineOption": (
        "font_baseline_option",
        {
            FontBaselineOption.FONT_NORMAL_BASELINE: "default",
            FontBaselineOption.FONT_FAUXED_SUPERSCRIPT: "superscript",
            FontBaselineOption.FONT_FAUXED_SUBSCRIPT: "subscript",
        },
    ),
    "digitSet": (
        "digit_set",
        {DigitSet.DEFAULT_DIGITS: "default", DigitSet.HINDI_DIGITS: "hindidigits"},
    ),
    "kerningType": (
        "auto_kern_type",
        {
            AutoKernType.NO_AUTO_KERN: "manual",
            AutoKernType.METRIC_KERN: "metrics",
            AutoKernType.OPTICAL_KERN: "optical",
        },
    ),
    "leadingType": (
        "leading_type",
        {
            LeadingType.ROMAN_LEADING_TYPE: "bottom-to-bottom",
            LeadingType.JAPANESE_LEADING_TYPE: "top-to-top",
        },
    ),
    "lineJoin": (
        "line_join_type",
        {
            LineJoinType.LINE_JOIN_MITER: "miter",
            LineJoinType.LINE_JOIN_ROUND: "round",
            LineJoinType.LINE_JOIN_BEVEL: "bevel",
        },
    ),
}

_STYLE_NUMBER_SETTERS = (
    "setBaselineShift",
    "setFirstLineIndent",
    "setFontSize",
    "setHorizontalScaling",
    "setLeading",
    "setLeftMargin",
    "setRightMargin",
    "setSpaceAfter",
    "setSpaceBefore",
    "setStrokeWidth",
    "setTracking",
    "setTsume",
    "setVerticalScaling",
    "setAllCaps",
    "setApplyFill",
    "setApplyStroke",
    "setAutoLeading",
    "setEveryLineComposer",
    "setFauxBold",
    "setFauxItalic",
    "setHangingRoman",
    "setLigature",
    "setSmallCaps",
)

# Setters that take their value alone, AE 2026 refuses a range.
_STYLE_ONE_ARG = (
    "setDirection",
    "setEveryLineComposer",
    "setFirstLineIndent",
    "setHangingRoman",
    "setJustification",
    "setLeadingType",
    "setLeftMargin",
    "setRightMargin",
    "setSpaceAfter",
    "setSpaceBefore",
    "setText",
)

_STYLE_SETTERS = (
    _STYLE_NUMBER_SETTERS
    + _STYLE_ONE_ARG
    + ("setFillColor", "setStrokeColor", "setFont", "setKerning", "replaceText")
    + tuple("set" + k[0].upper() + k[1:] for k in _STYLE_ENUMS)
)


class HStyle(HostObject):
    """A TextStyle, the style of one character of a text document, no
    document for `createStyle()`. Getters read that document whatever
    setters ran before. Setters check their arguments, only `setText` and
    `replaceText` change what a Source Text result shows (AE 2026)."""

    js_type = "object"

    def text(self) -> str:
        return "[object Object]"

    def __init__(
        self,
        ctx: EvalContext,
        doc: TextDocument | None,
        index: int = 0,
        edits: tuple = (),
    ) -> None:
        self.ctx = ctx
        self.doc = doc
        self.index = index
        # Replacements of the result text, as text, start and count.
        self.edits = edits

    def text_of(self, base: str) -> str:
        """The result text of a Source Text expression returning this
        style, the property's own text with the replacements applied."""
        text = base
        for value, start, count in self.edits:
            n = len(text)
            start = max(0, min(start, n))
            end = n if count is None else start + max(0, min(count, n - start))
            text = text[:start] + value + text[end:]
        return text

    def get(self, name: str) -> object:
        if name in _STYLE_SETTERS:
            return HostFn(lambda *args: self._set(name, args))
        if self.doc is None:
            return 0.0 if name == "fontSize" else MISSING
        n = len(self.doc.text)
        r = self.doc.character_range(self.index, min(self.index + 1, n))
        field = _STYLE_FIELDS.get(name)
        if field is not None:
            value = getattr(r, field)
            return plain(value) if value is not None else MISSING
        if name in _STYLE_ENUMS:
            field, names = _STYLE_ENUMS[name]
            return names.get(getattr(r, field), MISSING)
        if name in ("horizontalScaling", "verticalScaling"):
            value = r.horizontal_scale if name[0] == "h" else r.vertical_scale
            return value * 100.0 if value is not None else MISSING
        if name in ("fillColor", "strokeColor"):
            key = "53" if name == "fillColor" else "54"
            colour = r._resolve_mixed("char", key, _parse_color, None, None)
            return plain(colour) if colour is not None else MISSING
        if name in ("isAllCaps", "isSmallCaps"):
            caps = FontCapsOption.FONT_ALL_CAPS
            if name == "isSmallCaps":
                caps = FontCapsOption.FONT_SMALL_CAPS
            return r.font_caps_option == caps
        if name == "leading":
            # The stored leading in float32, AE's 0.01 while auto leading
            # is on.
            raw = r._resolve_mixed("char", "5", float, None, None)
            return _f4(raw) if raw is not None else MISSING
        if name == "kerning":
            value = r.kerning
            return float(value) if value is not None else 0.0
        return MISSING

    def _set(self, name: str, args: tuple) -> HStyle:
        legacy = self.ctx.legacy
        if name in _STYLE_ONE_ARG and len(args) != 1:
            raise ExprError(f"{name}() needs exactly 1 argument")
        value = args[0] if args else MISSING
        if name in ("setFillColor", "setStrokeColor"):
            ops.arg_vec(value, legacy)
        elif name in _STYLE_NUMBER_SETTERS or name == "setKerning":
            ops.arg_num(value, legacy, 1, name)
        elif name not in ("setFont", "setText", "replaceText"):
            names = _STYLE_ENUMS[name[3].lower() + name[4:]][1]
            if ops._unwrap(value) not in names.values():
                raise ExprError(
                    f"{ops.js_str(value)} is not a legal value for argument 1 to {name}()"
                )
        # The start and the character count, setKerning's character index.
        span = []
        for i in range(1, min(len(args), 3)):
            span.append(int(ops.arg_num(args[i], legacy, i + 1, name)))
        if name not in ("setText", "replaceText"):
            return self
        value = ops._unwrap(value)
        text = "" if value is None or value is MISSING else ops.js_str(value)
        start = span[0] if span else 0
        count = span[1] if len(span) > 1 else None
        edits = self.edits + ((text, start, count),)
        return HStyle(self.ctx, self.doc, self.index, edits)


class HShape(HostObject):
    """A mask or shape path as a value, what `maskPath` reads and what
    `createPath()` builds."""

    js_type = "object"
    legacy_class = "Path Object"

    def text(self) -> str:
        return "[object Path Object]"

    def __init__(
        self,
        vertices: list,
        in_tangents: list,
        out_tangents: list,
        closed: bool,
        size: tuple[float, float] | None = None,
    ) -> None:
        self.vertices = [[float(c) for c in p] for p in vertices]
        zero = [[0.0, 0.0] for _ in self.vertices]
        self.in_tangents = [[float(c) for c in p] for p in in_tangents] or zero
        self.out_tangents = [[float(c) for c in p] for p in out_tangents] or zero
        self.closed = bool(closed)
        # The mask space size of the layer a mask path was read from.
        self.size = size
        # A stored path's float32 points, three per vertex (the vertex, its
        # out handle, the next vertex's in handle), behind the 16.16 values.
        self.handles = None

    @classmethod
    def from_shape(
        cls, shape: Shape, size: tuple[float, float] | None = None
    ) -> HShape:
        obj = cls(
            shape.vertices, shape.in_tangents, shape.out_tangents, shape.closed, size
        )
        if shape._given is None and not shape._is_roto_bezier():
            scale = shape._comp_size if shape._is_mask else None
            width, height = scale if scale is not None else (1.0, 1.0)
            box, points = shape._stored_geometry()
            obj.handles = to_absolute(box, points, (0.0, 0.0, width, height))
        return obj

    def recentred(self, size: tuple[float, float] | None) -> HShape:
        """This mask path on a layer of mask space `size`: AE keeps it at
        the same place from the layer centre (AE 2026, any anchor point).
        A stored path moves in float32 and reads back in 16.16."""
        if self.size is None or size is None:
            return self
        dx = (size[0] - self.size[0]) / 2.0
        dy = (size[1] - self.size[1]) / 2.0
        if self.handles is None:
            moved = [[x + dx, y + dy] for x, y in self.vertices]
            return HShape(moved, self.in_tangents, self.out_tangents, self.closed, size)
        pts = [
            [_fixed_point(_f4(x + dx)), _fixed_point(_f4(y + dy))]
            for x, y in self.handles
        ]
        n = len(pts)
        verts = pts[::3]
        outs = []
        ins = []
        for i, v in enumerate(verts):
            outs.append([pts[3 * i + 1][0] - v[0], pts[3 * i + 1][1] - v[1]])
            ins.append([pts[(3 * i - 1) % n][0] - v[0], pts[(3 * i - 1) % n][1] - v[1]])
        return HShape(verts, ins, outs, self.closed, size)

    def as_dict(self) -> dict:
        return {
            "shape": True,
            "closed": self.closed,
            "vertices": self.vertices,
            "inTangents": self.in_tangents,
            "outTangents": self.out_tangents,
        }

    def get(self, name: str) -> object:
        if name == "points":
            return HostFn(lambda t=MISSING: [list(p) for p in self.vertices])
        if name == "inTangents":
            return HostFn(lambda t=MISSING: [list(p) for p in self.in_tangents])
        if name == "outTangents":
            return HostFn(lambda t=MISSING: [list(p) for p in self.out_tangents])
        if name == "isClosed":
            return HostFn(lambda t=MISSING: self.closed)
        return MISSING


_ARRAY_PIECE = "array piece can’t expand to more than one value"


def _path_rows(ctx: EvalContext, v: object, word: str) -> list:
    """One array argument of `createPath`, each entry two numbers."""
    v = ops._unwrap(v)
    if not isinstance(v, list):
        raise _bad_method_args(
            ctx, f"createPath requires an array as the {word} parameter"
        )
    rows = []
    for i, entry in enumerate(v):
        entry = ops._unwrap(entry)
        if not isinstance(entry, list) or len(entry) != 2:
            raise _bad_argument(
                ctx, f"argument {i + 1} to createPath() must be 2 numbers"
            )
        row = []
        for c in entry:
            c = ops._unwrap(c)
            if isinstance(c, list) and len(c) > 1:
                raise ExprError(_ARRAY_PIECE)
            row.append(ops.arg_num(c, ctx.legacy, i + 1, "createPath"))
        rows.append(row)
    return rows


def _create_path(ctx: EvalContext, *args: object) -> HShape:
    """`createPath(points, inTangents, outTangents, closed)`, checked in
    AE's order. No argument at all gives a 100 px square, an omitted or
    empty tangent array zero tangents, an omitted `closed` true. An open
    path loses its first in tangent and last out tangent, and a closed
    one given no tangents drops a last point equal to its first (AE 2026,
    mask and shape paths alike)."""
    if not args:
        square = [[0.0, 0.0], [0.0, 100.0], [100.0, 100.0], [100.0, 0.0]]
        return HShape(square, [], [], True)
    pts = _path_rows(ctx, args[0], "first")
    vin = _path_rows(ctx, args[1], "second") if len(args) > 1 else []
    vout = _path_rows(ctx, args[2], "third") if len(args) > 2 else []
    closed = len(args) < 4 or ops.arg_flag(args[3], ctx.legacy, 4, "createPath")
    if not pts or (vin and len(vin) != len(pts)) or (vout and len(vout) != len(pts)):
        raise _bad_method_args(
            ctx,
            "createPath requires the points, inTangents, and outTangents to "
            "contain at least 1 point, and all be the same size",
        )
    if not closed:
        vin = vin or [[0.0, 0.0] for _ in pts]
        vout = vout or [[0.0, 0.0] for _ in pts]
        vin[0] = [0.0, 0.0]
        vout[-1] = [0.0, 0.0]
    elif not vin and not vout and pts[-1] == pts[0]:
        pts.pop()
    return HShape(pts, vin, vout, closed)


# ------------------------------------------------------------ path members
def _grid16(rows: list) -> list:
    """Coordinates on the 1/16 grid, half up, as `points()` and the
    tangent readers report them (AE 2026)."""
    return [[math.floor(c * 16.0 + 0.5) / 16.0 for c in p] for p in rows]


def _handles(shape: HShape) -> list:
    """Three absolute points per vertex, the vertex, its out handle and the
    next vertex's in handle."""
    v = shape.vertices
    n = len(v)
    out = []
    for i in range(n):
        j = (i + 1) % n
        out.append(v[i])
        out.append(
            [v[i][0] + shape.out_tangents[i][0], v[i][1] + shape.out_tangents[i][1]]
        )
        out.append(
            [v[j][0] + shape.in_tangents[j][0], v[j][1] + shape.in_tangents[j][1]]
        )
    return out


def _segments(points: list) -> list:
    """The four control points of every segment, the closing one last."""
    n = len(points)
    return [
        (points[i], points[i + 1], points[i + 2], points[(i + 3) % n])
        for i in range(0, n, 3)
    ]


def _bezier(seg: tuple, t: float) -> list:
    u = 1.0 - t
    a, b, c, d = u * u * u, 3.0 * u * u * t, 3.0 * u * t * t, t * t * t
    return [
        a * seg[0][k] + b * seg[1][k] + c * seg[2][k] + d * seg[3][k] for k in (0, 1)
    ]


def _bezier_slope(seg: tuple, t: float) -> list:
    u = 1.0 - t
    out = []
    for k in (0, 1):
        out.append(
            3.0 * u * u * (seg[1][k] - seg[0][k])
            + 6.0 * u * t * (seg[2][k] - seg[1][k])
            + 3.0 * t * t * (seg[3][k] - seg[2][k])
        )
    return out


def _chords(seg: tuple, samples: int) -> list:
    """Running chord length over `samples` points uniform in t."""
    sums = [0.0]
    prev = _bezier(seg, 0.0)
    for i in range(1, samples):
        pt = _bezier(seg, i / (samples - 1))
        sums.append(sums[-1] + math.hypot(pt[0] - prev[0], pt[1] - prev[1]))
        prev = pt
    return sums


def _path_at(segs: list, closed: bool, pct: float) -> tuple:
    """The segment and its parameter at `pct` of the path length. A segment
    measures 1024 chords, a point inside it is placed on 100 (AE 2026)."""
    if not segs:
        raise ExprError("the path has no points")
    count = len(segs) if closed else len(segs) - 1
    lengths = [_chords(segs[k], 1024)[-1] for k in range(count)]
    s = min(max(pct, 1e-12), 1.0) * sum(lengths)
    for k in range(count):
        if s < lengths[k]:
            table = _chords(segs[k], 100)
            i = 0
            while i < 98 and not s < table[i + 1]:
                i += 1
            if i == 98:
                return segs[k], 1.0
            return segs[k], (i + (s - table[i]) / (table[i + 1] - table[i])) / 99.0
        s -= lengths[k]
    # Past the end, an open path reads its closing segment at its start.
    return segs[-1], 1.0 if closed else 0.0


class HDict(HostObject):
    js_type = "object"

    def __init__(self, d: dict) -> None:
        self.d = d

    def get(self, name: str) -> object:
        return float(self.d[name]) if name in self.d else MISSING

    def text(self) -> str:
        return "[object Object]"


class HGroup(HostObject):
    def __init__(self, ctx: EvalContext, group: PropertyGroup) -> None:
        self.ctx = ctx
        self.group = group
        # Reached by `propertyGroup()` from one of its children.
        self.from_child = False

    @property
    def legacy_class(self) -> str:
        g = self.group
        if g.is_mask:
            return "Mask"
        if g.is_effect:
            return "Effect"
        return "Group"

    def get(self, name: str) -> object:
        g = self.group
        if name == "name":
            return g.name
        if name == "numProperties":
            # An effect also counts the unnamed parameter 0 it hides from
            # scripts (AE 2026, Point Control reports 3).
            return float(len(g.properties) + (1 if g.is_effect else 0))
        if name == "propertyIndex":
            # A layer-level group knows its index when reached from the
            # layer, not from a child (AE 2026).
            if isinstance(g.parent_property, Layer) and self.from_child:
                raise _bad_method_args(
                    self.ctx, "Layer-level property groups don't have enclosing groups"
                )
            idx = g.property_index
            return float(idx + 1) if idx is not None else MISSING
        if name == "propertyGroup":
            return HostFn(lambda n=ABSENT: _property_group(self.ctx, g, n))
        if name == "active":
            return bool(g.active)
        if name == "invert" and g.is_mask:
            return bool(g.inverted)
        if name == "param" and g.is_effect:
            return HostFn(self._param)
        if name in _TRANSFORM_ALIASES:
            try:
                return HProp(self.ctx, cast("Property", g[_TRANSFORM_ALIASES[name]]))
            except KeyError:
                pass
        try:
            child = g[name]
        except (KeyError, TypeError):
            child = find_child(g, name)
        if child is not None and child.match_name not in _UNNAMED:
            return wrap_named(self.ctx, child)
        if self.ctx.legacy and g.match_name in (
            "ADBE Mask Parade",
            "ADBE Root Vectors Group",
            "ADBE Effect Parade",
            "ADBE Text Animators",
        ):
            # `typeof` does not hide this one (AE 2026).
            raise _bad_method_args(
                self.ctx,
                f"can’t look for property by name in group ‘{g.name}’. You must use (index)",
            )
        return MISSING

    def text(self) -> str:
        return self.group.name

    def call(self, args: list) -> object:
        """A child by name, else by index, 0 being the layer (AE 2026)."""
        key = args[0] if args else MISSING
        if isinstance(key, str):
            try:
                return wrap(self.ctx, self.group[key])
            except (KeyError, IndexError):
                raise ExprError(
                    f"property or method named ‘{key}’ in Class ‘Group’ {_NOT_FOUND}"
                ) from None
        i = _group_index(self.ctx, key)
        if i == 0:
            return HLayer(self.ctx, self.group._containing_layer)
        children = self.group.properties
        if not 1 <= i <= len(children):
            raise _bad_argument(self.ctx, "index out of range")
        return wrap(self.ctx, children[i - 1])

    def _param(self, key: object = ABSENT) -> object:
        """An effect parameter by display name or 1-based index. A group in
        that slot, or the name `""`, is an unusable parameter."""
        unusable = ExprError("can’t use this param type")
        children = self.group.properties
        if isinstance(key, str):
            if key == "":
                raise unusable
            for child in children:
                if child.name == key:
                    break
            else:
                raise ExprError(f"param named ‘{key}’ {_NOT_FOUND}")
        else:
            i = _index_arg(self.ctx, key, 1, "unsigned int")
            if not 1 <= i <= len(children):
                raise _bad_argument(self.ctx, "param() index out of range")
            child = children[i - 1]
        if isinstance(child, PropertyGroup):
            raise unusable
        return wrap(self.ctx, child)


# Loops on a mask path are an error (AE 2026, every loop type).
_PATH_MATCH_NAMES = frozenset({"ADBE Mask Shape"})


def _half_up(x: Fraction) -> int:
    return math.floor(x + Fraction(1, 2))


def _comp_ticks(layer: Layer, u: int, base: int) -> Fraction:
    """Comp time of layer tick `u`, in ticks of `base`, exact."""
    ldta = layer._ldta
    factor = Fraction(1)
    if ldta.stretch_dividend and ldta.stretch_divisor:
        factor = Fraction(ldta.stretch_dividend, ldta.stretch_divisor)
    origin = Fraction(ldta.start_time_dividend, ldta.start_time_divisor)
    if factor < 0:
        origin += factor / 3000
    return (Fraction(u, base) * factor + origin) * base


def _loop_value(
    kind: str,
    loop_in: bool,
    lo: int,
    hi: int,
    cycles: int,
    phase: int,
    at: Callable[[int], Any],
) -> object:
    """cycle, pingpong or offset over the segment `[lo, hi]` of whole ticks."""
    if kind == "cycle":
        return at(hi - phase if loop_in else lo + phase)
    if kind == "pingpong":
        even = cycles % 2 == 0
        if loop_in:
            return at(lo + phase if even else hi - phase)
        return at(hi - phase if even else lo + phase)
    if kind == "offset":
        base = at(hi - phase if loop_in else lo + phase)
        v_lo = at(lo)
        v_hi = at(hi)
        k = cycles + 1
        sign = -k if loop_in else k
        if isinstance(base, list):
            return [b + (y - x) * sign for b, x, y in zip(base, v_lo, v_hi)]
        return base + (v_hi - v_lo) * sign
    raise ExprError(f"unknown loop type {kind!r}")


def _short_loop(
    kind: str, loop_in: bool, edge: int, tu: int, ts: float, at: Callable[[int], Any]
) -> object:
    """A loop over 0.001 s next to the edge key, for a number of keyframes
    below 1 that is not 0 or a duration below 0.001 s. AE counts this one in
    seconds of layer time and snaps the sampled time half up to a tick
    (AE 2026)."""
    span = 0.001
    e = edge / ts
    t = tu / ts
    lo, hi = (e, e + span) if loop_in else (e - span, e)
    count = 0
    if kind == "pingpong":
        if loop_in:
            r = math.fmod(lo - t, span + span)
            sample = hi - (r - span) if span <= r else r + lo
        else:
            r = math.fmod(t - hi, span + span)
            sample = (r - span) + lo if span <= r else hi - r
    elif loop_in:
        q = math.floor((hi - t) / span)
        sample = hi - ((hi - t) - q * span)
        count = -q
    else:
        q = math.floor((t - lo) / span)
        sample = ((t - lo) - q * span) + lo
        count = q

    def at_seconds(x: float) -> Any:
        return at(ae_time.snap_tick(x, ts))

    value = at_seconds(sample)
    if kind != "offset":
        return value
    v_lo = at_seconds(lo)
    v_hi = at_seconds(hi)
    if isinstance(value, list):
        return [v + (y - x) * count for v, x, y in zip(value, v_lo, v_hi)]
    return value + (v_hi - v_lo) * count


_MARKER_FIELDS = {
    "comment": "comment",
    "duration": "duration",
    "chapter": "chapter",
    "url": "url",
    "frameTarget": "frame_target",
    "cuePointName": "cue_point_name",
    "protectedRegion": "protected_region",
    "eventCuePoint": "event_cue_point",
}


class HParams(HostObject):
    """A marker's cue point parameters, an object of strings. The legacy
    engine refuses a key it does not hold."""

    js_type = "object"

    def __init__(self, ctx: EvalContext, params: dict) -> None:
        self.ctx = ctx
        self.params = params

    def text(self) -> str:
        return "[object Object]"

    def get(self, name: str) -> object:
        if name in self.params:
            return self.params[name]
        return MISSING


class HKey(HostObject):
    js_type = "object"

    def __init__(self, ctx: EvalContext, prop: Property, index: int) -> None:
        self.ctx = ctx
        self.prop = prop
        self.index = index  # 1-based

    @property
    def legacy_class(self) -> str:
        return "MarkerKey" if self.prop.property_value_type == PVT.MARKER else "Key"

    def text(self) -> str:
        return "[object Object]"

    def get(self, name: str) -> object:
        kf = self.prop.keyframes[self.index - 1]
        if name == "time":
            return float(kf.time)
        if name == "index":
            return float(self.index)
        if self.prop.property_value_type == PVT.MARKER:
            if name == "parameters":
                return HParams(self.ctx, cast("MarkerValue", kf.value).params)
            field = _MARKER_FIELDS.get(name)
            return plain(getattr(kf.value, field)) if field is not None else MISSING
        value = plain(kf.value)
        if self.prop.property_value_type == PVT.TEXT_DOCUMENT:
            value = cast("TextDocument", value).text
        elif isinstance(value, list):
            # A 2-D layer's key has two components, like the value.
            value = value[: live_dims(self.prop, value)]
        value = nice_forward(self.prop, value)
        if name == "value":
            return value
        if name.isdigit() and isinstance(value, list) and int(name) < len(value):
            return value[int(name)]
        return MISSING


class HProp(HostObject):
    # The stream path of a separated dimension reached by name, else unset.
    index_stream: list

    def __init__(self, ctx: EvalContext, prop: Property) -> None:
        self.ctx = ctx
        self.prop = prop

    @property
    def legacy_class(self) -> str:
        value_type = self.prop.property_value_type
        if value_type == PVT.TEXT_DOCUMENT:
            return "TextProperty"
        if value_type == PVT.SHAPE:
            return "PathProperty"
        if value_type == PVT.MARKER:
            return "MarkerProperty"
        return "Property"

    def text(self) -> str:
        return "[object Object]"

    # value protocol
    def expr_value(self) -> object:
        return self.value_at(self.ctx.time)

    def value_at(self, t: float) -> object:
        # A marker property has no value (AE 2026).
        if self.prop.property_value_type == PVT.MARKER:
            return MISSING
        return self.ctx.prop_value_at(
            self.prop, t, allow_expression=self.prop is not self.ctx.prop
        )

    def get(self, name: str) -> object:
        p = self.prop
        if name == "value":
            return self.value_at(self.ctx.time)
        if name == "valueAtTime":
            return HostFn(
                lambda t=ABSENT: self.value_at(self._time_arg(t, 1, "valueAtTime"))
            )
        if name == "numKeys":
            return float(len(p.keyframes))
        if name == "key":
            return HostFn(self._key)
        if name == "nearestKey":
            return HostFn(self._nearest_key)
        if name in ("nextKey", "previousKey") and not self.ctx.legacy:
            return HostFn(lambda t=ABSENT: self._adjacent_key(name, t))
        if name == "active":
            return bool(p.active)
        if name == "enabled":
            return bool(p.enabled)
        if name == "name":
            return p.name
        if name == "propertyIndex":
            idx = p.property_index
            return float(idx + 1) if idx is not None else MISSING
        if name == "propertyGroup":
            return HostFn(lambda n=ABSENT: _property_group(self.ctx, p, n))
        if p.property_value_type == PVT.TEXT_DOCUMENT and name in (
            "wiggle",
            "temporalWiggle",
            "smooth",
            "loopIn",
            "loopOut",
            "loopInDuration",
            "loopOutDuration",
            "velocity",
            "speed",
            "velocityAtTime",
            "speedAtTime",
        ):
            # A text property has no noise, loop or rate members (AE 2026).
            return MISSING
        if name == "wiggle":
            return HostFn(self._wiggle)
        if name == "temporalWiggle":
            return HostFn(self._temporal_wiggle)
        if name == "smooth":
            return HostFn(self._smooth)
        if name in ("loopIn", "loopOut", "loopInDuration", "loopOutDuration"):
            return HostFn(
                lambda kind=ABSENT, n=ABSENT: self._loop(
                    name.startswith("loopIn"), kind, n, name
                )
            )
        if name == "velocityAtTime":
            return HostFn(
                lambda t=ABSENT: self._velocity(self._time_arg(t, 1, "velocityAtTime"))
            )
        if name == "speedAtTime":
            return HostFn(
                lambda t=ABSENT: self._speed(self._time_arg(t, 1, "speedAtTime"))
            )
        if name == "velocity":
            return self._velocity(self.ctx.time)
        if name == "speed":
            return self._speed(self.ctx.time)
        if name.isdigit():
            v = self.value_at(self.ctx.time)
            i = int(name)
            if isinstance(v, list) and i < len(v):
                return v[i]
            return MISSING
        if p.property_value_type == PVT.TEXT_DOCUMENT and name in _TEXT_MEMBERS:
            return self._text_member(name)
        if name in ("items", "text", "textAtTime"):
            return self._menu_member(name)
        if name in ("points", "inTangents", "outTangents", "isClosed"):
            # A path property answers for its value, at a time if given,
            # its coordinates on the 1/16 grid.
            def member(t: object = ABSENT) -> object:
                at = self.ctx.time if t is ABSENT else self._time_arg(t, 1, name)
                shape = self.value_at(at)
                if not isinstance(shape, HShape):
                    raise ExprError(f"{p.name} is not a path property")
                if name == "isClosed":
                    return shape.closed
                return _grid16(cast("list", cast("HostFn", shape.get(name)).fn()))

            return HostFn(member)
        if p.property_value_type == PVT.SHAPE:
            if name in ("pointOnPath", "tangentOnPath", "normalOnPath"):
                return HostFn(lambda pct=ABSENT, t=ABSENT: self._on_path(name, pct, t))
            if name == "createPath":
                return HostFn(lambda *args: _create_path(self.ctx, *args))
        return MISSING

    def _text_member(self, name: str) -> object:
        """A Source Text member, JavaScript engine only (AE 2026)."""
        if self.ctx.legacy:
            return MISSING
        if name == "createStyle":
            return HostFn(lambda *args: HStyle(self.ctx, None))
        if name == "getStyleAt":
            return HostFn(self._style_at)
        doc = cast("TextDocument", self.prop.value_at_time(self.ctx.time))
        if name == "style":
            return HStyle(self.ctx, doc)
        if name == "isPointText":
            return doc.point_text
        if name == "isParagraphText":
            return doc.box_text
        horizontal = doc.line_orientation == LineOrientation.HORIZONTAL
        return horizontal if name == "isHorizontalText" else not horizontal

    def _style_at(self, i: object = ABSENT, t: object = ABSENT) -> HStyle:
        """The style of character `i` at time `t`, the index truncated to
        int32 and held to the text (AE 2026)."""
        index = ae_time.int32(ops.arg_num(i, self.ctx.legacy, 1, "getStyleAt"))
        tt = self.ctx.time if t is ABSENT else self._time_arg(t, 2, "getStyleAt")
        doc = cast("TextDocument", self.prop.value_at_time(tt))
        index = max(0, min(index, len(doc.text) - 1))
        return HStyle(self.ctx, doc, index)

    def _menu_member(self, name: str) -> object:
        """A Dropdown Menu's items and the item it shows, JavaScript engine
        only. Any other property refuses them (AE 2026)."""
        if self.ctx.legacy:
            return MISSING
        items = self.prop.property_parameters
        if not items:
            what = "items" if name == "items" else "text and textAtTime()"
            refused = ExprError(
                f"{what} can only be used with dropdown menu properties"
            )
            if name != "textAtTime":
                raise refused

            def refuse(*args: object) -> object:
                raise refused

            return HostFn(refuse)
        if name == "items":
            return list(items)

        def text_at(t: float) -> object:
            i = int(cast("float", self.value_at(t))) - 1
            return items[i] if 0 <= i < len(items) else MISSING

        if name == "text":
            return text_at(self.ctx.time)
        return HostFn(lambda t=ABSENT: text_at(self._time_arg(t, 1, "textAtTime")))

    def _on_path(self, fn: str, pct: object, t: object) -> list:
        """A point, unit tangent or normal at `pct` of the path length,
        half way and the current time by default. The normal is the
        tangent turned by +90 degrees (AE 2026)."""
        legacy = self.ctx.legacy
        p = 0.5 if pct is ABSENT else ops.arg_num(pct, legacy, 1, fn)
        at = self.ctx.time if t is ABSENT else self._time_arg(t, 2, fn)
        # A stored path is walked in its float32 points, not the 16.16
        # values `value` reports (AE 2026).
        shape = cast("HShape", self.value_at(at))
        points = shape.handles if shape.handles is not None else _handles(shape)
        seg, u = _path_at(_segments(points), shape.closed, p)
        if fn == "pointOnPath":
            return _bezier(seg, u)
        d = _bezier_slope(seg, u)
        if d[0] == 0.0 and d[1] == 0.0:
            # A zero handle at an end, the direction the curve leaves or
            # reaches that end from the next control point that differs.
            if u < 1.0:
                pairs = ((0, 1), (0, 2), (0, 3))
            else:
                pairs = ((2, 3), (1, 3), (0, 3))
            for a, b in pairs:
                d = [seg[b][0] - seg[a][0], seg[b][1] - seg[a][1]]
                if d[0] != 0.0 or d[1] != 0.0:
                    break
        # A slope of 1.2e-7 comes back as it is, one of 4e-5 is a unit vector.
        n = math.hypot(d[0], d[1])
        if n > 1e-6:
            d = [d[0] / n, d[1] / n]
        if fn == "normalOnPath":
            return [-d[1], d[0]]
        return d

    def _time_arg(self, t: object, position: int, fn: str) -> float:
        """A checked time argument, held to the range AE reads."""
        return _held_time(ops.arg_num(t, self.ctx.legacy, position, fn))

    def _snapped_time_arg(self, t: object, position: int, fn: str) -> float:
        """`_time_arg` snapped to a comp tick, the evaluation time when
        absent."""
        if t is ABSENT:
            return self.ctx.time
        return snap_round(self._time_arg(t, position, fn), self.ctx.tb)

    def _key(self, i: object = ABSENT) -> object:
        kfs = self.prop.keyframes
        if self.prop.property_value_type == PVT.MARKER and isinstance(i, str):
            # A marker is also addressed by its comment.
            for n, kf in enumerate(kfs):
                if cast("MarkerValue", kf.value).comment == i:
                    return HKey(self.ctx, self.prop, n + 1)
            raise _bad_method_args(self.ctx, f"No marker named '{i}'")
        idx = ae_time.int32(ops.arg_num(i, self.ctx.legacy, 1, "key"))
        if not 1 <= idx <= len(kfs):
            raise _bad_method_args(
                self.ctx, f"This property has no keyframe number {idx}"
            )
        return HKey(self.ctx, self.prop, idx)

    def _nearest_key(self, t: object = ABSENT) -> object:
        tt = self._time_arg(t, 1, "nearestKey")
        kfs = self.prop.keyframes
        if not kfs:
            raise ExprError("no keyframes")
        best = min(range(len(kfs)), key=lambda i: (abs(kfs[i].time - tt), i))
        return HKey(self.ctx, self.prop, best + 1)

    def _adjacent_key(self, fn: str, t: object = ABSENT) -> object:
        """The first key after `t`, else the last key, or the last key at or
        before `t`, else the first key (AE 2026, JavaScript engine only)."""
        tt = self._time_arg(t, 1, fn)
        kfs = self.prop.keyframes
        if not kfs:
            raise ExprError("no keyframes")
        if fn == "nextKey":
            index = len(kfs)
            for i, kf in enumerate(kfs):
                if kf.time > tt:
                    index = i + 1
                    break
        else:
            index = 1
            for i, kf in enumerate(kfs):
                if kf.time <= tt:
                    index = i + 1
        return HKey(self.ctx, self.prop, index)

    def _sid(self) -> int:
        stream = getattr(self, "index_stream", None) or stream_components(self.prop)
        return core.stream_id(stream) & 0xFFFFFFFF

    def _noise_args(
        self, fn: str, freq: object, amp: object, octaves: object, amp_mult: object
    ) -> tuple[float, float, float, float]:
        """wiggle and temporalWiggle check every argument, defaults kept for
        the absent ones only."""
        legacy = self.ctx.legacy
        f = ops.arg_num(freq, legacy, 1, fn)
        a = ops.arg_num(amp, legacy, 2, fn)
        octs = 1.0 if octaves is ABSENT else ops.arg_num(octaves, legacy, 3, fn)
        mult = 0.5 if amp_mult is ABSENT else ops.arg_num(amp_mult, legacy, 4, fn)
        return f, a, octs, mult

    def _wiggle(
        self,
        freq: object = ABSENT,
        amp: object = ABSENT,
        octaves: object = ABSENT,
        amp_mult: object = ABSENT,
        t: object = ABSENT,
    ) -> object:
        ctx = self.ctx
        f, a, octs, mult = self._noise_args("wiggle", freq, amp, octaves, amp_mult)
        tt = self._snapped_time_arg(t, 5, "wiggle")
        value = ctx.prop_value_at(self.prop, tt, allow_expression=False)
        vec = value if isinstance(value, list) else [value]
        dims = live_dims(self.prop, vec)
        out = core.wiggle(
            f, a, octs, mult, tt, vec[:dims], self._sid(), ctx.wiggle_seed()
        )
        if isinstance(value, list):
            return out + vec[dims:]
        return out[0]

    def _temporal_wiggle(
        self,
        freq: object = ABSENT,
        amp: object = ABSENT,
        octaves: object = ABSENT,
        amp_mult: object = ABSENT,
        t: object = ABSENT,
    ) -> object:
        """Samples the property at a noise-shifted time. The noise depends on
        the property's own layer, not on the expression's (AE 2026)."""
        ctx = self.ctx
        f, a, octs, mult = self._noise_args(
            "temporalWiggle", freq, amp, octaves, amp_mult
        )
        tt = self._snapped_time_arg(t, 5, "temporalWiggle")
        octs = min(10.0, octs)
        x = (float(self._sid()) + 0.17312) * f
        y = (tt + 0.761234) * f
        z = float(self.prop._containing_layer.index) * 0.37262
        o = 0
        while float(o) < octs:
            tt = tt + a * core.noise3(x, y, z)
            a = a * mult
            x = 2.0 * x
            y = 2.0 * y
            o += 1
        return ctx.prop_value_at(
            self.prop, snap_round(_held_time(tt), ctx.tb), allow_expression=False
        )

    def _smooth(
        self, width: object = ABSENT, samples: object = ABSENT, t: object = ABSENT
    ) -> object:
        """Average of `samples` values spread evenly over `width` seconds
        around `t`, each snapped to a tick (measured on AE 2026)."""
        ctx = self.ctx
        legacy = ctx.legacy
        w = 0.2 if width is ABSENT else ops.arg_num(width, legacy, 1, "smooth")
        if not 0.0 < w < 1000.0:
            raise _bad_method_args(
                ctx, "width argument to smooth must be between 0 and 1000 exclusive"
            )
        n = 5 if samples is ABSENT else int(ops.arg_num(samples, legacy, 2, "smooth"))
        if not 1 <= n <= 100:
            raise _bad_method_args(
                ctx,
                "numSamples argument to smooth must be between 1 and 100 inclusive",
            )
        tt = self._snapped_time_arg(t, 3, "smooth")
        half = w * 0.5
        acc = None
        for i in range(n):
            f = 0.0 if n == 1 else (i / (n - 1)) * 2.0 - 1.0
            v = ctx.prop_value_at(
                self.prop, snap_round(half * f + tt, ctx.tb), allow_expression=False
            )
            vv = v if isinstance(v, list) else [v]
            if acc is None:
                acc = [0.0] * len(vv)
            acc = [x / n + y for x, y in zip(vv, acc)]
        v0 = ctx.prop_value_at(self.prop, tt, allow_expression=False)
        return acc if isinstance(v0, list) else cast("list", acc)[0]

    def _loop_type(self, kind: object, fn: str) -> str:
        """Only a string names a loop type, in any case (AE 2026)."""
        if kind is ABSENT:
            return "cycle"
        if not isinstance(kind, str):
            raise _bad_argument(
                self.ctx, f"argument 1 to {fn} must be a String or Number"
            )
        if kind.lower() not in ("cycle", "pingpong", "offset", "continue"):
            raise _bad_argument(
                self.ctx, f"{kind} is not a legal value for argument 1 to {fn}"
            )
        return kind.lower()

    def _loop(self, loop_in: bool, kind: object, count: object, fn: str) -> object:
        """`count` is the number of keyframes, or the duration of the
        Duration loops."""
        kind = self._loop_type(kind, fn)
        duration = fn.endswith("Duration")
        if duration and kind == "continue":
            raise ExprError('the duration loops have no "continue" type')
        kfs = self.prop.keyframes
        t = self.ctx.time
        if not kfs:
            raise ExprError("This property has no keyframes")
        if self.prop.match_name in _PATH_MATCH_NAMES:
            # AE 2026 refuses every loop type on a path.
            raise ExprError("loops are not supported on a path")
        c = 0.0 if count is ABSENT else ops.arg_num(count, self.ctx.legacy, 2, fn)
        if kind == "continue" and count is not ABSENT:
            raise ExprError(
                f'when argument 1 to {fn} is "CONTINUE", no second argument is allowed'
            )
        # Exactly 0 loops every key, a count truncated to 0 or less none.
        n = len(kfs) if c == 0 else int(c)
        if len(kfs) < 2:
            return self.value_at(t)
        tu, ts = ae_keys.tick(self.prop, t)
        first = kfs[0].time_units
        last = kfs[-1].time_units
        if loop_in and tu >= first or not loop_in and tu <= last:
            return self.value_at(t)

        def at(u: int) -> object:
            return self.ctx.pre_value_at_tick(self.prop, u, ts)

        if duration:
            if c != 0 and abs(c) < 0.001 and self.prop._time_stretch >= 0:
                return _short_loop(
                    kind, loop_in, first if loop_in else last, tu, ts, at
                )
            return self._loop_duration(loop_in, kind, c, tu, ts, at)
        # Without a duration AE loops in whole ticks of the layer, the phase
        # by integer division (AE 2026 and 15.1, layers from -100 to 200 %).
        if 0 < n < len(kfs):
            span = (
                (kfs[n].time_units - first)
                if loop_in
                else (last - kfs[-1 - n].time_units)
            )
        elif n <= 0:
            return _short_loop(kind, loop_in, first if loop_in else last, tu, ts, at)
        else:
            span = last - first
        if span <= 0:
            return self.value_at(t)
        if loop_in:
            lo, hi, delta = first, first + span, first - tu
        else:
            lo, hi, delta = last - span, last, tu - last
        if kind == "continue":
            # The edge value plus the velocity 0.001 s inside the keys times
            # the distance from the edge, both in layer time.
            edge = first if loop_in else last
            if self.prop is self.ctx.prop:
                # 0.001 s of layer ticks inside the edge key, whatever the
                # stretch (AE 2026: 25 ticks at 24576, 49 at 49152).
                k = ae_time.snap_tick(0.001, ts)
                vel = self.ctx.velocity_at_tick(
                    self.prop, edge + k if loop_in else edge - k, ts
                )
            else:
                edge_t = kfs[0].time if loop_in else kfs[-1].time
                step = (0.001 if loop_in else -0.001) * self.prop._time_stretch
                vel, _ = self.ctx.velocity(self.prop, edge_t + step)
            v_edge = at(edge)
            # A difference of two times, as AE computes it, not of ticks.
            dt = tu / ts - edge / ts
            if isinstance(v_edge, list):
                return [v + vv * dt for v, vv in zip(v_edge, vel)]
            return v_edge + vel[0] * dt
        return _loop_value(kind, loop_in, lo, hi, *divmod(delta, span), at)

    def _loop_duration(
        self,
        loop_in: bool,
        kind: str,
        seconds: float,
        tu: int,
        ts: float,
        at: Callable[[int], object],
    ) -> object:
        """A Duration loop. AE takes the duration in comp seconds and loops
        in whole comp ticks at the layer timebase, each mapped to the layer
        through its time mapping. A time-reversed layer or a negative
        duration holds the edge key.
        A duration of 0 reaches back to the layer's in point (loopOut) or
        forward to its out point (loopIn)."""
        kfs = self.prop.keyframes
        layer = self.prop._containing_layer
        edge_u = kfs[0].time_units if loop_in else kfs[-1].time_units
        if self.prop._time_stretch < 0 or seconds < 0:
            return at(edge_u)
        base = int(ts)
        edge = _half_up(_comp_ticks(layer, edge_u, base))
        now = _half_up(_comp_ticks(layer, tu, base))
        if seconds > 0:
            span = ae_time.snap_tick(seconds, base)
        elif loop_in:
            span = _half_up(Fraction(layer.out_point) * base) - edge
        else:
            span = edge - _half_up(Fraction(layer.in_point) * base)
        if span <= 0:
            return at(edge_u)
        if loop_in:
            lo, hi, delta = edge, edge + span, edge - now
        else:
            lo, hi, delta = edge - span, edge, now - edge

        def at_comp(c: int) -> object:
            return at(_half_up(layer._exact_layer_time(Fraction(c, base)) * base))

        return _loop_value(kind, loop_in, lo, hi, *divmod(delta, span), at_comp)

    def _velocity(self, t: float) -> object:
        if self.prop.match_name == "ADBE Orientation":
            raise ExprError("velocity is not supported for the orientation property")
        if self.prop._color:
            raise ExprError("velocity is not supported for color properties")
        vel, _ = self.ctx.velocity(self.prop, t)
        v = self.value_at(t)
        return vel if isinstance(v, list) else vel[0]

    def _eased_speed(self, t: float) -> float:
        """Orientation and colour speed, the slope of the segment's normalised
        ease curve, times the colour distance per second for a colour. A key
        reads its outgoing segment, the last key its incoming one. Outside
        the keys and on a hold it is 0 (AE 2026)."""
        kfs = self.prop.keyframes
        if len(kfs) < 2:
            return 0.0
        tu, ts = ae_keys.tick(self.prop, t)
        if not kfs[0].time_units <= tu <= kfs[-1].time_units:
            return 0.0
        i = ae_keys.segment_start(kfs, tu)
        k0, k1 = kfs[i], kfs[i + 1]
        out_type = k0.out_interpolation_type
        in_type = k1.in_interpolation_type
        if KIT.HOLD in (out_type, in_type):
            return 0.0
        span = k1.time_units - k0.time_units
        if self.prop._color:
            # The handles py_aep evaluates a colour segment with.
            seconds = span / ts
            dist = color_distance(
                cast("list[float]", k0._stored_value),
                cast("list[float]", k1._stored_value),
            )
            rate = dist / seconds
            if out_type == KIT.LINEAR:
                cx1 = cy1 = _DEFAULT_INFLUENCE / 100.0
            else:
                ease = k0.out_temporal_ease[0]
                cx1 = ease.influence / 100.0
                cy1 = ease.speed * cx1 * seconds / dist if dist else cx1
            if in_type == KIT.LINEAR:
                cx2 = cy2 = 1.0 - _DEFAULT_INFLUENCE / 100.0
            else:
                ease = k1.in_temporal_ease[0]
                reach = ease.influence / 100.0
                cx2 = 1.0 - reach
                cy2 = 1.0 - ease.speed * reach * seconds / dist if dist else cx2
        else:
            out_ease = k0.out_temporal_ease
            in_ease = k1.in_temporal_ease
            easing = _progress_easing(
                out_ease[0] if out_ease else None,
                in_ease[0] if in_ease else None,
                out_linear=out_type == KIT.LINEAR,
                in_linear=in_type == KIT.LINEAR,
            )
            if easing is None:
                return 1.0
            rate = 1.0
            cx1, cy1 = easing._cx1, easing._cy1
            cx2, cy2 = easing._cx2, easing._cy2
        curve = [(0.0, 0.0), (cx1, cy1), (cx2, cy2), (1.0, 1.0)]
        return rate * ae_keys._deriv_from_x(curve, (tu - k0.time_units) / span)

    def _speed(self, t: float) -> object:
        """A motion path's speed is its rate along the path. A scalar
        stream reports its velocity, sign included. Any other vector is an
        error (AE 2026)."""
        if self.prop.match_name == "ADBE Orientation" or self.prop._color:
            return self._eased_speed(t)
        vel, speed = self.ctx.velocity(self.prop, t)
        v = self.value_at(t)
        if not isinstance(v, list):
            return vel[0]
        if not self.prop._has_motion_path:
            raise ExprError(
                "speed is not supported for non-spatial, multi-dimensional properties"
            )
        if speed is None:
            speed = math.sqrt(sum(x * x for x in vel))
        return speed
