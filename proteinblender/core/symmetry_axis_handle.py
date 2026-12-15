"""Draggable, rotatable symmetry axis handle for generated assemblies.

A generated symmetry (Cyclic, Dihedral, or Helical) rotates copies about an
axis direction passing through a centre point in canonical PDB space. Many
deposited monomers (like 1ATN chain A) sit far from the file's coordinate
origin, so rotating about ``(0, 0, 0)`` puts copies on a wide ring with gaps
between them.

This module provides a non-renderable viewport handle -- an Empty carrying a
non-selectable guide curve along its local ``+Z`` axis, parented to the
assembly's reference object -- so the user can grab (``G``) and rotate (``R``)
the symmetry axis directly in 3D space while the copies follow live.

Because the handle is parented to the reference object (the protein, or the
chosen chain/domain) with an identity parent inverse, moving or rotating the
whole protein moves the handle rigidly with it without changing ``axis`` or
``centre``; only moving/rotating the handle *relative* to its parent changes
the symmetry.
"""

from __future__ import annotations

from contextlib import contextmanager
import logging
from typing import Optional, Sequence, Tuple

import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector

logger = logging.getLogger(__name__)

#: MolecularNodes stores structures at 1/100 scale (1 Angstrom = 0.01 BU).
WORLD_SCALE = 0.01

DEFAULT_AXIS = (0.0, 0.0, 1.0)
DEFAULT_CENTRE = (0.0, 0.0, 0.0)

#: Custom property keys identifying the handle and its visual guide line.
#: Kept distinct from bend_rig and renderable symmetry_axes objects so none of
#: their orphan sweeps or clear calls collide.
HANDLE_PROP = "pb_symmetry_axis_handle"
LINE_PROP = "pb_symmetry_axis_line"
OWNER_PROP = "pb_symmetry_axis_owner"
IS_HANDLE_PROP = "pb_is_symmetry_axis_handle"
IS_LINE_PROP = "pb_is_symmetry_axis_line"

HANDLE_SUFFIX = "_SymmetryAxis"
LINE_SUFFIX = "_SymmetryAxisLine"

_suspend_depth = 0


@contextmanager
def suspend_follow():
    """Suppress live depsgraph callbacks while placing the handle in code."""
    global _suspend_depth
    _suspend_depth += 1
    try:
        yield
    finally:
        _suspend_depth -= 1


def is_follow_suspended() -> bool:
    return _suspend_depth > 0


# ---------------------------------------------------------------------------
# Lookups
# ---------------------------------------------------------------------------

def owner_object(molecule):
    """The molecule object that owns the handle property."""
    try:
        return molecule.object
    except (AttributeError, ReferenceError):
        return None


def reference_object(molecule, settings: Optional[dict] = None):
    """The object whose local space the assembly's copies live in.

    For a whole-protein build that is ``molecule.object``; for a chain or
    domain build it is the primary target object (so moving that chain on its
    own carries its symmetry axis with it).
    """
    from . import assembly as assembly_core

    params = settings if settings is not None else (
        assembly_core.built_build_params(molecule) or {})
    source_id = params.get("source_item_id", getattr(molecule, "identifier", ""))
    if source_id and source_id != getattr(molecule, "identifier", ""):
        from .outliner_targets import resolve_target
        source_mol, targets = resolve_target(source_id)
        if source_mol == molecule and targets:
            return targets[0]

    owner = owner_object(molecule)
    if owner is not None:
        return owner
    for domain in getattr(molecule, "domains", {}).values():
        obj = getattr(domain, "object", None)
        if obj is not None:
            return obj
    return None


def is_axis_handle(obj) -> bool:
    try:
        return obj is not None and bool(obj.get(IS_HANDLE_PROP, False))
    except ReferenceError:
        return False


def get_axis_handle(molecule):
    """The live axis handle Empty for ``molecule``, or None."""
    owner = owner_object(molecule)
    if owner is None:
        return None
    name = owner.get(HANDLE_PROP)
    if not name:
        return None
    handle = bpy.data.objects.get(name)
    if handle is None or not is_axis_handle(handle):
        return None
    if not handle.users_collection:
        return None
    return handle


def get_axis_line(handle):
    """The non-selectable guide curve parented to ``handle``, or None."""
    if handle is None:
        return None
    name = handle.get(LINE_PROP)
    if not name:
        return None
    line = bpy.data.objects.get(name)
    if line is None or not line.get(IS_LINE_PROP, False):
        return None
    return line


def has_axis_handle(molecule) -> bool:
    return get_axis_handle(molecule) is not None


def molecule_for_handle(handle_obj, scene_molecules):
    """Which molecule owns ``handle_obj``, given the live registry."""
    if not is_axis_handle(handle_obj):
        return None
    for molecule in scene_molecules.values():
        if get_axis_handle(molecule) == handle_obj:
            return molecule
    return None


def has_keyframes(molecule) -> bool:
    """True if the axis handle carries any keyframes."""
    handle = get_axis_handle(molecule)
    if handle is None:
        return False
    animation = handle.animation_data
    if animation is None or animation.action is None:
        return False
    from ..utils.animation import get_fcurves_from_action
    return any(len(fc.keyframe_points) > 0
               for fc in get_fcurves_from_action(animation.action, animation))


# ---------------------------------------------------------------------------
# Coordinate conversions
# ---------------------------------------------------------------------------

def _unit_vector(axis: Sequence[float]) -> Vector:
    vec = Vector(tuple(float(v) for v in axis))
    if vec.length < 1e-9:
        return Vector(DEFAULT_AXIS)
    return vec.normalized()


def _rotation_for_axis(axis: Sequence[float]) -> Quaternion:
    """Quaternion rotating local ``+Z`` onto ``axis``."""
    target = _unit_vector(axis)
    z_axis = Vector((0.0, 0.0, 1.0))
    if z_axis.dot(target) < -0.999999:
        return Quaternion((0.0, 1.0, 0.0, 0.0))
    return z_axis.rotation_difference(target)


def axes_differ(first_axis: Sequence[float], first_centre: Sequence[float],
                second_axis: Sequence[float], second_centre: Sequence[float],
                axis_tol: float = 1e-4, centre_tol: float = 1e-3) -> bool:
    """Whether two ``(axis, centre)`` pairs differ meaningfully."""
    a1 = _unit_vector(first_axis)
    a2 = _unit_vector(second_axis)
    if (a1 - a2).length > axis_tol:
        return True
    c1 = np.asarray(first_centre, dtype=float)
    c2 = np.asarray(second_centre, dtype=float)
    return float(np.linalg.norm(c1 - c2)) > centre_tol


def read_axis_and_centre(
    molecule,
    handle=None,
    settings: Optional[dict] = None,
    depsgraph=None,
) -> Optional[Tuple[Tuple[float, float, float], Tuple[float, float, float]]]:
    """Read ``(axis, centre_in_angstrom)`` in canonical PDB space from ``handle``.

    Returns ``None`` if no handle or reference object exists or the reference
    transform is singular.
    """
    from . import domain_space

    handle = handle if handle is not None else get_axis_handle(molecule)
    ref = reference_object(molecule, settings=settings)
    if handle is None or ref is None:
        return None

    handle_eval = handle
    ref_eval = ref
    if depsgraph is not None:
        try:
            handle_eval = handle.evaluated_get(depsgraph)
            ref_eval = ref.evaluated_get(depsgraph)
        except (ReferenceError, RuntimeError):
            pass

    try:
        rel = ref_eval.matrix_world.inverted() @ handle_eval.matrix_world
    except ValueError:
        return None

    pivot = domain_space.get_pivot(ref)
    c_bu = rel.translation + pivot
    centre = (
        float(c_bu.x) / WORLD_SCALE,
        float(c_bu.y) / WORLD_SCALE,
        float(c_bu.z) / WORLD_SCALE,
    )

    direction = rel.to_3x3() @ Vector((0.0, 0.0, 1.0))
    if direction.length < 1e-9:
        direction = Vector(DEFAULT_AXIS)
    else:
        direction.normalize()
    axis = (float(direction.x), float(direction.y), float(direction.z))
    return axis, centre


def place_handle(
    molecule,
    handle,
    axis: Sequence[float] = DEFAULT_AXIS,
    centre: Sequence[float] = DEFAULT_CENTRE,
    settings: Optional[dict] = None,
) -> bool:
    """Position and orient ``handle`` so it matches ``(axis, centre)`` exactly."""
    from . import domain_space

    ref = reference_object(molecule, settings=settings)
    if handle is None or ref is None:
        return False

    target_axis = _unit_vector(axis)
    pivot = domain_space.get_pivot(ref)
    target_loc = Vector(tuple(float(c) * WORLD_SCALE for c in centre)) - pivot

    with suspend_follow():
        if handle.parent != ref:
            handle.parent = ref
            handle.matrix_parent_inverse = Matrix.Identity(4)

        current_z = (handle.matrix_basis.to_3x3() @ Vector((0.0, 0.0, 1.0)))
        if current_z.length < 1e-9 or (current_z.normalized() - target_axis).length > 1e-5:
            handle.rotation_mode = "XYZ"
            handle.rotation_euler = _rotation_for_axis(target_axis).to_euler("XYZ")

        handle.location = target_loc
        handle.scale = (1.0, 1.0, 1.0)
    return True


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------

def _collection_for(obj):
    if obj is not None:
        for collection in obj.users_collection:
            return collection
    return bpy.context.scene.collection


def _handle_extent(molecule) -> Tuple[float, float]:
    """``(line_length, empty_size)`` sized comfortably to the structure."""
    from . import symmetry_axes

    length = max(symmetry_axes._structure_extent(molecule), 0.5)
    display_size = min(max(length * 0.14, 0.12), 0.5)
    return length, display_size


def _create_guide_line(handle, owner, length: float, collection):
    """Non-renderable, non-selectable line along the handle's local Z axis."""
    name = f"{owner.name}{LINE_SUFFIX}"
    existing = bpy.data.objects.get(name)
    if existing is not None:
        _remove_object_and_data(existing)

    curve_data = bpy.data.curves.new(name, type="CURVE")
    curve_data.dimensions = "3D"
    curve_data.bevel_depth = max(length * 0.005, 0.004)
    curve_data.bevel_resolution = 2
    curve_data.use_fill_caps = True

    spline = curve_data.splines.new("POLY")
    spline.points.add(1)
    half = length / 2.0
    spline.points[0].co = (0.0, 0.0, -half, 1.0)
    spline.points[1].co = (0.0, 0.0, half, 1.0)

    line_obj = bpy.data.objects.new(name, curve_data)
    line_obj[IS_LINE_PROP] = True
    line_obj[OWNER_PROP] = owner.name
    line_obj.hide_render = True
    line_obj.hide_select = True
    line_obj.show_in_front = True
    line_obj.color = (1.0, 0.75, 0.0, 1.0)

    collection.objects.link(line_obj)
    line_obj.parent = handle
    line_obj.matrix_parent_inverse = Matrix.Identity(4)
    line_obj.location = (0.0, 0.0, 0.0)
    return line_obj


def _remove_object_and_data(obj) -> None:
    if obj is None:
        return
    data = getattr(obj, "data", None)
    obj_type = getattr(obj, "type", None)
    try:
        bpy.data.objects.remove(obj, do_unlink=True)
    except ReferenceError:
        return
    if data is not None and getattr(data, "users", 0) == 0:
        if obj_type == "CURVE":
            try:
                bpy.data.curves.remove(data)
            except ReferenceError:
                pass


def create_axis_handle(
    molecule,
    axis: Sequence[float] = DEFAULT_AXIS,
    centre: Sequence[float] = DEFAULT_CENTRE,
    settings: Optional[dict] = None,
):
    """Create (or reposition) the draggable axis handle for ``molecule``."""
    owner = owner_object(molecule)
    ref = reference_object(molecule, settings=settings)
    if owner is None or ref is None:
        return None

    cleanup_orphans()

    handle = get_axis_handle(molecule)
    length, display_size = _handle_extent(molecule)
    collection = _collection_for(ref)

    with suspend_follow():
        if handle is None:
            stale_name = owner.get(HANDLE_PROP)
            if stale_name:
                stale = bpy.data.objects.get(stale_name)
                if stale is not None:
                    _remove_object_and_data(get_axis_line(stale))
                    _remove_object_and_data(stale)

            name = f"{owner.name}{HANDLE_SUFFIX}"
            existing = bpy.data.objects.get(name)
            if existing is not None and is_axis_handle(existing):
                _remove_object_and_data(get_axis_line(existing))
                _remove_object_and_data(existing)

            handle = bpy.data.objects.new(name, None)
            handle.empty_display_type = "ARROWS"
            handle.empty_display_size = display_size
            handle.show_in_front = True
            handle.hide_render = True
            handle.hide_select = False
            handle.color = (1.0, 0.75, 0.0, 1.0)
            handle[IS_HANDLE_PROP] = True
            handle[OWNER_PROP] = owner.name
            collection.objects.link(handle)
            owner[HANDLE_PROP] = handle.name

        if get_axis_line(handle) is None:
            line_obj = _create_guide_line(handle, owner, length, collection)
            handle[LINE_PROP] = line_obj.name

    place_handle(molecule, handle, axis=axis, centre=centre, settings=settings)
    return handle


def sync_axis_handle(molecule, settings: Optional[dict] = None) -> bool:
    """Keep an existing axis handle in step with what is built, or remove it."""
    from . import assembly as assembly_core
    from . import symmetry_builder

    handle = get_axis_handle(molecule)
    if handle is None:
        return False

    if symmetry_builder.built_symmetry_kind(molecule) is None:
        remove_axis_handle(molecule)
        return False

    params = settings if settings is not None else (
        assembly_core.built_build_params(molecule) or {})
    axis = params.get("axis", DEFAULT_AXIS)
    centre = params.get("centre", DEFAULT_CENTRE)
    return place_handle(molecule, handle, axis=axis, centre=centre, settings=params)


def remove_axis_handle(molecule) -> bool:
    """Delete the axis handle and its guide line, keeping the built symmetry."""
    owner = owner_object(molecule)
    if owner is None:
        return False

    removed = False
    name = owner.get(HANDLE_PROP)
    if name:
        handle = bpy.data.objects.get(name)
        if handle is not None:
            line = get_axis_line(handle)
            if line is not None:
                _remove_object_and_data(line)
            _remove_object_and_data(handle)
            removed = True
        if HANDLE_PROP in owner:
            del owner[HANDLE_PROP]

    # Sweep any stray guide line left behind if the user deleted the handle
    # directly in the viewport.
    for obj in list(bpy.data.objects):
        if obj.get(IS_LINE_PROP, False) and obj.get(OWNER_PROP) == owner.name:
            _remove_object_and_data(obj)
            removed = True

    return removed


def cleanup_orphans() -> int:
    """Remove axis handles and guide lines whose owner or handle is gone."""
    removed = 0
    for obj in list(bpy.data.objects):
        try:
            is_handle = bool(obj.get(IS_HANDLE_PROP, False))
            is_line = bool(obj.get(IS_LINE_PROP, False))
        except ReferenceError:
            continue
        if not is_handle and not is_line:
            continue

        owner_name = obj.get(OWNER_PROP) or ""
        owner = bpy.data.objects.get(owner_name) if owner_name else None
        if owner is None:
            if is_handle:
                _remove_object_and_data(get_axis_line(obj))
            _remove_object_and_data(obj)
            removed += 1
            continue

        if is_line:
            parent = obj.parent
            if parent is None or not is_axis_handle(parent) or not parent.users_collection:
                _remove_object_and_data(obj)
                removed += 1
    return removed
