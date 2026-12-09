from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, cast

from py_aep.enums import (
    BlendingMode,
    FrameBlendingType,
    LayerQuality,
    LayerSamplingQuality,
    LayerType,
    TrackMatteType,
)

from ...ae_version import requires_version
from ...binary.layer_chunks import LdtaChunk
from ...binary.utils import find_by_list_type, find_by_type
from ...parsers.utils import get_chunks_by_match_name
from ...resolvers.essential_properties import resolve_essential_property_controllers
from ...resolvers.motion_graphics import can_add_layer
from ...resolvers.shape_bounds import shape_layer_rect
from ...resolvers.text_ink import text_ink_rect
from ...resolvers.transform import (
    build_world_matrix,
    camera_ray,
    intersect_layer_plane,
    project_to_comp,
    transform_from_points,
)
from ..descriptors import ChunkField
from ..items.av_item import AVItem
from ..properties.property import Property
from ..validators import (
    validate_bool,
    validate_enum,
    validate_name,
    validate_number,
    validate_vector2,
    validate_vector3,
)
from .layer import Layer

if TYPE_CHECKING:
    from ...binary.property_chunks import Tdb4Chunk
    from ...resolvers.transform import Mat4
    from ..essential_graphics import EssentialGraphicsController
    from ..items.composition import CompItem
    from ..properties.property_group import PropertyGroup
    from ..text.text_document import TextDocument


def _finite(point: list[float]) -> list[float]:
    """`point`, or `ValueError` when a coordinate overflowed to inf / nan
    (an input near the float limit)."""
    if not all(math.isfinite(v) for v in point):
        raise ValueError(f"the converted point overflows: {point}")
    return point


def _would_create_cycle(target_comp: CompItem, new_source: AVItem) -> bool:
    """Check if using `new_source` as a layer source would create a cycle.

    Walks UP from `target_comp` via `_used_in` back-references and returns
    `True` if `new_source` is found among the ancestors, meaning the
    replacement would create a circular reference chain.
    """
    if not hasattr(new_source, "layers"):
        return False
    visited: set[int] = set()
    stack = [target_comp]
    while stack:
        comp = stack.pop()
        if comp is new_source:
            return True
        comp_id = id(comp)
        if comp_id in visited:
            continue
        visited.add(comp_id)
        for ancestor in comp.used_in:
            stack.append(ancestor)
    return False


def _unregister_source_usage(
    source: AVItem, comp: CompItem, *, exclude: AVLayer | None = None
) -> None:
    """Remove `comp` from `source._used_in` if no other layer still references it.

    Args:
        source: The source item to potentially unregister.
        comp: The composition to remove from `source._used_in`.
        exclude: A layer to skip when scanning for other users (the caller
            itself, which is being removed or swapped out).
    """
    for layer in comp.av_layers:
        if layer is not exclude and layer._source_id == source.id:
            return
    source._used_in.discard(comp)


def _validate_collapse_transformation(value: bool, obj: AVLayer) -> None:
    validate_bool(value)
    if not obj.can_set_collapse_transformation:
        raise AttributeError(
            "'collapse_transformation' is read-only when"
            " 'can_set_collapse_transformation' is False."
        )


def _validate_three_d_per_char(value: bool, obj: AVLayer) -> None:
    validate_bool(value)
    if obj._ldta.layer_type != LayerType.TEXT:
        raise AttributeError(
            f"Can not set three_d_per_char on layer {obj.name!r} because it is "
            "not a text layer."
        )


class AVLayer(Layer):
    """
    The `AVLayer` object provides an interface to those layers that contain
    [AVItem][] objects (composition layers, footage layers, solid layers, text
    layers and sound layers).

    Example:
        ```python
        from py_aep import parse

        app = parse("project.aep")
        comp = app.project.compositions[0]
        layer = comp.file_layers[0]
        print(layer.source)
        ```

    Info:
        `AVLayer` is a subclass of [Layer][] object. All methods and attributes
        of [Layer][] are available when working with `AVLayer`.

    Info:
        `AVLayer` is a base class for [TextLayer][] object, so `AVLayer`
        attributes and methods are available when working with [TextLayer][]
        objects.

    See: https://ae-scripting.docsforadobe.dev/layer/avlayer/
    """

    adjustment_layer = ChunkField.bool(
        "_ldta",
        "adjustment_layer",
    )
    """When `True`, the layer is an adjustment layer. Read / Write."""

    audio_enabled = ChunkField.bool(
        "_ldta",
        "audio_enabled",
    )
    """When `True`, the layer's audio is enabled. This value corresponds
    to the audio toggle switch in the Timeline panel. Read / Write."""

    collapse_transformation = ChunkField.bool(
        "_ldta",
        "collapse_transformation",
        validate=_validate_collapse_transformation,
    )
    """`True` if collapse transformation is on for this layer.
    Read / Write."""

    effects_active = ChunkField.bool(
        "_ldta",
        "effects_active",
    )
    """`True` if the layer's effects are active, as indicated by the
    <f> icon next to it in the user interface. Read / Write."""

    environment_layer = ChunkField.bool(
        "_ldta",
        "environment_layer",
        post_set="_on_environment_layer_set",
    )
    """`True` if this is an environment layer in a Ray-traced 3D
    composition. Read / Write.

    Setting this to `True` turns [three_d_layer][] off, as After Effects
    2026 does: contrary to the Scripting Guide, it does not make the layer
    3D. A 2D layer stays as it is."""

    frame_blending_type = ChunkField.enum(
        FrameBlendingType,
        "_ldta",
        "frame_blending_type",
    )
    """The type of frame blending for the layer. Read / Write."""

    guide_layer = ChunkField.bool(
        "_ldta",
        "guide_layer",
    )
    """`True` if the layer is a guide layer. Read / Write."""

    motion_blur = ChunkField.bool(
        "_ldta",
        "motion_blur_flag",
    )
    """`True` if motion blur is enabled for the layer. Read / Write."""

    preserve_transparency = ChunkField.bool(
        "_ldta",
        "preserve_transparency",
    )
    """`True` if preserve transparency is enabled for the layer.
    Read / Write."""

    quality = ChunkField.enum(LayerQuality, "_ldta", "quality")
    """The layer's draft quality setting. Read / Write."""

    sampling_quality = ChunkField.enum(
        LayerSamplingQuality, "_ldta", "sampling_quality", min_version=12
    )
    """The layer's sampling method. Read / Write."""

    three_d_layer = ChunkField.bool(
        "_ldta",
        "three_d_layer",
        # Built at the dimensionality the file has, so the toggle sees the
        # dead 2-D Scale Z it normalizes.
        pre_set="_load_property_tree",
        post_set="_on_three_d_layer_set",
    )
    """`True` if this layer is a 3D layer. Read / Write.

    Setting it leaves [environment_layer][] as it is, turning it off turns
    [three_d_per_char][] off (After Effects 2026)."""

    @property
    def is_3d(self) -> bool:
        """Whether the layer transforms in three dimensions - its 3D switch.
        Read-only."""
        return self.three_d_layer

    @property
    def _pixel_size(self) -> tuple[float, float] | None:
        """The layer's pixel dimensions, or `None` when either is zero."""
        width, height = self.width, self.height
        if width and height:
            return float(width), float(height)
        return None

    @property
    def _mask_scale(self) -> tuple[float, float]:
        """The size mask paths are stored normalized to: the source's pixel
        size, or 1 x 1 for a source-less (text / shape) layer, whose mask
        paths AE stores in layer pixels (measured on AE 2026)."""
        source = self.source
        if source is None:
            return 1.0, 1.0
        return float(source.width), float(source.height)

    three_d_per_char = ChunkField.bool(
        "_ldta",
        "three_d_per_char",
        validate=_validate_three_d_per_char,
        post_set="_on_three_d_per_char_set",
    )
    """`True` if this layer has the Enable Per-character 3D switch set,
    allowing its characters to be animated off the plane of the text
    layer. Applies only to text layers. Read / Write.

    Setting it makes the layer 3D, turning it off leaves the layer 3D
    (After Effects 2026)."""

    _source_id = ChunkField[int]("_ldta", "source_id")
    """The ID of the source item for this layer. 0 for a text layer. Read-only."""

    @classmethod
    def _new(  # ty: ignore[incompatible-method-override]
        cls,
        *,
        name: str,
        layer_id: int,
        duration: float,
        containing_comp: CompItem,
        source_id: int = 0,
        null_layer: bool = False,
        three_d_layer: bool = False,
        label: int = 1,
        root_tdgp_extra: list[Any] | None = None,
        effect_param_defs: dict[str, dict[str, dict[str, Any]]] | None = None,
    ) -> AVLayer:
        ldta = LdtaChunk(
            layer_id=layer_id,
            quality=2,
            source_id=source_id,
            label=label,
            blending_mode=2,
            layer_type=LayerType.AV,
            layer_name=name[:31] if len(name) > 31 else name,
        )
        ldta.out_point = duration
        ldta.null_layer = null_layer
        ldta.three_d_layer = three_d_layer
        # AE writes _reserved_3b=1 (and _reserved_3c=0) for every AV layer
        # (verified across 237/238 AE-native AV layers); cameras/lights use 0/0.
        ldta._reserved_3b = 1
        return cast(
            "AVLayer",
            super()._new(
                ldta=ldta,
                name=name,
                containing_comp=containing_comp,
                root_tdgp_extra=root_tdgp_extra,
                effect_param_defs=effect_param_defs,
            ),
        )

    @property
    def blending_mode(self) -> BlendingMode:
        """The blending mode of the layer. Read / Write."""
        mode = BlendingMode.from_binary(self._ldta.blending_mode)
        if mode is BlendingMode.DISSOLVE and self._ldta.dancing_dissolve:
            return BlendingMode.DANCING_DISSOLVE
        return mode

    @blending_mode.setter
    def blending_mode(self, value: BlendingMode) -> None:
        validate_enum(BlendingMode)(value)
        value = BlendingMode(value)
        # Dancing Dissolve has no transfer-mode value of its own: AE stores it
        # as Dissolve plus the dancing-dissolve flag in the ldta transfer byte.
        if value is BlendingMode.DANCING_DISSOLVE:
            self._ldta.blending_mode = BlendingMode.DISSOLVE.to_binary()
            self._ldta.dancing_dissolve = True
        else:
            self._ldta.blending_mode = value.to_binary()
            self._ldta.dancing_dissolve = False

    @property
    def track_matte_type(self) -> TrackMatteType:
        """Specifies the way the track matte is applied.

        Setting `TrackMatteType.NO_TRACK_MATTE` removes the track matte
        for this layer and resets the matte layer reference.

        Note:
            This functionality was updated in After Effects 23.0.

        Warning:
            This is a legacy API. Consider using [set_track_matte][] and
            [remove_track_matte][] instead.

        Read / Write.
        """
        return TrackMatteType.from_binary(self._ldta.track_matte_type)

    @track_matte_type.setter
    def track_matte_type(self, value: TrackMatteType | int) -> None:
        validate_enum(TrackMatteType)(value)
        value = TrackMatteType(value)
        old_matte = self.track_matte_layer
        self._ldta.track_matte_type = value.to_binary()
        if (
            value == TrackMatteType.NO_TRACK_MATTE
            and self._ldta.matte_layer_id is not None
        ):
            self._ldta.matte_layer_id = 0
            if old_matte is not None:
                self._re_enable_matte(old_matte)

    def _on_environment_layer_set(self) -> None:
        if self._ldta.environment_layer and self._ldta.three_d_layer:
            # Through the 3-D switch, which AE turns off here, with all a
            # toggle does.
            self.three_d_layer = False

    def _on_three_d_layer_set(self) -> None:
        # Circular: synthesis.core imports the layer classes it synthesizes for.
        from ...synthesis.core import apply_dimensionality_naming  # noqa: PLC0415

        # AE renames "Rotation" <-> "Z Rotation" the moment the 3-D switch is
        # toggled, and normalizes a 2-D layer's dead Scale Z to 100 in the
        # chunk on either side of it - so the setter always writes through.
        apply_dimensionality_naming(self, reset_scale_z=True)
        if not self._ldta.three_d_layer:
            self._ldta.three_d_per_char = False

    def _on_three_d_per_char_set(self) -> None:
        if self._ldta.three_d_per_char and not self._ldta.three_d_layer:
            # Through the 3-D switch, with all a toggle does.
            self.three_d_layer = True

    @property
    def _matte_layer_id(self) -> int:
        """The ID of the layer used as a track matte for this layer.

        `0` when no track matte is applied.
        Conditional in the binary (AE >= 23 only).
        """
        # matte_layer_id is conditional (only in AE >= 23)
        return getattr(self._ldta, "matte_layer_id", 0) or 0

    def _should_clamp_times(self) -> bool:
        """Whether layer timing should be clamped to source duration.

        After Effects clamps in/outPoint when queried via ExtendScript
        for non-still footage layers without time remapping enabled.
        """
        source = self.source
        if source is None:
            return False
        if hasattr(source, "main_source") and source.main_source.is_still:  # ty: ignore[missing-attribute]
            return False
        return not self.time_remap_enabled and source.duration > 0

    @property
    def in_point(self) -> float:
        """The "in" point of the layer, expressed in composition time
        (seconds). Clamped to `start_time` for non-still footage layers.
        Read / Write.

        On a time-reversed layer the in point is the later end, and sits
        `|stretch| / 100 / 3000` s before the start time (1.2995 s for a
        -150 % layer starting at 1.3 s), as After Effects reports it.
        """
        raw = super().in_point
        if self.stretch < 0 or not self._should_clamp_times():
            return raw
        return max(raw, self.start_time)

    @in_point.setter
    def in_point(self, value: float) -> None:
        validate_number(value)
        self._set_raw_in_point(value)

    @property
    def out_point(self) -> float:
        """The "out" point of the layer, expressed in composition time
        (seconds). Clamped to `start_time + source.duration * stretch` for
        non-still footage layers without time remapping. Read / Write.

        On a time-reversed layer the out point is the earlier end (see
        [in_point][]), at most where the source starts (After Effects
        2026).
        """
        raw = super().out_point
        if not self._should_clamp_times() or self._protected_regions() is not None:
            return raw
        if self.stretch < 0:
            return min(raw, self._time_origin)
        assert self.source is not None  # _should_clamp_times guards
        source_duration = self.source.duration
        max_out = float(self.start_time + source_duration * self._stretch_factor)
        return min(raw, max_out)

    @out_point.setter
    def out_point(self, value: float) -> None:
        validate_number(value)
        self._set_raw_out_point(value)

    @property
    def frame_blending(self) -> bool:
        """`True` if frame blending is enabled for this layer. Read-only."""
        return self.frame_blending_type != FrameBlendingType.NO_FRAME_BLEND

    @property
    def source(self) -> AVItem | None:
        """The source item for this layer. `None` for a text layer. Read-only."""
        from ..items.av_item import AVItem

        try:
            return self._source
        except AttributeError:
            if self._source_id == 0:
                self._source: AVItem | None = None
                return None
            else:
                result = self.containing_comp._project.items.get(self._source_id)
                if result is not None:
                    self._source = cast(AVItem, result)
                    return self._source
                return None

    @property
    def _source_item(self) -> AVItem | None:
        return self.source

    @property
    def essential_property_controllers(self) -> list[EssentialGraphicsController]:
        """The source composition's Essential Graphics controllers that this
        precomp layer's Essential Properties overrides reference.

        Each entry corresponds to a UUID in `essential_property_uuids` (same
        order), resolved against the source comp's
        `motion_graphics_controllers` by shared UUID. Empty for a non-precomp
        layer, a source comp with no controllers, or a layer with no
        overrides. Read-only.
        """
        return resolve_essential_property_controllers(self)

    def can_add_to_motion_graphics_template(self, comp: CompItem) -> bool:
        """Test whether this layer can be added to `comp`'s Essential Graphics
        panel as a Media Replacement.

        The layer must be a Media Replacement layer (has video, not an
        adjustment or null layer, and its source is a footage or comp item
        that is not a solid), must be in `comp`, and must not already be
        exposed.

        Args:
            comp: The composition whose Essential Graphics panel to test.
        """
        return can_add_layer(self, comp)

    def add_to_motion_graphics_template(self, comp: CompItem) -> bool:
        """Add this layer to `comp`'s Essential Graphics panel as a Media
        Replacement controller, named after the layer.

        Returns `True` on success, or `False` when the layer cannot be
        added (see `can_add_to_motion_graphics_template`).

        Args:
            comp: The composition to add the layer to.
        """
        return comp._add_layer_controller(self, None)

    def add_to_motion_graphics_template_as(self, comp: CompItem, name: str) -> bool:
        """Add this layer to `comp`'s Essential Graphics panel as a Media
        Replacement controller with an explicit `name`.

        Returns `True` on success, or `False` when the layer cannot be
        added (see `can_add_to_motion_graphics_template`).

        Args:
            comp: The composition to add the layer to.
            name: The controller name to show in the Essential Graphics
                panel.
        """
        validate_name(name)
        return comp._add_layer_controller(self, name)

    @property
    def has_video(self) -> bool:
        """`True` if the layer has a video component. An `AVLayer` has video
        when its [source][] has video, or when the layer has no external source
        (text and shape layers always render video). Read-only.
        """
        source = self.source
        if source is None:
            return True
        return bool(source.has_video)

    @property
    def has_audio(self) -> bool:
        """`True` if the layer has an audio component. Read-only."""
        source = self.source
        if source is None:
            return False
        return bool(source.has_audio)

    @property
    def audio_active(self) -> bool:
        """`True` if the layer's audio is active at the current time.

        For this to be `True`, [audio_enabled][] must be `True`,
        [has_audio][] must be `True`, no other layer with audio may be
        soloing unless this layer is also soloed, and the current
        [time][] must be between [in_point][] and [out_point][].
        Read-only.
        """
        return self.audio_active_at_time(self.time)

    def audio_active_at_time(self, time: float) -> bool:
        """Return whether the layer's audio is active at the given time.

        For this method to return `True`, four conditions must be met:

        1. [has_audio][] must be `True`.
        2. [audio_enabled][] must be `True`.
        3. No other layer with audio in the
           [containing_comp][Layer.containing_comp] may be soloed unless
           this layer is also [soloed][Layer.solo].
        4. *time* must fall between [in_point][] (inclusive) and
           [out_point][] (exclusive).

        Args:
            time: The time in seconds.
        """
        validate_number(time)

        if not self.has_audio:
            return False

        if not self.audio_enabled:
            return False

        any_solo = any(
            isinstance(layer, AVLayer) and layer.has_audio
            for layer in self.containing_comp.solo_layers
        )
        if any_solo and not self.solo:
            return False

        if time < self.in_point or time >= self.out_point:
            return False

        return True

    # ------------------------------------------------------------------
    # Geometry evaluation (sourceRectAtTime, point conversions)
    # ------------------------------------------------------------------

    def _geometry_time(self, time: float | None) -> float:
        """Resolve the evaluation time for a geometry method: an explicit
        `time` (py_aep extension), else the comp's current time - what AE
        uses, i.e. the playhead position saved in the file."""
        if time is not None:
            validate_number(time)
            return time
        return self.time

    def source_point_to_comp(
        self, point: list[float], time: float | None = None
    ) -> list[float]:
        """Converts layer coordinates, such as `boxTextPos`, to composition
        coordinates.

        The layer's transform chain (parenting included) is evaluated at
        the composition's current [time][Layer.time] - like After Effects,
        which uses the playhead position stored in the file; pass `time`
        to evaluate at another time (py_aep extension). 3D layers project
        through AE's DEFAULT comp camera: `sourcePointToComp()` is
        camera-independent (verified against AE 2026 across one-node,
        two-node and keyframed-zoom rigs). A 2D layer ignores the
        out-of-plane part of 3D ancestors, as After Effects does.

        Transform values are read before expressions: a layer whose
        transform chain is driven by expressions converts with the values
        the expressions replace, where After Effects uses their results.

        Args:
            point: A position array of `[x, y]` layer coordinates.
            time: Composition time in seconds (py_aep extension; defaults
                to the comp's current time).

        Returns:
            A position array of `[x, y]` composition coordinates.

        Raises:
            NotImplementedError: If a layer in the parent chain uses an
                auto-orientation the transform math does not model (see
                `resolvers.transform.build_world_matrix`).
            ValueError: If the result overflows a float.
        """
        validate_vector2(point)
        eval_time = self._geometry_time(time)
        comp = self.containing_comp
        world = self._world_matrix(eval_time)
        world_point = world.transform_point([point[0], point[1], 0.0])
        return _finite(
            project_to_comp(world_point, comp.width, comp.height, comp.pixel_aspect)
        )

    def _world_matrix(self, time: float) -> Mat4:
        """World matrix for the point conversions at comp `time`: a 2D
        layer is placed as AE places it, its 3D ancestors flattened."""
        return build_world_matrix(
            self, time, flatten_2d=not self.three_d_layer, auto_orient=True
        )

    def comp_point_to_source(
        self, point: list[float], time: float | None = None
    ) -> list[float]:
        """Converts composition coordinates, such as `sourcePointToComp`,
        to layer coordinates.

        The layer's transform chain (parenting included) is evaluated at
        the composition's current [time][Layer.time] - like After Effects,
        which uses the playhead position stored in the file; pass `time`
        to evaluate at another time (py_aep extension). For a 3D layer the
        comp point is cast as a ray from the ACTIVE camera (the front-most
        enabled camera layer active at that time, else AE's default comp
        camera) and intersected with the layer's plane - unlike
        `sourcePointToComp()`, this direction IS camera-dependent
        (verified against AE 2026). The camera is placed by its own parent
        chain. Transform values are read before expressions, as in
        [source_point_to_comp][].

        Args:
            point: A position array of `[x, y]` composition coordinates.
            time: Composition time in seconds (py_aep extension; defaults
                to the comp's current time).

        Returns:
            A position array of `[x, y]` layer coordinates.

        Raises:
            NotImplementedError: If a layer in the parent chain uses an
                auto-orientation the transform math does not model (see
                `resolvers.transform.build_world_matrix`).
            ValueError: If the camera ray does not reach the layer plane
                going forward - it is parallel to the plane, or the layer
                is at or behind the camera. After Effects returns a literal
                `[0, 0]` for these; py_aep raises instead, because that
                sentinel cannot be told apart from a real result. Also when
                the layer plane is degenerate (an X or Y scale of 0) or the
                result overflows a float.
        """
        validate_vector2(point)
        eval_time = self._geometry_time(time)
        comp = self.containing_comp
        world = self._world_matrix(eval_time)
        camera = comp._active_camera_at(eval_time) if self.three_d_layer else None
        origin, direction = camera_ray(
            camera,
            [point[0], point[1]],
            comp.width,
            comp.height,
            comp.pixel_aspect,
            eval_time,
        )
        return _finite(intersect_layer_plane(world, origin, direction))

    def calculate_transform_from_points(
        self,
        point_top_left: list[float],
        point_top_right: list[float],
        point_bottom_left: list[float],
    ) -> dict[str, Any]:
        """Calculates a transformation from a set of points in this layer.

        A pure function of the three points and the layer's source
        dimensions - the current transform is ignored (verified against
        AE 2026). Shear between the axes is absorbed into
        `scale[2] = 100 * sin(angle)`, and mirrored point sets come out as
        180-degree rotation combinations rather than negative scale.

        Note:
            The AE Scripting Guide names the third parameter
            `pointBottomRight`, but After Effects treats it as the
            BOTTOM-LEFT corner (the guide's own example passes `bl`);
            py_aep names it accordingly.

        Args:
            point_top_left: `[x, y, z]` comp-space position of the
                source's top-left corner.
            point_top_right: `[x, y, z]` position of the top-right corner.
            point_bottom_left: `[x, y, z]` position of the bottom-left
                corner.

        Returns:
            A dict of transform property values (`anchor_point`,
            `position`, `x_rotation`, `y_rotation`, `z_rotation`,
            `scale`), assignable to the matching transform properties.

        Raises:
            ValueError: If the points are coincident or collinear.
        """
        for pt in (point_top_left, point_top_right, point_bottom_left):
            validate_vector3(pt)
        return transform_from_points(
            point_top_left,
            point_top_right,
            point_bottom_left,
            float(self.width),
            float(self.height),
        )

    def source_rect_at_time(self, time: float, extents: bool) -> dict[str, float]:
        """Retrieves the rectangle bounds of the layer at the specified
        time index, corrected for text or shape layer content.

        For footage, solid, precomposition and adjustment layers this is
        `(0, 0, width, height)` of the layer source at every time
        (verified against AE 2026 - the layer transform never affects it).
        For a shape layer it is the box of its painted paths, grown by the
        strokes with `extents` (rules in `resolvers.shape_bounds`); for a
        text layer the tight box of its glyph outlines, from the fonts
        installed on this machine (rules in `resolvers.text_ink`). Values
        are read before expressions.

        `time` is in the layer's own time, not composition time: After
        Effects neither offsets it by the layer's start time nor applies
        its stretch (measured on AE 2026 - a layer starting at 0.5 s and
        stretched to 200 % reports its layer-second-1 content at `time=1`).

        Args:
            time: The time index, in seconds of layer time.
            extents: `True` to include the extents. Only relevant for
                shape layers.

        Returns:
            A dict with `top`, `left`, `width` and `height` keys.

        Raises:
            NotImplementedError: For a shape layer using a path operation
                other than Trim Paths and Repeater, a text layer using a
                feature outside the measured envelope (text animators, text
                on a path, faux styles, a font that is not installed, ...),
                or a 3D model layer (whose box is the model's bounds).
        """
        validate_number(time)
        validate_bool(extents)
        layer_type = self._ldta.layer_type
        if layer_type == LayerType.THREE_D_MODEL:
            raise NotImplementedError(
                "source_rect_at_time does not model 3D model layers: After "
                "Effects reports the bounds of the model geometry"
            )
        # Property values are evaluated at composition time.
        comp_time = self.start_time + time * self.stretch / 100.0
        if layer_type == LayerType.TEXT:
            return self._text_ink_rect(comp_time)
        if layer_type == LayerType.SHAPE:
            contents = cast("PropertyGroup", self["ADBE Root Vectors Group"])
            return shape_layer_rect(contents, comp_time, extents)
        return {
            "top": 0.0,
            "left": 0.0,
            "width": float(self.width),
            "height": float(self.height),
        }

    def _text_ink_rect(self, time: float) -> dict[str, float]:
        text = cast("PropertyGroup", self["ADBE Text Properties"])
        animators = cast("PropertyGroup", text["ADBE Text Animators"])
        if animators.properties:
            raise NotImplementedError(
                "source_rect_at_time does not model text animators"
            )
        path_options = cast("PropertyGroup", text["ADBE Text Path Options"])
        if cast("Property", path_options["ADBE Text Path"])._own_value():
            raise NotImplementedError(
                "source_rect_at_time does not model text on a path"
            )
        if self._ldta.three_d_per_char:
            raise NotImplementedError(
                "source_rect_at_time does not model per-character 3D text"
            )
        document = cast("Property", text["ADBE Text Document"]).value_at_time(time)
        return text_ink_rect(cast("TextDocument", document))

    @property
    def can_set_collapse_transformation(self) -> bool:
        """`True` if it is possible to set the
        [collapse_transformation][AVLayer.collapse_transformation] value.

        Returns `True` for pre-composition layers and solid layers.
        Read-only.
        """
        from ..items.composition import CompItem
        from ..items.footage import FootageItem
        from ..sources.solid import SolidSource

        source = self.source
        if source is None:
            return False
        if isinstance(source, CompItem):
            return True
        if isinstance(source, FootageItem):
            ms = source.main_source
            if isinstance(ms, SolidSource):
                return True
        return False

    @property
    def can_set_time_remap_enabled(self) -> bool:
        """`True` if it is possible to enable time remapping on this layer.

        Time remapping can be enabled when the layer's source has a
        non-zero duration (i.e. it is not a still image or text layer).
        Read-only.
        """
        if self.source is None:
            return False
        return self.source.duration > 0

    @property
    def time_remap_enabled(self) -> bool:
        """`True` if time remapping is enabled for this layer. Read / Write."""
        # From the chunks, not the property: reading a layer's times
        # (`in_point`, `out_point`) then leaves its property tree unbuilt.
        assert self._tdgp is not None
        chunks = get_chunks_by_match_name(self._tdgp).get("ADBE Time Remapping")
        if not chunks:
            return False
        tdbs = find_by_list_type(chunks=chunks, list_type="tdbs")
        tdb4 = find_by_type(chunks=tdbs.chunks, chunk_type="tdb4")
        return cast("Tdb4Chunk", tdb4).animated

    @time_remap_enabled.setter
    def time_remap_enabled(self, value: bool) -> None:
        validate_bool(value)
        if not self.can_set_time_remap_enabled:
            raise AttributeError(
                "'time_remap_enabled' is read-only when"
                " 'can_set_time_remap_enabled' is False."
            )
        prop = self["ADBE Time Remapping"]
        if not isinstance(prop, Property):
            return
        currently_enabled = bool(prop._animated)
        if value and not currently_enabled:
            # Enabling time remapping converts the static Time Remap property
            # into an animated one (cdat -> LIST:list swap + animated tdb4
            # state). Flipping only the tdb4.animated bit leaves a
            # contradictory static-and-animated property with no keyframe
            # list, which AE reports as "file is damaged".
            #
            # AE seeds an identity ramp of exactly two LINEAR keyframes,
            # spanning the source from the layer's start rather than from its
            # in point: (start_time, 0) and (start_time + duration, duration).
            # Measured on AE 2026 for comp and footage sources, including a
            # layer offset in time; a single keyframe leaves the remap frozen.
            source = self.source
            assert source is not None  # can_set_time_remap_enabled guarantees it
            duration = source.duration
            prop._add_key(self.start_time, 0.0)
            prop._add_key(self.start_time + duration, duration)
        elif not value and currently_enabled:
            while prop.keyframes:
                prop.remove_key(0)

    @property
    def width(self) -> int:
        """The width of the layer in pixels.

        Returns the source item's width if available, otherwise falls back
        to the containing composition's width (matches ExtendScript behavior
        for source-less layers like text and shape layers). Read-only.
        """
        if self.source is not None:
            return self.source.width
        return self.containing_comp.width

    @property
    def height(self) -> int:
        """The height of the layer in pixels.

        Returns the source item's height if available, otherwise falls back
        to the containing composition's height (matches ExtendScript behavior
        for source-less layers like text and shape layers). Read-only.
        """
        if self.source is not None:
            return self.source.height
        return self.containing_comp.height

    @property
    def has_track_matte(self) -> bool:
        """
        `True` if this layer has track matte. When true, this layer's `track_matte_type`
        value controls how the matte is applied. Read-only.
        """
        return self.track_matte_type != TrackMatteType.NO_TRACK_MATTE

    @property
    def is_track_matte(self) -> bool:
        """`True` if this layer is being used as a track matte. Read-only."""
        # AE 23+: explicit ID-based references
        if any(
            layer._matte_layer_id == self.id for layer in self.containing_comp.av_layers
        ):
            return True
        # Pre-2023 positional fallback: layer below has has_track_matte
        layers = self.containing_comp.layers
        idx = self.index
        if idx + 1 < len(layers):
            below = layers[idx + 1]
            if (
                isinstance(below, AVLayer)
                and below._matte_layer_id == 0
                and below.has_track_matte
            ):
                return True
        return False

    @property
    def track_matte_layer(self) -> AVLayer | None:
        """The track matte layer for this layer. Returns `None` if this layer has no
        track matte layer. Read-only."""
        # AE 23+: explicit ID-based lookup
        if self._matte_layer_id != 0:
            layer = self.containing_comp.layers_by_id.get(self._matte_layer_id)
            if isinstance(layer, AVLayer):
                return layer
            return None
        # Pre-2023 positional fallback: matte is the layer directly above
        if self.has_track_matte:
            idx = self.index
            if idx > 0:
                layers = self.containing_comp.layers
                above = layers[idx - 1]
                if isinstance(above, AVLayer):
                    return above
        return None

    @property
    def auto_name(self) -> str:
        """Fall back to source name, then empty string."""
        if self.source is not None:
            return self.source.name
        return self._auto_name or ""

    @property
    def is_name_from_source(self) -> bool:
        """
        True if the layer has no expressly set name, but contains a named source.

        In this case, layer.name has the same value as layer.source.name.
        False if the layer has an expressly set name, or if the layer does not
        have a source. Read-only.
        """
        return self.source is not None and not self.is_name_set

    # ------------------------------------------------------------------
    # Mutation methods
    # ------------------------------------------------------------------

    def _re_enable_matte(self, matte: AVLayer) -> None:
        """Re-enable `matte` if no other layer in the comp uses it."""
        for layer in self.containing_comp.av_layers:
            if layer is not self and layer._matte_layer_id == matte.id:
                return
        matte.enabled = True

    @requires_version(23)
    def set_track_matte(
        self,
        track_matte_layer: AVLayer | None,
        track_matte_type: TrackMatteType | int,
    ) -> None:
        """Sets the track matte layer and type for this layer.
        Passing in `None` to `track_matte_layer` parameter removes
        the track matte. See [remove_track_matte] for another way
        of removing track matte.

        Note:
            Requires AE 23.0+ file format.

        Args:
            track_matte_layer: The layer to use as a track matte,
                or `None` to remove the track matte.
            track_matte_type: The [TrackMatteType][] to apply.
                Passing `NO_TRACK_MATTE` with a non-`None` layer
                is a no-op.

        Raises:
            AttributeError: If the file predates AE 23.0.
            ValueError: If `track_matte_layer` belongs to a
                different composition.
        """
        validate_enum(TrackMatteType)(track_matte_type)
        track_matte_type = TrackMatteType(track_matte_type)
        if track_matte_layer is not None and not isinstance(track_matte_layer, AVLayer):
            raise ValueError("track_matte_layer must be an AVLayer or None.")
        if (
            track_matte_layer is not None
            and track_matte_type == TrackMatteType.NO_TRACK_MATTE
        ):
            return

        if (
            track_matte_layer is not None
            and track_matte_layer.containing_comp is not self.containing_comp
        ):
            raise ValueError("track_matte_layer must belong to the same composition.")

        # Re-enable old matte if it is being replaced
        old_matte = self.track_matte_layer
        if old_matte is not None and old_matte is not track_matte_layer:
            self._re_enable_matte(old_matte)

        self._ldta.track_matte_type = track_matte_type.to_binary()

        if track_matte_layer is not None:
            self._ldta.matte_layer_id = track_matte_layer.id
            track_matte_layer.enabled = False
        else:
            self._ldta.matte_layer_id = 0

    @requires_version(23)
    def remove_track_matte(self) -> None:
        """Remove the track matte layer reference.

        The [track_matte_type][] value is preserved. To also reset
        it, assign `TrackMatteType.NO_TRACK_MATTE` separately.

        Note:
            Requires AE 23.0+ file format.

        Raises:
            AttributeError: If the file predates AE 23.0.
        """

        old_matte = self.track_matte_layer
        self._ldta.matte_layer_id = 0

        if old_matte is not None:
            self._re_enable_matte(old_matte)

    def _refresh_former_null_defaults(self) -> None:
        """Re-derive the transform defaults a null layer had.

        Synthesis gives a null the origin as its Anchor Point and 0 as its
        default Opacity; with a real source the anchor is the source's centre
        and the Opacity defaults to 100. Only a left-out Opacity moves - once
        the user has set one, the value is theirs and a source swap must not
        move it.
        """
        # Circular: synthesis.core imports the layer classes it synthesizes for.
        from ...synthesis.core import follow_source_anchor  # noqa: PLC0415

        transform = self.transform
        if transform is None:
            return
        follow_source_anchor(cast("Property", transform["ADBE Anchor Point"]))

        opacity = cast("Property", transform["ADBE Opacity"])
        opacity.default_value = 100.0
        if not opacity._is_live():
            opacity._cache_value(100.0)

    def replace_source(self, new_source: AVItem, fix_expressions: bool = False) -> None:
        """Replace the source item for this layer.

        Warning:
            Contrary to ExtendScript, if this method is performed
            on a null layer, the layer's `null_layer` attribute
            changes to `False`, making the layer visible
            in comp viewer and renders.

        Args:
            new_source: The new source [AVItem][].
            fix_expressions: Update expressions that reference the
                old source name. Not yet implemented.

        Raises:
            NotImplementedError: If `fix_expressions` is `True`.
            ValueError: If the layer has no source (e.g. shape or
                text layers), if `new_source` is not in the project,
                if `new_source` would create a composition cycle, or
                if the layer is a 3D model layer.
        """
        if fix_expressions:
            raise NotImplementedError("fix_expressions is not yet supported.")

        if self.source is None:
            raise ValueError("layer does not have a source")

        # 3D model layers cannot have their source
        # replaced - AE silently ignores the call but we raise.
        if self._ldta.layer_type == 5:
            raise ValueError("replace_source is not supported on 3D model layers")

        if not isinstance(new_source, AVItem):
            raise ValueError("new_source must be an AVItem.")

        comp = self.containing_comp
        project = comp._project
        if new_source.id not in project.items:
            raise ValueError(
                f"Item {new_source.name!r} (id={new_source.id}) is not in the project."
            )

        if _would_create_cycle(comp, new_source):
            raise ValueError(
                f"Item {new_source.name!r} (id={new_source.id}) "
                "can't be used as a source because it would create "
                "a composition cycle."
            )

        old_source = self.source
        if old_source is not None and hasattr(old_source, "_used_in"):
            _unregister_source_usage(old_source, comp, exclude=self)

        self._source_id = new_source.id
        self._source = new_source

        new_source._used_in.add(comp)

        if self.null_layer:
            self._ldta.null_layer = False
            # A null's Anchor Point default is the origin; with a source it is
            # the source's centre. Refresh the cached default so the model
            # reports what a re-parse of this file will.
            self._refresh_former_null_defaults()
