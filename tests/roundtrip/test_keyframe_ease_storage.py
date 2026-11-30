"""Temporal ease values are stored as AE 2026 stores them.

Measured on AE 2026 with `setTemporalEaseAtKey`. An influence of 70 percent
is stored as 0.7000000000000001, the percent times 0.01, and so is a percent
property's speed, an Opacity speed of -190 giving -1.9000000000000001. An
Anchor Point or effect point speed is divided by the layer height instead,
1343.1 on a 300 px high solid giving 4.476999999999999 and 785 on a 100 px
high one 7.85.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import py_aep
from py_aep.enums import KeyframeInterpolationType
from py_aep.models.properties.keyframe_ease import KeyframeEase
from py_aep.models.properties.property import Property

ROTATION = ["ADBE Transform Group", "ADBE Rotate Z"]
OPACITY = ["ADBE Transform Group", "ADBE Opacity"]
ANCHOR = ["ADBE Transform Group", "ADBE Anchor Point"]
POINT = ["ADBE Effect Parade", "ADBE Point Control", "ADBE Point Control-0001"]


def _prop(layer: Any, path: list[str]) -> Property:
    prop = layer
    for match_name in path:
        prop = prop[match_name]
    return prop


def _keyed(layer: Any, path: list[str], values: list[Any]) -> Property:
    prop = _prop(layer, path)
    for time, value in enumerate(values):
        prop.set_value_at_time(float(time), value)
    for key in prop.keyframes:
        key.in_interpolation_type = KeyframeInterpolationType.BEZIER
        key.out_interpolation_type = KeyframeInterpolationType.BEZIER
    return prop


def _side(prop: Property, index: int, direction: str) -> tuple[float, float]:
    data = prop.keyframes[index]._ldat_item.kf_data
    speed = getattr(data, f"{direction}_speed")
    influence = getattr(data, f"{direction}_influence")
    if isinstance(speed, list):
        return speed[0], influence[0]
    return speed, influence


@pytest.fixture(scope="module")
def saved(tmp_path_factory: pytest.TempPathFactory) -> Any:
    app = py_aep.new()
    comp = app.project.root_folder.add_comp("c", 640, 360, 1.0, 10.0, 24.0)
    rotation = _keyed(
        comp.add_solid([0.5] * 3, "rotation", 200, 100), ROTATION, [0, 30]
    )
    rotation.keyframes[0].out_temporal_ease = [KeyframeEase(-40.39, 57.0)]
    rotation.keyframes[1].in_temporal_ease[0].influence = 70.0
    opacity = _keyed(comp.add_solid([0.5] * 3, "opacity", 200, 100), OPACITY, [0, 100])
    opacity.keyframes[0].out_temporal_ease = [KeyframeEase(-190.0, 70.0)]
    opacity.keyframes[1].in_temporal_ease[0].speed = 22.52
    anchor = _keyed(
        comp.add_solid([0.5] * 3, "anchor", 200, 300),
        ANCHOR,
        [[100, 150, 0], [109, 139, 0]],
    )
    anchor.keyframes[0].out_temporal_ease = [KeyframeEase(1343.1, 40.144)]
    layer = comp.add_solid([0.5] * 3, "point", 200, 100)
    assert layer.effects is not None
    layer.effects.add_property("ADBE Point Control")
    point = _keyed(layer, POINT, [[100, 50], [130, 33]])
    point.keyframes[0].out_temporal_ease = [KeyframeEase(785.0, 50.0)]
    path = Path(tmp_path_factory.mktemp("ease")) / "ease.aep"
    app.project.save(path)
    return py_aep.parse(path).project.compositions[0]


def _layer_prop(comp: Any, name: str, path: list[str]) -> Property:
    return _prop(next(layer for layer in comp.layers if layer.name == name), path)


def test_influence_is_stored_as_the_percent_times_0_01(saved: Any) -> None:
    rotation = _layer_prop(saved, "rotation", ROTATION)
    assert _side(rotation, 0, "out") == (-40.39, 0.5700000000000001)
    assert _side(rotation, 1, "in")[1] == 0.7000000000000001


def test_percent_speed_is_stored_times_0_01(saved: Any) -> None:
    opacity = _layer_prop(saved, "opacity", OPACITY)
    assert _side(opacity, 0, "out") == (-1.9000000000000001, 0.7000000000000001)
    assert _side(opacity, 1, "in")[0] == 0.2252


def test_point_speed_is_stored_divided_by_the_layer_height(saved: Any) -> None:
    anchor = _layer_prop(saved, "anchor", ANCHOR)
    assert _side(anchor, 0, "out") == (4.476999999999999, 0.40144)
    point = _layer_prop(saved, "point", POINT)
    assert _side(point, 0, "out")[0] == 7.85
