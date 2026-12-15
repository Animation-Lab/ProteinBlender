"""Properties > Scene panels for Agent Simulation.

* ``PB_PT_agent_simulation`` (``bl_order = 7``): the whole experiment - cast,
  box, run settings, readiness and bake results. Before opt-in it is a title
  and one ``Create Agent Simulation`` button.
* ``PB_PT_dock_edit_banner`` (``bl_order = -1``): the always-visible way out of
  Dock Edit Mode, drawn only while ``scene.pb_dock_edit.active``.

NOTE: no postponed (future) annotations in files defining Panels.
"""

import json
import time
from functools import lru_cache

import bpy
from bpy.props import IntProperty
from bpy.types import Operator, Panel

from .props import dock_edit, settings

# Icon used for the simulation everywhere. It must exist in the icon enum of
# every supported Blender (5.0 - 5.2): an unknown icon raises inside draw().
SIM_ICON = 'FORCE_TURBULENCE'

# Expensive panel reads (bake signature, readiness validation) are cached per
# scene for a short time so redraws (mouse-over, scrubbing) never thrash.
_CACHE_TTL_S = 0.75
_DRAW_CACHE = {}


def _cached(key, compute):
    now = time.monotonic()
    hit = _DRAW_CACHE.get(key)
    if hit is not None and now - hit[0] < _CACHE_TTL_S:
        return hit[1]
    value = compute()
    _DRAW_CACHE[key] = (now, value)
    if len(_DRAW_CACHE) > 64:
        for stale in sorted(_DRAW_CACHE, key=lambda k: _DRAW_CACHE[k][0])[:32]:
            _DRAW_CACHE.pop(stale, None)
    return value


def invalidate_draw_cache():
    """Drop cached panel state (call after a bake / clear / edit)."""
    _DRAW_CACHE.clear()
    try:
        from . import brain_tree
        brain_tree.invalidate_draw_caches()
    except Exception:
        pass


@lru_cache(maxsize=32)
def _json_list_cached(text):
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return ()
    return tuple(str(x) for x in data) if isinstance(data, list) else ()


def _json_list(text):
    if not text:
        return []
    return list(_json_list_cached(text))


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


def _compute_readiness(scene):
    try:
        from . import bake
        return tuple(bake.readiness_problems(scene) or ())
    except ImportError:
        return ()
    except Exception as exc:  # failed: say so, never crash the panel
        return (f"Readiness check unavailable: {exc}",)


def _readiness_key(scene):
    try:
        from . import brain_tree
        s = settings(scene)
        return (
            scene.name,
            "readiness",
            brain_tree._GENERATION[0],
            brain_tree._scene_sim_fingerprint(scene),
            tuple(brain_tree._tree_fingerprint(item.brain) for item in s.cast),
        )
    except Exception:
        return (scene.name, "readiness")


def _readiness(scene):
    return list(_cached(_readiness_key(scene), lambda: _compute_readiness(scene)))


def _compute_out_of_date(scene, signature):
    """True / False, or None when the current signature cannot be computed."""
    try:
        from . import bake
        current = bake.compute_signature(scene)
    except Exception:
        return None
    if not current or str(current).startswith("__ERROR__"):
        return None
    return current != signature


def _out_of_date(scene, s):
    """Whether the bake is stale: True, False or None (= Unknown)."""
    if not s.signature:
        return False
    try:
        from . import brain_tree
        state = brain_tree.bake_stale_state(scene)
        if state == brain_tree.STALE_UNKNOWN:
            return None
        if state == brain_tree.STALE_STALE:
            return True
        return False
    except Exception:
        signature = s.signature
        return _cached((scene.name, "stale", signature),
                       lambda: _compute_out_of_date(scene, signature))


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
            main.label(text="Agent Simulation", icon=SIM_ICON)
            row = main.row()
            row.scale_y = 1.3
            row.operator("pb_sim.create_simulation", text="Create Agent Simulation", icon='ADD')
            return

        editing = dock_edit(scene).active
        header = main.row(align=True)
        header.label(text="Agent Simulation", icon=SIM_ICON)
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
            if item.is_derived_product:
                # Products are passive: configuration building discards any
                # brain on derived rows, so offering Edit Brain would lie.
                passive = row.row(align=True)
                passive.enabled = False
                passive.label(text="Passive product", icon='INFO')
            else:
                if item.brain is not None:
                    op = row.operator("pb_sim.edit_brain", text="Edit Brain", icon='NODETREE')
                else:
                    op = row.operator("pb_sim.edit_brain", text="Diffuse only", icon=SIM_ICON)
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
        from . import cache

        has_sim = bool(s.signature) or s.output_collection is not None
        row = layout.row(align=True)
        row.scale_y = 1.4
        row.enabled = not editing
        row.operator("pb_sim.simulate", text="Simulate Again" if has_sim else "Simulate", icon='PLAY')
        if has_sim:
            row.operator("pb_sim.clear", text="Clear", icon='TRASH')

        has_cache = cache.has_cache(scene)
        keys_baked = cache.is_baked_keyframes(scene) if s.output_collection is not None else False
        if s.output_collection is not None and has_cache:
            krow = layout.row(align=True)
            krow.enabled = not editing
            if keys_baked:
                krow.operator(
                    "pb_sim.unbake_keyframes",
                    text="Remove Keyframes (Use Cache)",
                    icon='KEYFRAME',
                )
            else:
                krow.operator(
                    "pb_sim.bake_keyframes",
                    text="Bake Keyframes",
                    icon='KEYFRAME_HLT',
                )

        if editing:
            layout.label(text="Finish or cancel Dock Edit first", icon='INFO')
        stale = _out_of_date(scene, s) if has_sim else False
        if stale is None:
            warn = layout.row()
            warn.alert = True
            warn.label(text="Bake state Unknown \u2014 could not check for changes", icon='QUESTION')
        elif stale:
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
            if s.output_collection is not None:
                if keys_baked:
                    col.label(text="Playback: Baked keyframes", icon='KEYFRAME_HLT')
                elif has_cache:
                    nbytes = cache.cache_size_bytes(scene)
                    if nbytes >= 1024 * 1024:
                        size_str = f"{nbytes / (1024 * 1024):.1f} MB"
                    else:
                        size_str = f"{max(1, round(nbytes / 1024))} KB"
                    col.label(
                        text=f"Playback: Cached ({size_str}, no keyframes)",
                        icon='MEMORY',
                    )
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
        row.enabled = not state.lock_partner
        row.operator("pb_sim.dock_action", text="Face to Face", icon='SNAP_FACE').action = 'FACE_TO_FACE'
        row.operator("pb_sim.dock_action", text="Fit from Complex", icon='IMPORT').action = 'FIT_FROM_COMPLEX'

        col = box.column(align=True)
        col.enabled = not state.lock_partner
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


# ---------------------------------------------------------------------------
# PB Outliner: Simulation section (DP1)
#
# Drawn by PROTEINBLENDER_PT_outliner right below its molecular list. It never
# touches scene.outliner_items, so molecular rows, selection and deletion are
# unaffected. Visibility is collection-level (LayerCollection.hide_viewport in
# the active view layer + Collection.hide_render), so React's per-object
# hide_viewport / hide_render keys keep working while scrubbing and F12
# matches the viewport.
# ---------------------------------------------------------------------------
def _find_layer_collection(layer_collection, collection):
    """The LayerCollection wrapping ``collection`` under ``layer_collection``."""
    if layer_collection is None or collection is None:
        return None
    stack = [layer_collection]
    while stack:
        lc = stack.pop()
        if lc.collection == collection:
            return lc
        stack.extend(lc.children)
    return None


def cast_type_collections(output_collection):
    """``[(cast_uid, display_name, collection)]`` for each per-type child."""
    rows = []
    if output_collection is None:
        return rows
    for child in output_collection.children:
        uid = child.get("pb_sim_cast_uid")
        if uid is None:
            continue
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            continue
        name = child.get("pb_sim_cast_name") or child.name
        rows.append((uid, str(name), child))
    return rows


def _type_collection_for(output_collection, cast_uid):
    for uid, _name, coll in cast_type_collections(output_collection):
        if uid == cast_uid:
            return coll
    return None


def _count_roots(collection):
    """Number of simulated instance roots in ``collection`` (recursive)."""
    count = 0
    for obj in collection.all_objects:
        if ("pb_sim_cast_uid" in obj or "pb_sim_instance_idx" in obj) and (
            obj.parent is None
            or ("pb_sim_cast_uid" not in obj.parent and "pb_sim_instance_idx" not in obj.parent)
        ):
            count += 1
    return count


def _flat_roots_by_type(output_collection):
    """Legacy flat bakes: ``{cast_uid: root_count}`` from tagged roots."""
    counts = {}
    for obj in output_collection.all_objects:
        uid = obj.get("pb_sim_cast_uid")
        if uid is None:
            continue
        parent = obj.parent
        if parent is not None and "pb_sim_cast_uid" in parent:
            continue
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            continue
        counts[uid] = counts.get(uid, 0) + 1
    return counts


def _cast_name(s, uid):
    for item in s.cast:
        if item.uid == uid:
            return item.name
    return f"Agent {uid}"


def _eye(row, collection, layer_coll, cast_uid, enabled=True):
    hidden = False
    if layer_coll is not None:
        hidden = bool(layer_coll.hide_viewport)
    elif collection is not None:
        hidden = bool(collection.hide_render)
    sub = row.row(align=True)
    sub.enabled = enabled and collection is not None
    op = sub.operator("pb_sim.toggle_visibility", text="", emboss=False,
                      icon='HIDE_ON' if hidden else 'HIDE_OFF')
    op.cast_uid = cast_uid


def draw_simulation_outliner(layout, context):
    """Draw the Simulation disclosure section. Returns True if anything drew."""
    scene = context.scene
    s = getattr(scene, "pb_agent_sim", None)
    if s is None:
        return False
    out = s.output_collection
    if not s.created and out is None:
        return False

    view_layer = getattr(context, "view_layer", None)
    root_lc = getattr(view_layer, "layer_collection", None)
    editing = bool(getattr(getattr(scene, "pb_dock_edit", None), "active", False))

    section = layout.column(align=True)
    head = section.row(align=True)
    head.prop(s, "outliner_expanded", text="", emboss=False,
              icon='TRIA_DOWN' if s.outliner_expanded else 'TRIA_RIGHT')
    head.label(text="Simulation", icon=SIM_ICON)
    master_lc = _find_layer_collection(root_lc, out) if out is not None else None
    _eye(head, out, master_lc, -1)
    trash = head.row(align=True)
    trash.enabled = out is not None and not editing
    trash.operator("pb_sim.clear", text="", icon='TRASH', emboss=False)

    if not s.outliner_expanded:
        return True

    rows = []  # (label, collection or None, cast_uid, eye_enabled)
    if out is not None:
        typed = cast_type_collections(out)
        if typed:
            for uid, name, coll in typed:
                rows.append((f"{name} \u00d7{_count_roots(coll)}", coll, uid, True))
        else:
            for uid, n in sorted(_flat_roots_by_type(out).items()):
                rows.append((f"{_cast_name(s, uid)} \u00d7{n}", None, uid, False))
    else:
        for item in s.cast:
            label = (f"{item.name} (product)" if item.is_derived_product
                     else f"{item.name} \u00d7{item.count}")
            rows.append((label, None, item.uid, False))

    if not rows:
        empty = section.row()
        empty.enabled = False
        empty.label(text="No agents yet", icon='BLANK1')
        return True

    for label, coll, uid, eye_enabled in rows:
        row = section.row(align=True)
        row.label(text="", icon='BLANK1')
        row.label(text=label, icon='OUTLINER_COLLECTION' if coll is not None else 'DOT')
        lc = _find_layer_collection(root_lc, coll) if coll is not None else None
        _eye(row, coll, lc, uid, enabled=eye_enabled)
    return True


class PB_OT_sim_toggle_visibility(Operator):
    """Show or hide simulated copies (viewport and render)"""
    bl_idname = "pb_sim.toggle_visibility"
    bl_label = "Toggle Simulation Visibility"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    cast_uid: IntProperty(
        name="Cast UID",
        description="-1 toggles the whole Simulation collection; otherwise one agent type",
        default=-1)

    def execute(self, context):
        scene = context.scene
        s = settings(scene)
        out = s.output_collection
        if out is None:
            self.report({'INFO'}, "Nothing simulated yet")
            return {'CANCELLED'}
        if self.cast_uid < 0:
            coll = out
        else:
            coll = _type_collection_for(out, self.cast_uid)
            if coll is None:
                self.report({'WARNING'}, "That agent type has no collection in this bake")
                return {'CANCELLED'}
        lc = _find_layer_collection(context.view_layer.layer_collection, coll)
        currently_hidden = bool(lc.hide_viewport) if lc is not None else bool(coll.hide_render)
        hide = not currently_hidden
        if lc is not None:
            lc.hide_viewport = hide
        coll.hide_render = hide
        for area in getattr(context.screen, "areas", ()):
            if area.type in {'PROPERTIES', 'VIEW_3D', 'OUTLINER'}:
                area.tag_redraw()
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Dock Edit escape hatch in the 3D Viewport header
# ---------------------------------------------------------------------------
def draw_dock_edit_header(self, context):
    """Save / Cancel in every 3D Viewport header while Dock Edit is active."""
    scene = getattr(context, "scene", None)
    state = getattr(scene, "pb_dock_edit", None)
    if state is None or not state.active:
        return
    layout = self.layout
    layout.separator()
    row = layout.row(align=True)
    row.alert = True
    row.label(text="Dock Edit", icon='ORIENTATION_GIMBAL')
    row.operator("pb_sim.dock_action", text="Save Dock", icon='CHECKMARK').action = 'SAVE'
    row.operator("pb_sim.dock_action", text="Cancel", icon='CANCEL').action = 'CANCEL'


CLASSES = (
    PB_OT_sim_toggle_visibility,
    PB_PT_dock_edit_banner,
    PB_PT_agent_simulation,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    header = getattr(bpy.types, "VIEW3D_HT_header", None)
    if header is not None:
        try:
            header.remove(draw_dock_edit_header)
        except Exception:
            pass
        header.append(draw_dock_edit_header)


def unregister():
    header = getattr(bpy.types, "VIEW3D_HT_header", None)
    if header is not None:
        try:
            header.remove(draw_dock_edit_header)
        except Exception:
            pass
    invalidate_draw_cache()
    for cls in reversed(CLASSES):
        if getattr(cls, "is_registered", False):
            bpy.utils.unregister_class(cls)
