"""Properties > Scene panels for Agent Simulation.

* ``PB_PT_agent_simulation`` (``bl_order = 7``): the whole experiment - cast,
  box, run settings, readiness and bake results. Before opt-in it is a title
  and one ``Create Agent Simulation`` button.
* ``PB_PT_dock_edit_banner`` (``bl_order = -1``): the always-visible way out of
  Dock Edit Mode, drawn only while ``scene.pb_dock_edit.active``.

NOTE: no postponed (future) annotations in files defining Panels.
"""

import json

import bpy
from bpy.types import Panel

from .props import dock_edit, settings


def _json_list(text):
    if not text:
        return []
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return []
    return [str(x) for x in data] if isinstance(data, list) else []


def _wrap(layout, text, width=48, icon='NONE'):
    words = text.split()
    line = ""
    first = True
    for word in words:
        if line and len(line) + len(word) + 1 > width:
            layout.label(text=line, icon=icon if first else 'BLANK1')
            first = False
            line = word
        else:
            line = f"{line} {word}".strip()
    if line:
        layout.label(text=line, icon=icon if first else 'BLANK1')


def _readiness(scene):
    try:
        from . import bake
        return list(bake.readiness_problems(scene) or [])
    except Exception as exc:  # bake not available yet / failed: say so, never crash
        return [f"Readiness check unavailable: {exc}"] if not isinstance(exc, ImportError) else []


def _out_of_date(scene, s):
    if not s.signature:
        return False
    try:
        from . import bake
        return bake.compute_signature(scene) != s.signature
    except Exception:
        return False


def _find_pose(scene, uid):
    for pose in getattr(scene, "pose_library", ()):
        if pose.uid == uid:
            return pose
    return None


# ---------------------------------------------------------------------------
# Agent Simulation panel
# ---------------------------------------------------------------------------
class PB_PT_agent_simulation(Panel):
    bl_label = "Agent Simulation"
    bl_idname = "PB_PT_agent_simulation"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "scene"
    bl_options = {'HIDE_HEADER', 'HEADER_LAYOUT_EXPAND'}
    bl_order = 7

    @classmethod
    def poll(cls, context):
        return getattr(context.scene, "pb_agent_sim", None) is not None

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        s = settings(scene)
        main = layout.box()

        if not s.created:
            main.label(text="Agent Simulation", icon='FORCE_BROWNIAN')
            row = main.row()
            row.scale_y = 1.3
            row.operator("pb_sim.create_simulation", text="Create Agent Simulation", icon='ADD')
            return

        editing = dock_edit(scene).active
        header = main.row(align=True)
        header.label(text="Agent Simulation", icon='FORCE_BROWNIAN')
        header.operator("pb_sim.open_brain_editor", text="Open Brain Editor", icon='NODETREE')

        self._draw_cast(main, scene, s, editing)
        self._draw_box(main, s)
        self._draw_run(main, s)
        self._draw_readiness(main, scene, s)
        self._draw_simulate(main, scene, s, editing)

    # -- cast ---------------------------------------------------------------
    def _draw_cast(self, layout, scene, s, editing):
        box = layout.box()
        box.label(text="Cast", icon='COMMUNITY')
        if not len(s.cast):
            box.label(text="No agents yet - select puppets and add them", icon='INFO')
        else:
            heads = box.row()
            heads.scale_y = 0.7
            split = heads.split(factor=0.36)
            split.label(text="Agent")
            sub = split.split(factor=0.5)
            sub.label(text="Count")
            sub.label(text="Speed")
        for item in s.cast:
            row = box.row(align=True)
            split = row.split(factor=0.36, align=True)
            name_row = split.row(align=True)
            if item.is_derived_product:
                name_row.label(text=item.name, icon='EXPERIMENTAL')
            else:
                name_row.prop(item, "name", text="")
            nums = split.split(factor=0.5, align=True)
            if item.is_derived_product:
                nums.label(text="product")
            else:
                nums.prop(item, "count", text="")
            nums.prop(item, "mobility", text="")
            if item.brain is not None:
                op = row.operator("pb_sim.edit_brain", text="Edit Brain", icon='NODETREE')
            else:
                op = row.operator("pb_sim.edit_brain", text="Diffuse only", icon='FORCE_BROWNIAN')
            op.cast_uid = item.uid
            sub = row.row(align=True)
            sub.enabled = not editing
            sub.operator("pb_sim.remove_cast", text="", icon='X').cast_uid = item.uid
        row = box.row()
        row.enabled = not editing
        row.operator("pb_sim.add_selected_puppets", text="Add Selected Puppets", icon='ADD')

    # -- box ----------------------------------------------------------------
    def _draw_box(self, layout, s):
        box = layout.box()
        box.label(text="Bounding Box", icon='MESH_CUBE')
        if s.box is None:
            box.alert = True
            box.label(text="Simulation Box was deleted", icon='ERROR')
            box.alert = False
            box.operator("pb_sim.box_action", text="Fit Selection", icon='SHADING_BBOX').action = 'FIT_SELECTION'
            return
        col = box.column(align=True)
        col.prop(s, "box_size_nm", text="")
        row = box.row(align=True)
        row.prop(s, "box_uniform", toggle=True)
        row.prop(s, "wall_mode", text="")
        grid = box.grid_flow(row_major=True, columns=2, even_columns=True, align=True)
        grid.operator("pb_sim.box_action", text="Fit Selection", icon='SHADING_BBOX').action = 'FIT_SELECTION'
        grid.operator("pb_sim.box_action", text="Fit Camera", icon='CAMERA_DATA').action = 'FIT_CAMERA'
        grid.operator("pb_sim.box_action", text="Sit on Membrane", icon='MOD_FLUIDSIM').action = 'SIT_ON_MEMBRANE'
        grid.operator("pb_sim.box_action", text="Preview Placement", icon='HIDE_OFF').action = 'PREVIEW_PLACEMENT'
        if s.placement_summary:
            row = box.row()
            row.alert = not s.placement_ok
            row.label(text=s.placement_summary, icon='CHECKMARK' if s.placement_ok else 'ERROR')

    # -- run settings -------------------------------------------------------
    def _draw_run(self, layout, s):
        box = layout.box()
        box.label(text="Run Settings", icon='PREFERENCES')
        col = box.column(align=True)
        row = col.row(align=True)
        row.prop(s, "frame_start")
        row.prop(s, "frames")
        row = col.row(align=True)
        row.prop(s, "ns_per_frame")
        row.prop(s, "seed")
        row = box.row(align=True)
        row.prop(s, "skip_idle_wait", toggle=True)
        row.prop(s, "hide_originals", toggle=True)
        row = box.row(align=True)
        row.prop(s, "chemistry_clock_enabled")
        if s.chemistry_clock_enabled:
            row.prop(s, "chemistry_ms_per_frame")

    # -- readiness ----------------------------------------------------------
    def _draw_readiness(self, layout, scene, s):
        problems = _readiness(scene)
        if not problems:
            return
        box = layout.box()
        box.alert = True
        box.label(text="Before you simulate", icon='ERROR')
        col = box.column(align=True)
        for text in problems[:10]:
            _wrap(col, text, icon='DOT')
        if len(problems) > 10:
            col.label(text=f"\u2026and {len(problems) - 10} more")

    # -- simulate / results -------------------------------------------------
    def _draw_simulate(self, layout, scene, s, editing):
        baked = bool(s.signature) or s.output_collection is not None
        row = layout.row(align=True)
        row.scale_y = 1.4
        row.enabled = not editing
        row.operator("pb_sim.simulate", text="Simulate Again" if baked else "Simulate", icon='PLAY')
        if baked:
            row.operator("pb_sim.clear", text="Clear", icon='TRASH')
        if editing:
            layout.label(text="Finish or cancel Dock Edit first", icon='INFO')
        if baked and _out_of_date(scene, s):
            warn = layout.row()
            warn.alert = True
            warn.label(text="Out of date \u2014 Simulate Again", icon='ERROR')
        if s.summary:
            box = layout.box()
            box.label(text="Last Run", icon='INFO')
            col = box.column(align=True)
            col.scale_y = 0.85
            for line in s.summary.splitlines()[:12]:
                if line.strip():
                    _wrap(col, line)
            warnings = _json_list(s.warnings_json)
            for text in warnings[:6]:
                _wrap(col, text, icon='ERROR')
            box.operator("pb_sim.estimate_wait", text="Estimate Wait", icon='TIME')


# ---------------------------------------------------------------------------
# Dock Edit banner
# ---------------------------------------------------------------------------
_HEAL_PENDING = {"scheduled": False}


def _schedule_self_heal(scene_name):
    """Cancel a Dock Edit whose pose vanished - from a timer, never in draw."""
    if _HEAL_PENDING["scheduled"]:
        return
    _HEAL_PENDING["scheduled"] = True

    def run():
        _HEAL_PENDING["scheduled"] = False
        scene = bpy.data.scenes.get(scene_name)
        if scene is None:
            return None
        state = dock_edit(scene)
        if not state.active or not state.pose_uid or _find_pose(scene, state.pose_uid) is not None:
            return None
        try:
            from . import docking
            docking.cancel_dock_edit(scene)
        except Exception as exc:
            print(f"ProteinBlender: could not cancel orphaned Dock Edit: {exc}")
            state.active = False
        return None

    bpy.app.timers.register(run, first_interval=0.0)


class PB_PT_dock_edit_banner(Panel):
    bl_label = "Dock Edit"
    bl_idname = "PB_PT_dock_edit_banner"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "scene"
    bl_options = {'HIDE_HEADER'}
    bl_order = -1

    @classmethod
    def poll(cls, context):
        scene = context.scene
        state = getattr(scene, "pb_dock_edit", None)
        if state is None or not state.active:
            return False
        if state.pose_uid and _find_pose(scene, state.pose_uid) is None:
            _schedule_self_heal(scene.name)
        return True

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        state = dock_edit(scene)
        pose = _find_pose(scene, state.pose_uid) if state.pose_uid else None
        box = layout.box()
        if state.pose_uid and pose is None:
            box.alert = True
            box.label(text="The dock pose was deleted - closing Dock Edit", icon='ERROR')
            return

        title = pose.name if pose is not None else "New dock"
        box.label(text=f"Editing dock: {title}", icon='ORIENTATION_GIMBAL')

        row = box.row(align=True)
        row.prop(state, "move_mode", expand=True)

        row = box.row(align=True)
        row.operator("pb_sim.dock_action", text="Face to Face", icon='SNAP_FACE').action = 'FACE_TO_FACE'
        row.operator("pb_sim.dock_action", text="Fit from Complex", icon='IMPORT').action = 'FIT_FROM_COMPLEX'

        col = box.column(align=True)
        col.prop(state, "twist_deg", text="Twist (\u00b0)")
        col.prop(state, "gap_nm", text="Gap (nm)")
        box.prop(state, "lock_partner")

        diag = box.box()
        clash = diag.row()
        clash.alert = state.live_clashes > 0
        clash.label(text=f"Clashes: {state.live_clashes}",
                    icon='ERROR' if state.live_clashes else 'CHECKMARK')
        status = state.live_status or (
            f"{state.live_offset_nm:.2f} nm, {state.live_rot_deg:.0f}\u00b0")
        line = diag.row()
        line.alert = not state.live_passes and bool(state.live_status)
        line.label(text=status, icon='CHECKMARK' if state.live_passes else 'INFO')

        row = box.row(align=True)
        row.operator("pb_sim.dock_action", text="Preview Worst Case", icon='HIDE_OFF',
                     depress=state.previewing_worst_case).action = 'PREVIEW_WORST'
        row.operator("pb_sim.dock_action", text="New Pose from This", icon='ADD').action = 'NEW_POSE'

        row = box.row(align=True)
        row.scale_y = 1.4
        row.operator("pb_sim.dock_action", text="Save Dock", icon='CHECKMARK').action = 'SAVE'
        row.operator("pb_sim.dock_action", text="Cancel", icon='CANCEL').action = 'CANCEL'


CLASSES = (
    PB_PT_dock_edit_banner,
    PB_PT_agent_simulation,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        if getattr(cls, "is_registered", False):
            bpy.utils.unregister_class(cls)
