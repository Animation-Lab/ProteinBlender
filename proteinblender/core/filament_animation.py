"""Keyframing a helical filament: where it is, how it bends, and its numbers.

A built filament is three things a user would animate. Where it stands is
its molecule object's transform, and how it bends is the transforms of its
bend control nodes - both ordinary keyframes Blender plays back on its own.
The third is its numbers: how many subunits, the rise and twist between
them, and how its strands sit. Those are not properties of any datablock
Blender evaluates; they are a recipe the copies were placed from.

So the numbers are kept as animatable properties on the molecule object
(``Object.pb_filament``), keyed like any other, and :func:`follow_animation`
re-places the copies from their value at each frame. It writes into the
point clouds the build already has (``assembly.update_operator_points``) and
creates nothing, which is what makes it safe from a frame-change handler,
during playback and during an animation render alike.

What a filament is built from stays the record on its assembly node
(``assembly.built_build_params``): the dialog reopens on it and Cancel puts
it back. Playing the animation keeps that record on the frame's values, so
Edit Assembly at any frame opens on what is on screen.

A puppet that holds a filament carries its shape the same way: a pose keeps
the bend rig and the numbers (:func:`capture_state`), Apply Pose puts both
back (:func:`apply_state`), and keying the puppet keys both.
"""

from __future__ import annotations

import logging
import math

import bpy
from bpy.app.handlers import persistent
from bpy.props import (CollectionProperty, FloatProperty, IntProperty,
                       PointerProperty, StringProperty)
from bpy.types import PropertyGroup

from . import assembly as assembly_core
from . import bend_rig, subunit_colors, symmetry_bend, symmetry_builder

logger = logging.getLogger(__name__)

#: Where the numbers live on the molecule object.
DATA_PATH = "pb_filament"

#: The build settings that can be keyed, in the order they are listed.
PARAMETERS = ("count", "rise", "twist", "strands", "stagger", "strand_twist",
              "shrink_plus", "shrink_minus")
_WHOLE = {"count", "strands", "shrink_plus", "shrink_minus"}

#: The action group the keys are filed under in the Graph Editor.
GROUP = "Filament"


class PBFilamentParameters(PropertyGroup):
    """A filament's numbers, as keyframes see them. See the module docstring."""

    count: IntProperty(name="Subunits", min=1, max=symmetry_builder.MAX_COUNT,
                       default=10)
    rise: FloatProperty(name="Rise", default=0.0)
    twist: FloatProperty(name="Twist", default=0.0)
    strands: IntProperty(name="Strands", min=1, max=64, default=1)
    stagger: FloatProperty(name="Stagger", default=0.0)
    #: 0 for "evenly round the axis", as on the dialog's control.
    strand_twist: FloatProperty(name="Strand Twist", default=0.0)
    #: Whole subunits off each end of every strand: keyed, a filament
    #: shrinks from its ends.
    shrink_plus: IntProperty(name="Shrink Plus End", min=0,
                             max=symmetry_builder.MAX_COUNT, default=0)
    shrink_minus: IntProperty(name="Shrink Minus End", min=0,
                              max=symmetry_builder.MAX_COUNT, default=0)
    #: Monomers with a color of their own (``core.subunit_colors``).
    colors: CollectionProperty(type=subunit_colors.PBSubunitColor)
    #: Monomers taken out of the drawing, by the eye on their row.
    hidden: CollectionProperty(type=subunit_colors.PBSubunitHidden)
    #: Monomers drawn in a style other than their chain's, by the style field
    #: under the Subunits list.
    styles: CollectionProperty(type=subunit_colors.PBSubunitStyle)
    #: Every monomer, as rows of the Subunits list, and what they were made
    #: from. Rebuilt whenever the lattice changes; never keyed.
    subunits: CollectionProperty(type=subunit_colors.PBSubunitRow)
    subunit_index: IntProperty(default=-1)
    roster_signature: StringProperty()


def is_filament(molecule) -> bool:
    """Whether a molecule has a generated helical assembly built."""
    try:
        return assembly_core.built_assembly_id(molecule) == "generated:H"
    except ReferenceError:
        return False


def _owner(molecule):
    return symmetry_bend.owner_object(molecule)


def write_parameters(molecule) -> bool:
    """Put the filament's built numbers on its object, ready to be keyed."""
    obj = _owner(molecule)
    built = assembly_core.built_build_params(molecule)
    if obj is None or not built:
        return False
    lattice = symmetry_builder.lattice_settings(built)
    values = {
        "count": int(built.get("count", 10)),
        "rise": float(built.get("rise", 0.0)),
        "twist": float(built.get("twist", 0.0)),
        "strands": lattice["strands"],
        "stagger": lattice["stagger"],
        "strand_twist": lattice["strand_twist"] or 0.0,
        **symmetry_builder.shrink_settings(built),
    }
    target = getattr(obj, DATA_PATH)
    for name, value in values.items():
        setattr(target, name, value)
    return True


def keyframe_parameters(molecule, frame: int) -> int:
    """Key every number the filament is built from at ``frame``, and every
    subunit's own color. Returns how many properties were keyed."""
    obj = _owner(molecule)
    if obj is None or not write_parameters(molecule):
        return 0
    keyed = 0
    for name in PARAMETERS:
        if obj.keyframe_insert(data_path=f"{DATA_PATH}.{name}", frame=frame,
                               group=GROUP):
            keyed += 1
    return keyed + subunit_colors.keyframe(molecule, frame)


def delete_parameter_keyframes(obj, frame: int) -> None:
    """Take the numbers' keys at ``frame`` off a filament's object."""
    if obj is None or obj.animation_data is None or obj.animation_data.action is None:
        return
    for name in PARAMETERS:
        try:
            obj.keyframe_delete(data_path=f"{DATA_PATH}.{name}", frame=frame)
        except (RuntimeError, TypeError):
            pass  # not keyed at that frame
    subunit_colors.delete_keyframes(obj, frame)


def parameter_fcurves(obj) -> dict:
    """``{name: fcurve}`` for each of the filament's numbers that is keyed."""
    if obj is None or obj.animation_data is None or obj.animation_data.action is None:
        return {}
    from ..utils.animation import get_fcurves_from_action

    prefix = f"{DATA_PATH}."
    found = {}
    for fcurve in get_fcurves_from_action(obj.animation_data.action,
                                          obj.animation_data):
        if fcurve.data_path.startswith(prefix) and len(fcurve.keyframe_points):
            name = fcurve.data_path[len(prefix):]
            if name in PARAMETERS:
                found[name] = fcurve
    return found


def bend_objects(molecule) -> list:
    """The bend curve and its control nodes: what shapes the filament's path."""
    owner = _owner(molecule)
    curve = bend_rig.get_curve(symmetry_bend.SPEC, owner)
    objects = [curve] if curve is not None else []
    objects.extend(bend_rig.get_nodes(symmetry_bend.SPEC, owner))
    return objects


def _bend_is_animated(molecule) -> bool:
    from ..utils.animation import get_fcurves_from_action

    for obj in bend_objects(molecule):
        animation = obj.animation_data
        if animation is None or animation.action is None:
            continue
        if any(len(fcurve.keyframe_points)
               for fcurve in get_fcurves_from_action(animation.action, animation)):
            return True
    return False


def settings_at(molecule, frame: float):
    """What the filament is built from at ``frame``, or None if not keyed.

    The record, with every keyed number replaced by its value at that frame.
    Read off the F-curves rather than the evaluated property, because an
    animation render evaluates into a depsgraph of its own and leaves the
    object's own value where the viewport last put it.
    """
    obj = _owner(molecule)
    curves = parameter_fcurves(obj)
    built = assembly_core.built_build_params(molecule)
    if not curves or not built:
        return None
    settings = dict(built)
    for name, fcurve in curves.items():
        value = float(fcurve.evaluate(frame))
        if name in _WHOLE:
            value = max(int(math.floor(value + 0.5)),
                        0 if name.startswith("shrink") else 1)
        settings[name] = value
    # 0 between strands is "evenly", as on the dialog's control.
    settings.update(symmetry_builder.lattice_settings(settings))
    settings["count"] = min(int(settings.get("count", 10)), symmetry_builder.MAX_COUNT)
    return settings


def _differs(first: dict, second: dict) -> bool:
    for name in PARAMETERS:
        a, b = first.get(name), second.get(name)
        if a is None or b is None:
            if a != b:
                return True
        elif abs(float(a) - float(b)) > 1e-6:
            return True
    return False


def follow_animation(molecule, frame: float, depsgraph=None) -> bool:
    """Re-place a filament's copies for ``frame``. Returns True if it did.

    Does nothing to a filament with no keyed numbers and no keyed bend. A
    keyed bend is followed here as well as by the drag handler, because a
    frame change is not a drag: the nodes move without anyone touching them.
    """
    if not is_filament(molecule):
        return False
    built = assembly_core.built_build_params(molecule)
    if not built:
        return False
    wanted = settings_at(molecule, frame)
    bent = _bend_is_animated(molecule)
    changed = wanted is not None and _differs(wanted, built)
    if not changed and not bent:
        return False

    settings = wanted if wanted is not None else built
    operators, sites = symmetry_bend.filament_copies(molecule, settings, depsgraph)
    if not assembly_core.update_operator_points(molecule, operators, sites):
        return False
    if changed:
        assembly_core.record_build_params(molecule, dict(settings))
    return True


# --------------------------------------------------------------------------
# Poses
# --------------------------------------------------------------------------

def filaments_drawn_by(objects) -> list:
    """The filaments whose molecule or domain objects are among ``objects``.

    A puppet holds a filament through its chains, so this is how a pose or a
    puppet keyframe finds the filaments it has to carry.
    """
    from ..utils.scene_manager import ProteinBlenderScene

    names = {obj.name for obj in objects if obj is not None}
    found = []
    for molecule in ProteinBlenderScene.get_instance().molecules.values():
        try:
            if not is_filament(molecule):
                continue
            drawn = [getattr(d, "object", None) for d in molecule.domains.values()]
            drawn.append(_owner(molecule))
        except ReferenceError:
            continue
        if any(obj is not None and obj.name in names for obj in drawn):
            found.append(molecule)
    return found


def capture_state(molecule):
    """A filament's shape as plain data: its numbers and its bend rig.

    The rig is kept as each object's own transform (``matrix_basis``): the
    curve hangs off the molecule object and its nodes off the curve, so the
    shape comes back wherever the filament or its puppet has moved since.
    """
    built = assembly_core.built_build_params(molecule)
    if not built or not write_parameters(molecule):
        return None
    numbers = getattr(_owner(molecule), DATA_PATH)
    return {
        "numbers": {name: getattr(numbers, name) for name in PARAMETERS},
        "rig": {obj.name: [list(row) for row in obj.matrix_basis]
                for obj in bend_objects(molecule)},
    }


def apply_state(molecule, state) -> bool:
    """Put a filament back in a captured shape. Returns True if it was."""
    from mathutils import Matrix

    if not state or not is_filament(molecule):
        return False
    rig = {obj.name: obj for obj in bend_objects(molecule)}
    for name, matrix in (state.get("rig") or {}).items():
        obj = rig.get(name)
        if obj is not None:
            obj.matrix_basis = Matrix(matrix)
    bpy.context.view_layer.update()

    built = assembly_core.built_build_params(molecule)
    if not built:
        return False
    settings = dict(built)
    settings.update(state.get("numbers") or {})
    settings.update(symmetry_builder.lattice_settings(settings))
    operators, sites = symmetry_bend.filament_copies(molecule, settings)
    if not assembly_core.update_operator_points(molecule, operators, sites):
        return False
    assembly_core.record_build_params(molecule, settings)
    write_parameters(molecule)
    return True


#: Re-entrancy guard: writing the point clouds tags the depsgraph again.
_following = False


@persistent
def filament_frame_change(scene, depsgraph=None):
    """Bring every keyframed filament to the frame now showing."""
    global _following
    if _following:
        return
    from .pose_thumbnail import is_thumbnail_rendering
    if is_thumbnail_rendering():
        return
    try:
        from ..utils.scene_manager import ProteinBlenderScene
        molecules = list(ProteinBlenderScene.get_instance().molecules.values())
    except Exception:
        return
    _following = True
    try:
        frame = scene.frame_current + scene.frame_subframe
        for molecule in molecules:
            try:
                follow_animation(molecule, frame, depsgraph)
                subunit_colors.follow(molecule, frame)
            except ReferenceError:
                continue
    except Exception:
        # A handler that raises is one Blender disables for the session.
        logger.exception("could not follow the filament animation")
    finally:
        _following = False


def register():
    for cls in subunit_colors.CLASSES:
        bpy.utils.register_class(cls)
    bpy.utils.register_class(PBFilamentParameters)
    bpy.types.Object.pb_filament = PointerProperty(type=PBFilamentParameters)
    if filament_frame_change not in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.append(filament_frame_change)
    for name, handler in subunit_colors.HANDLERS:
        handlers = getattr(bpy.app.handlers, name)
        if handler not in handlers:
            handlers.append(handler)


def unregister():
    if filament_frame_change in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.remove(filament_frame_change)
    for name, handler in subunit_colors.HANDLERS:
        handlers = getattr(bpy.app.handlers, name)
        if handler in handlers:
            handlers.remove(handler)
    subunit_colors.clear_overlays()
    if hasattr(bpy.types.Object, "pb_filament"):
        del bpy.types.Object.pb_filament
    for cls in (PBFilamentParameters, *reversed(subunit_colors.CLASSES)):
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass
