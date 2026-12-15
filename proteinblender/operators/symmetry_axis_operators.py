"""Operators and live handlers for the draggable symmetry axis handle.

Mirrors ``symmetry_bend_operators.py``: thin Blender-facing wrappers around
``core.symmetry_axis_handle``, plus a ``depsgraph_update_post`` handler that
re-places copies in place as the user drags or rotates the axis handle in the
3D viewport.
"""

from __future__ import annotations

import logging

import bpy
from bpy.app.handlers import persistent
from bpy.props import StringProperty
from bpy.types import Operator

from ..core import assembly as assembly_core
from ..core import (
    symmetry_axes,
    symmetry_axis_handle,
    symmetry_bend,
    symmetry_builder,
)
from ..utils.scene_manager import ProteinBlenderScene, resolve_active_molecule_id
from .assembly_operators import (
    build_generated_symmetry,
    built_symmetry_settings,
    refresh_symmetry_axes,
)

logger = logging.getLogger(__name__)


def _molecule(molecule_id):
    return ProteinBlenderScene.get_instance().molecules.get(molecule_id)


def _active(context, molecule_id=""):
    return _molecule(molecule_id or resolve_active_molecule_id(context) or "")


def _refresh_ui(context):
    for area in getattr(context.screen, "areas", []):
        area.tag_redraw()


def _select_handle(context, handle):
    try:
        if context.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        bpy.ops.object.select_all(action="DESELECT")
    except Exception:
        pass
    try:
        handle.select_set(True)
        context.view_layer.objects.active = handle
    except Exception:
        pass


def _operators_for_settings(molecule, kind: str, settings: dict, depsgraph=None):
    kind = (kind or "C").upper()
    if kind == "H":
        return symmetry_bend.filament_copies(molecule, settings, depsgraph=depsgraph)
    operators = symmetry_bend.build_operators(
        molecule,
        kind,
        depsgraph=depsgraph,
        order=settings["order"],
        count=settings["count"],
        rise=settings["rise"],
        twist=settings["twist"],
        axis=settings["axis"],
        centre=settings["centre"],
        **symmetry_builder.lattice_settings(settings),
    )
    return operators, None


def _apply_axis_from_handle(
    scene,
    molecule,
    handle=None,
    depsgraph=None,
    force: bool = False,
) -> bool:
    """Update ``molecule``'s generated symmetry in place to match ``handle``."""
    kind = symmetry_builder.built_symmetry_kind(molecule)
    if kind is None:
        return False

    built = built_symmetry_settings(scene, molecule)
    read = symmetry_axis_handle.read_axis_and_centre(
        molecule, handle=handle, settings=built, depsgraph=depsgraph)
    if read is None:
        return False
    axis, centre = read

    if not force and not symmetry_axis_handle.axes_differ(
            axis, centre, built["axis"], built["centre"]):
        return False

    updated = dict(built)
    updated["axis"] = axis
    updated["centre"] = centre

    operators, sites = _operators_for_settings(
        molecule, kind, updated, depsgraph=depsgraph)
    if not operators and sites is None:
        return False

    # In place only: safe inside depsgraph, undo, and frame-change handlers.
    if not assembly_core.update_operator_points(molecule, operators, sites):
        return False

    assembly_core.record_build_params(molecule, updated)
    if symmetry_axes.symmetry_axis_objects(molecule):
        symmetry_axes.update_shown_axes_transforms(
            molecule,
            operators,
            centre=centre,
            reference=symmetry_axis_handle.reference_object(molecule, updated),
        )
    return True


class MOLECULE_PB_OT_toggle_symmetry_axis_handle(Operator):
    """Show or hide the draggable, rotatable symmetry axis handle"""

    bl_idname = "molecule.toggle_symmetry_axis_handle"
    bl_label = "Edit Symmetry Axis"
    bl_description = (
        "Show a draggable, rotatable handle on the symmetry axis. Drag (G) or "
        "rotate (R) it in the viewport to reshape the ring or filament live")
    bl_options = {"REGISTER", "UNDO"}

    molecule_id: StringProperty(default="")

    @classmethod
    def description(cls, context, properties):
        mid = getattr(properties, "molecule_id", "") or ""
        molecule = _molecule(mid) if mid else None
        if molecule is not None and symmetry_axis_handle.has_axis_handle(molecule):
            return ("Hide the symmetry axis handle and keep the axis where "
                    "you placed it")
        return cls.bl_description

    def execute(self, context):
        molecule = _active(context, self.molecule_id)
        if molecule is None:
            self.report({"ERROR"}, "No protein selected")
            return {"CANCELLED"}

        if symmetry_axis_handle.has_axis_handle(molecule):
            # Capture any final transform before removing the handle.
            context.view_layer.update()
            _apply_axis_from_handle(context.scene, molecule)
            symmetry_axis_handle.remove_axis_handle(molecule)
            self.report({"INFO"}, "Symmetry axis handle hidden")
            _refresh_ui(context)
            return {"FINISHED"}

        kind = symmetry_builder.built_symmetry_kind(molecule)
        if kind is None:
            self.report({"WARNING"},
                        "Build a generated symmetry before editing its axis")
            return {"CANCELLED"}

        built = built_symmetry_settings(context.scene, molecule)
        handle = symmetry_axis_handle.create_axis_handle(
            molecule, axis=built["axis"], centre=built["centre"], settings=built)
        if handle is None:
            self.report({"ERROR"}, "Could not create the symmetry axis handle")
            return {"CANCELLED"}

        _select_handle(context, handle)
        self.report(
            {"INFO"},
            "Drag (G) or rotate (R) the axis handle; click again when done")
        _refresh_ui(context)
        return {"FINISHED"}


class MOLECULE_PB_OT_select_symmetry_axis_handle(Operator):
    """Select the symmetry axis handle so it can be dragged or rotated"""

    bl_idname = "molecule.select_symmetry_axis_handle"
    bl_label = "Select Axis"
    bl_description = (
        "Select the symmetry axis handle so you can move (G) or rotate (R) it "
        "in the viewport")
    bl_options = {"REGISTER", "UNDO"}

    molecule_id: StringProperty(default="")

    def execute(self, context):
        molecule = _active(context, self.molecule_id)
        if molecule is None:
            self.report({"ERROR"}, "No protein selected")
            return {"CANCELLED"}

        handle = symmetry_axis_handle.get_axis_handle(molecule)
        if handle is None:
            kind = symmetry_builder.built_symmetry_kind(molecule)
            if kind is None:
                self.report({"WARNING"}, "No generated symmetry to select an axis for")
                return {"CANCELLED"}
            built = built_symmetry_settings(context.scene, molecule)
            handle = symmetry_axis_handle.create_axis_handle(
                molecule, axis=built["axis"], centre=built["centre"], settings=built)
            if handle is None:
                self.report({"ERROR"}, "Could not create the symmetry axis handle")
                return {"CANCELLED"}

        _select_handle(context, handle)
        _refresh_ui(context)
        return {"FINISHED"}


class MOLECULE_PB_OT_reset_symmetry_axis(Operator):
    """Reset the symmetry axis direction and center back to default"""

    bl_idname = "molecule.reset_symmetry_axis"
    bl_label = "Reset Axis"
    bl_description = (
        "Reset the symmetry axis direction to (0, 0, 1) and center to "
        "(0, 0, 0)")
    bl_options = {"REGISTER", "UNDO"}

    molecule_id: StringProperty(default="")

    def execute(self, context):
        molecule = _active(context, self.molecule_id)
        if molecule is None:
            self.report({"ERROR"}, "No protein selected")
            return {"CANCELLED"}

        kind = symmetry_builder.built_symmetry_kind(molecule)
        if kind is None:
            self.report({"WARNING"}, "No generated symmetry to reset")
            return {"CANCELLED"}

        from . import symmetry_dialog

        live = symmetry_dialog.live_session()
        live_mol = (symmetry_dialog._molecule(live.get("target_id", ""))
                    if live else None)
        if live_mol == molecule and live.get("source") == "GENERATED":
            # Drive through the open dialog's controls so Cancel restores it.
            context.scene.pb_symmetry_axis = symmetry_axis_handle.DEFAULT_AXIS
            context.scene.pb_symmetry_centre = symmetry_axis_handle.DEFAULT_CENTRE
            self.report({"INFO"}, "Symmetry axis reset to default")
            _refresh_ui(context)
            return {"FINISHED"}

        built = built_symmetry_settings(context.scene, molecule)
        updated = dict(built)
        updated["axis"] = symmetry_axis_handle.DEFAULT_AXIS
        updated["centre"] = symmetry_axis_handle.DEFAULT_CENTRE
        ok, message = build_generated_symmetry(molecule, updated)
        if not ok:
            self.report({"WARNING"}, message)
            return {"CANCELLED"}

        refresh_symmetry_axes(context, molecule)
        self.report({"INFO"}, "Symmetry axis reset to default")
        _refresh_ui(context)
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Following the axis handle live
# ---------------------------------------------------------------------------

_following = False


@persistent
def symmetry_axis_follow_handler(scene, depsgraph):
    """Re-place a built generated symmetry when its axis handle moves or rotates."""
    global _following
    if _following or symmetry_axis_handle.is_follow_suspended():
        return
    from ..core.pose_thumbnail import is_thumbnail_rendering
    if is_thumbnail_rendering():
        return

    moved = {update.id.name for update in depsgraph.updates
             if update.is_updated_transform
             and isinstance(update.id, bpy.types.Object)}
    if not moved:
        return

    try:
        molecules = ProteinBlenderScene.get_instance().molecules
    except Exception:
        return

    _following = True
    try:
        for molecule in list(molecules.values()):
            handle = symmetry_axis_handle.get_axis_handle(molecule)
            if handle is None or handle.name not in moved:
                continue
            _apply_axis_from_handle(
                scene, molecule, handle=handle, depsgraph=depsgraph)
    except Exception:
        logger.exception("could not follow the symmetry axis handle")
    finally:
        _following = False


@persistent
def symmetry_axis_undo_redo_handler(scene):
    """Sync built symmetry copies with any axis handle restored by Undo/Redo."""
    global _following
    if _following or symmetry_axis_handle.is_follow_suspended():
        return
    try:
        molecules = ProteinBlenderScene.get_instance().molecules
    except Exception:
        return

    _following = True
    try:
        if bpy.context and getattr(bpy.context, "view_layer", None) is not None:
            bpy.context.view_layer.update()
        for molecule in list(molecules.values()):
            handle = symmetry_axis_handle.get_axis_handle(molecule)
            if handle is None:
                continue
            _apply_axis_from_handle(scene, molecule, handle=handle, force=True)
    except Exception:
        logger.exception("could not sync symmetry axis after undo/redo")
    finally:
        _following = False


@persistent
def symmetry_axis_frame_handler(scene, depsgraph=None):
    """Follow a keyframed symmetry axis handle during playback and render."""
    global _following
    if _following or symmetry_axis_handle.is_follow_suspended():
        return
    try:
        molecules = ProteinBlenderScene.get_instance().molecules
    except Exception:
        return

    _following = True
    try:
        for molecule in list(molecules.values()):
            if not symmetry_axis_handle.has_keyframes(molecule):
                continue
            _apply_axis_from_handle(scene, molecule, depsgraph=depsgraph)
    except Exception:
        logger.exception("could not follow keyframed symmetry axis")
    finally:
        _following = False


@persistent
def symmetry_axis_load_post(_dummy):
    symmetry_axis_handle.cleanup_orphans()


def register_handlers():
    if symmetry_axis_follow_handler not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(symmetry_axis_follow_handler)
    if symmetry_axis_undo_redo_handler not in bpy.app.handlers.undo_post:
        bpy.app.handlers.undo_post.append(symmetry_axis_undo_redo_handler)
    if symmetry_axis_undo_redo_handler not in bpy.app.handlers.redo_post:
        bpy.app.handlers.redo_post.append(symmetry_axis_undo_redo_handler)
    if symmetry_axis_frame_handler not in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.append(symmetry_axis_frame_handler)
    if symmetry_axis_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(symmetry_axis_load_post)


def unregister_handlers():
    for handler_list, fn in (
        (bpy.app.handlers.depsgraph_update_post, symmetry_axis_follow_handler),
        (bpy.app.handlers.undo_post, symmetry_axis_undo_redo_handler),
        (bpy.app.handlers.redo_post, symmetry_axis_undo_redo_handler),
        (bpy.app.handlers.frame_change_post, symmetry_axis_frame_handler),
        (bpy.app.handlers.load_post, symmetry_axis_load_post),
    ):
        if fn in handler_list:
            handler_list.remove(fn)


CLASSES = (
    MOLECULE_PB_OT_toggle_symmetry_axis_handle,
    MOLECULE_PB_OT_select_symmetry_axis_handle,
    MOLECULE_PB_OT_reset_symmetry_axis,
)
