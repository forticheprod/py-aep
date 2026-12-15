"""After Effects expression evaluation, in V8 run by a Node subprocess."""

from __future__ import annotations

import copy
import logging
import weakref
from typing import TYPE_CHECKING, cast

from ..ae_version import get_ae_version_major
from ..enums import PropertyValueType
from ..models.properties.shape import Shape
from .engine import get_engine
from .host import evaluate_property
from .ops import ExprError

if TYPE_CHECKING:
    from ..models.properties.property import Property, _ValueType
    from ..models.text.text_document import TextDocument
    from .engine import NodeEngine

logger = logging.getLogger(__name__)

# The messages already logged for each property.
_logged: weakref.WeakKeyDictionary[Property, set[str]] = weakref.WeakKeyDictionary()
_unavailable_logged = False


def available() -> bool:
    """`True` when expressions are evaluated, which needs Node 22.13 or later."""
    return _engine() is not None


def _engine() -> NodeEngine | None:
    """The engine, `None` without Node or once Node failed to start."""
    engine = get_engine()
    if engine is None or engine.failures >= engine.MAX_FAILURES:
        return None
    return engine


def profile_for(major: int) -> str:
    """The `js/profiles.json` profile expressions of After Effects `major`
    run in."""
    return "js25" if major >= 25 else "js22"


def evaluate(prop: Property, time: float) -> _ValueType:
    """`prop`'s value at comp `time` with its expression applied, `None`
    when it is not evaluated."""
    global _unavailable_logged
    engine = _engine()
    if engine is None:
        if not _unavailable_logged:
            _unavailable_logged = True
            logger.warning(
                "Expressions are not evaluated, as no Node 22.13 or later "
                "starts. Install py-aep[expressions], put Node on PATH or "
                "name it in PY_AEP_NODE."
            )
        return None
    comp = prop._containing_layer.containing_comp
    profile = profile_for(get_ae_version_major(prop))
    prop.__dict__.pop("expression_error", None)
    try:
        result = evaluate_property(
            engine, prop, time, comp._project.expression_engine, profile=profile
        )
    except ExprError as e:
        prop.expression_error = str(e)
        _log_once(prop, f"Expression on {_where(prop)} failed. {e}")
        return None
    except Exception as e:
        # A py_aep bug, not an error in the expression.
        message = f"Cannot evaluate the expression on {_where(prop)}. {e!r}"
        _log_once(prop, message, True)
        return None
    if prop.property_value_type == PropertyValueType.TEXT_DOCUMENT:
        return _text_document(prop, time, cast("str", result))
    if isinstance(result, dict):
        return Shape(
            result["vertices"],
            result["inTangents"],
            result["outTangents"],
            closed=result["closed"],
        )
    return cast("_ValueType", result)


def _where(prop: Property) -> str:
    layer = prop._containing_layer
    comp = layer.containing_comp
    return f"{prop.name!r} of layer {layer.name!r} in comp {comp.name!r}"


def _log_once(prop: Property, message: str, bug: bool = False) -> None:
    seen = _logged.setdefault(prop, set())
    if message not in seen:
        seen.add(message)
        logger.warning(message, exc_info=bug)


def _text_document(prop: Property, time: float, text: str) -> TextDocument:
    """A copy of the document at `time` holding `text`."""
    doc = cast("TextDocument", prop.value_at_time(time))
    # The project's head and preferences stay shared, the layer's other
    # documents are left out.
    memo = {
        id(doc._head): doc._head,
        id(doc._preferences): doc._preferences,
        id(doc._siblings): None,
    }
    result = copy.deepcopy(doc, memo)
    if result.text != text:
        result.text = text
    return result
