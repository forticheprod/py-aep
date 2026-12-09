"""`tdb4` fields AE writes for a stored effect parameter."""

from __future__ import annotations

from py_aep.enums import PropertyControlType

_STATIC: dict[str, int] = {
    "_spatial_static_flags": 1,
    "_pad2a": 0,
    "_value_hint_type": 0,
    "_value_hint_flag": 0,
    "_cvot_flags": 0,
    "_no_value_flags": 0,
    "_type_flags": 0,
    "_property_category": 0,
    "_reserved_48": 0,
    "_spatial_marker": 0,
}
_NUMERIC: dict[str, int] = {
    **_STATIC,
    "_value_hint_type": 0xFFFF,
    "_value_hint_flag": 0xFF,
    "_cvot_flags": 0xFF,
}

#: The `tdb4` fields After Effects writes for an effect parameter that stores
#: a static value, by control type. Each control type writes one set, across
#: every parameter stored in the AE 2025 and 2026 sample projects and the
#: built-in effect templates, and AE 2026 writes the same when a script sets
#: or keys a parameter of each type. A keyed parameter keeps the set, with the
#: static bit and the spatial marker cleared.
#:
#: Bit 1 of `_spatial_static_flags` is load-bearing. Without it AE ignores the
#: stored value and falls back to the `parT` default, bisected one bit at a
#: time against AE 2026. Bit 0 is `static`, bit 3 `is_spatial`.
EFFECT_PARAM_TDB4: dict[PropertyControlType, dict[str, int]] = {
    PropertyControlType.LAYER: {
        **_STATIC,
        "_value_hint_type": 1,
        "_type_flags": 4,
        "_property_category": 4,
        "_reserved_48": 0x80000000,
    },
    PropertyControlType.INTEGER: {
        **_NUMERIC,
        "_type_flags": 4,
        "_property_category": 4,
    },
    PropertyControlType.SCALAR: {
        **_NUMERIC,
        "_type_flags": 4,
        "_property_category": 6,
    },
    PropertyControlType.ANGLE: {
        **_NUMERIC,
        "_type_flags": 4,
        "_property_category": 6,
    },
    PropertyControlType.BOOLEAN: {
        **_STATIC,
        "_value_hint_type": 1,
        "_cvot_flags": 4,
        "_type_flags": 4,
        "_property_category": 4,
    },
    PropertyControlType.COLOR: {
        **_NUMERIC,
        "_spatial_static_flags": 7,
        "_pad2a": 1,
        "_value_hint_type": 2,
        "_type_flags": 1,
        "_property_category": 1,
        "_spatial_marker": 1,
    },
    PropertyControlType.TWO_D: {
        **_NUMERIC,
        "_spatial_static_flags": 15,
        "_pad2a": 3,
        "_type_flags": 4,
        "_property_category": 6,
        "_spatial_marker": 1,
    },
    PropertyControlType.ENUM: {
        **_STATIC,
        "_value_hint_type": 1,
        "_cvot_flags": 4,
        "_type_flags": 4,
        "_property_category": 4,
    },
    PropertyControlType.SLIDER: {
        **_NUMERIC,
        "_type_flags": 8,
        "_property_category": 9,
    },
    PropertyControlType.CURVE: {
        **_STATIC,
        "_spatial_static_flags": 7,
        "_pad2a": 1,
        "_value_hint_type": 6,
        "_cvot_flags": 7,
        "_no_value_flags": 1,
        "_type_flags": 8,
        "_spatial_marker": 1,
    },
    PropertyControlType.MASK: {
        **_STATIC,
        "_value_hint_type": 1,
        "_type_flags": 4,
        "_property_category": 4,
        "_reserved_48": 0x80000000,
    },
    PropertyControlType.THREE_D: {
        **_NUMERIC,
        "_spatial_static_flags": 15,
        "_pad2a": 3,
        "_type_flags": 8,
        "_property_category": 9,
        "_spatial_marker": 1,
    },
}

_PAINT_SLIDER: dict[str, int] = {
    **_NUMERIC,
    "_type_flags": 4,
    "_property_category": 8,
}
_PAINT_ANGLE: dict[str, int] = {
    **_NUMERIC,
    "_value_hint_type": 2,
    "_type_flags": 8,
    "_property_category": 9,
}
_PAINT_POINT: dict[str, int] = {
    **_NUMERIC,
    "_spatial_static_flags": 15,
    "_pad2a": 3,
    "_type_flags": 8,
    "_property_category": 9,
    "_spatial_marker": 1,
}
_PAINT_POPUP: dict[str, int] = {
    **_STATIC,
    "_value_hint_type": 2,
    "_type_flags": 4,
    "_property_category": 4,
}

#: The `tdb4` fields After Effects writes for a paint stroke's stream that
#: stores a static value. Each stream writes one set, when AE 2026 sets it
#: from a script and in every drawn stroke of the sample projects that stores
#: it, saved by AE 15.1 to 2026. A keyed stream keeps the set, with the static
#: bit and the spatial marker cleared.
#:
#: AE 2026 regenerates `_value_hint_type`, `_type_flags` and
#: `_property_category` when it saves a project and keeps the other fields as
#: the file had them. With the fields of a stream never stored, AE ignores the
#: static value of Color, Anchor Point, Position and Clone Position. No sample
#: stores Clone Time and AE lets no script set it, so it takes the set of
#: Clone Time Shift, whose three regenerated fields AE gives it too.
PAINT_STREAM_TDB4: dict[str, dict[str, int]] = {
    **dict.fromkeys(
        (
            "ADBE Paint Begin",
            "ADBE Paint End",
            "ADBE Paint Diameter",
            "ADBE Paint Hardness",
            "ADBE Paint Roundness",
            "ADBE Paint Tip Spacing",
            "ADBE Paint Opacity",
            "ADBE Paint Flow",
            "ADBE Paint Clone Time",
            "ADBE Paint Clone Time Shift",
        ),
        _PAINT_SLIDER,
    ),
    "ADBE Paint Angle": _PAINT_ANGLE,
    "ADBE Paint Rotation": _PAINT_ANGLE,
    "ADBE Paint Scale": {**_NUMERIC, "_type_flags": 8, "_property_category": 9},
    "ADBE Paint Color": {
        **_NUMERIC,
        "_spatial_static_flags": 7,
        "_value_hint_type": 2,
        "_type_flags": 1,
        "_property_category": 1,
        "_spatial_marker": 1,
    },
    "ADBE Paint Anchor Point": _PAINT_POINT,
    "ADBE Paint Position": _PAINT_POINT,
    "ADBE Paint Clone Position": _PAINT_POINT,
    "ADBE Paint Transfer Mode": _PAINT_POPUP,
    "ADBE Paint Target Channels": _PAINT_POPUP,
    "ADBE Paint Clone Source Type": _PAINT_POPUP,
    "ADBE Paint Duration": {
        **_STATIC,
        "_value_hint_type": 0xFFFF,
        "_type_flags": 8,
        "_property_category": 9,
    },
}

#: Paint stroke streams After Effects stores hidden where py_aep can add them.
#: AE 2026 stores Transfer Mode and Duration hidden when a script sets them,
#: and still sets them. It refuses a script write on the clone streams of a
#: stroke that does not clone, and on Clone Time everywhere. Every drawn clone
#: stroke of the sample projects stores the other three.
#:
#: AE reads the flag. A stream stored hidden refuses a script write and an
#: expression, one stored shown takes both.
PAINT_HIDDEN_STREAMS: frozenset[str] = frozenset(
    {
        "ADBE Paint Transfer Mode",
        "ADBE Paint Duration",
        "ADBE Paint Clone Position",
        "ADBE Paint Clone Time",
        "ADBE Paint Clone Time Shift",
        "ADBE Paint Clone Source Type",
    }
)

#: Paint stroke points, stored as fractions of a layer.
PAINT_POINT_STREAMS: frozenset[str] = frozenset(
    {
        "ADBE Paint Anchor Point",
        "ADBE Paint Position",
        "ADBE Paint Clone Position",
    }
)
