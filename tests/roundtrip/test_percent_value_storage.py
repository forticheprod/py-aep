"""A percent property's value is stored as AE 2026 stores it.

AE 2026 stores a Scale, Opacity or Mask Opacity value as the percent times
0.01, so 70 is stored as 0.7000000000000001 and not 0.7. Measured with
`setValueAtTime` on Scale 95, 140 and 70 and on Mask Opacity 70.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import py_aep


def _saved_layer(tmp_path: Path, build: Any) -> Any:
    app = py_aep.new()
    comp = app.project.root_folder.add_comp("c", 640, 360, 1.0, 10.0, 24.0)
    build(comp.add_solid([0.5] * 3, "s", 200, 100))
    path = tmp_path / "percent.aep"
    app.project.save(path)
    return py_aep.parse(path).project.compositions[0].layers[0]


def test_scale_key_is_stored_as_the_percent_times_0_01(tmp_path: Path) -> None:
    def build(layer: Any) -> None:
        scale = layer["ADBE Transform Group"]["ADBE Scale"]
        scale.set_value_at_time(0.0, [140.0, 95.0, 100.0])
        scale.set_value_at_time(1.0, [70.0, 70.0, 100.0])

    layer = _saved_layer(tmp_path, build)
    first, second = layer["ADBE Transform Group"]["ADBE Scale"].keyframes
    assert first._raw_value == [1.4000000000000001, 0.9500000000000001, 1.0]
    assert second._raw_value == [0.7000000000000001, 0.7000000000000001, 1.0]


def test_mask_opacity_key_is_stored_as_the_percent_times_0_01(tmp_path: Path) -> None:
    def build(layer: Any) -> None:
        mask = layer.masks.add_property("ADBE Mask Atom")
        mask["ADBE Mask Opacity"].set_value_at_time(0.0, 70.0)

    layer = _saved_layer(tmp_path, build)
    mask = layer["ADBE Mask Parade"]["ADBE Mask Atom"]
    assert mask["ADBE Mask Opacity"].keyframes[0]._raw_value == 0.7000000000000001
