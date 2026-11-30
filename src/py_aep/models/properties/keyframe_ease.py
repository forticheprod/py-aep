"""Keyframe ease model."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..validators import _validate_number, validate_f8

if TYPE_CHECKING:
    from typing import Any


class KeyframeEase:
    """
    The `KeyframeEase` object encapsulates the keyframe ease settings of a
    layer's AE property. Keyframe ease is determined by the `speed` and
    `influence` values.

    See: https://ae-scripting.docsforadobe.dev/other/keyframeease/

    Example:
        ```python
        from py_aep import parse

        app = parse("project.aep")
        comp = app.project.compositions[0]
        position = comp.layers[0].transform.property("ADBE Position")
        keyframe = position.keyframes[0]
        print(keyframe.out_temporal_ease[0].speed)
        print(keyframe.out_temporal_ease[0].influence)
        ```
    """

    def __init__(self, speed: float = 0.0, influence: float = 0.0) -> None:
        validate_f8(speed)
        # The setter enforces the 0.1-100 user range, but 0.0 is the
        # "no ease" sentinel the parser constructs with, so allow it here.
        _validate_number(min=0.0, max=100.0)(influence)
        self._kf_data: Any = None
        self._dimension_index = 0
        self._direction = ""
        self._speed_factor = 1.0
        self._point = False
        self._speed = speed
        self._influence = influence

    @classmethod
    def _from_binary(
        cls,
        kf_data: Any,
        dimension_index: int,
        direction: str,
        speed_factor: float = 1.0,
    ) -> KeyframeEase:
        """Wrap binary keyframe data as a `KeyframeEase` view.

        Args:
            kf_data: The backing keyframe-data chunk body.
            dimension_index: Index into per-dimension speed/influence arrays.
            direction: Either `"in"` or `"out"`.
            speed_factor: Unit-conversion factor applied to the raw speed.
        """
        obj = cls.__new__(cls)
        obj._kf_data = kf_data
        obj._dimension_index = dimension_index
        obj._direction = direction
        obj._speed_factor = speed_factor
        obj._point = False
        return obj

    @classmethod
    def _detached(cls, speed: float, influence: float) -> KeyframeEase:
        """A chunk-less ease holding values read or derived from a file,
        which the public constructor's user range must not reject: a
        project can store an influence above 100 percent, and AE reports
        and keeps it as stored (measured on AE 2026 with 104.626).
        """
        obj = cls()
        obj._speed = speed
        obj._influence = influence
        return obj

    def _write_from(self, other: KeyframeEase) -> None:
        """Copy `other`'s speed and influence into this chunk-backed ease.

        0.0 is the parser's "no ease" sentinel, so a `KeyframeEase()` built
        with it passes. An influence above 100 can only come from a file
        (the public constructor and setter refuse one); it is clamped to
        100, as AE's `setTemporalEaseAtKey` does when handed one of its
        own over-100 ease objects (measured on AE 2026).
        """
        speed = other.speed
        influence = min(other.influence, 100.0)
        validate_f8(speed)
        if self._kf_data is None:
            self._speed = speed
            self._influence = influence
            return
        self._store(self._file_speed(speed), influence * 0.01)

    def _file_speed(self, speed: float) -> float:
        """`speed` in the file's units. AE 2026 stores a percent property's
        speed times 0.01 and divides an effect point's speed by its scale."""
        if self._point:
            return speed / self._speed_factor
        return speed * 0.01 if self._speed_factor == 100.0 else speed

    def _store(self, speed: float, influence: float) -> None:
        """Write `(speed, influence)` in the file's units, as `_stored`
        reads them."""
        if self._is_array():
            getattr(self._kf_data, f"{self._direction}_speed")[
                self._dimension_index
            ] = speed
            getattr(self._kf_data, f"{self._direction}_influence")[
                self._dimension_index
            ] = influence
        else:
            setattr(self._kf_data, f"{self._direction}_speed", speed)
            setattr(self._kf_data, f"{self._direction}_influence", influence)

    def _is_array(self) -> bool:
        """Whether the backing kf_data stores speed/influence as arrays."""
        return isinstance(getattr(self._kf_data, f"{self._direction}_speed"), list)

    def _stored(self, speed_factor: float) -> tuple[float, float]:
        """`(speed, influence)` in the file's units, the speed per stored
        value unit and the influence as a fraction. A chunk-less ease's
        speed is divided by `speed_factor`."""
        data = self._kf_data
        if data is None:
            return self._speed / speed_factor, self._influence / 100.0
        speed = getattr(data, f"{self._direction}_speed")
        influence = getattr(data, f"{self._direction}_influence")
        if isinstance(speed, list):
            return speed[self._dimension_index], influence[self._dimension_index]
        return speed, influence

    @property
    def speed(self) -> float:
        """The speed value of the keyframe. The units depend on the type of
        keyframe, and are displayed in the Keyframe Velocity dialog box.
        Read / Write."""
        if self._kf_data is None:
            return self._speed
        raw = getattr(self._kf_data, f"{self._direction}_speed")
        if isinstance(raw, list):
            return float(raw[self._dimension_index]) * self._speed_factor
        return float(raw) * self._speed_factor

    @speed.setter
    def speed(self, value: float) -> None:
        validate_f8(value)
        if self._kf_data is None:
            self._speed = value
            return
        field_name = f"{self._direction}_speed"
        binary_value = self._file_speed(value)
        if self._is_array():
            getattr(self._kf_data, field_name)[self._dimension_index] = binary_value
        else:
            setattr(self._kf_data, field_name, binary_value)

    @property
    def influence(self) -> float:
        """The influence value of the keyframe, as shown in the Keyframe
        Velocity dialog box. This is a percentage value between 0.1 and
        100. Read / Write.

        A project can store a larger value: it reads as stored, and is
        clamped to 100 when written back to a keyframe."""
        if self._kf_data is None:
            return self._influence
        raw = getattr(self._kf_data, f"{self._direction}_influence")
        if isinstance(raw, list):
            return float(raw[self._dimension_index]) * 100
        return float(raw) * 100

    @influence.setter
    def influence(self, value: float) -> None:
        # 0.1 is the minimum AE's *dialog* accepts, not the field's range:
        # separating a dimension-separated Position writes `1/dt` percent
        # per side, which is 0.0833 for a 12 s segment (measured on AE
        # 2026). Bounding by the UI limit would reject a value AE itself
        # stores, so this bounds by what the f8 field can mean instead.
        _validate_number(min=0.0, max=100.0)(value)
        if self._kf_data is None:
            self._influence = value
            return
        field_name = f"{self._direction}_influence"
        binary_value = value * 0.01
        if self._is_array():
            getattr(self._kf_data, field_name)[self._dimension_index] = binary_value
        else:
            setattr(self._kf_data, field_name, binary_value)
