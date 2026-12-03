"""Transactional real-template 3D Dock Edit Mode, GPU overlay, and React(Split) Cut/Partition.

Moves real template puppets directly (never cloning MolecularNodes rigs) behind four
mandatory safety guards:
  1. Full JSON world-matrix + visibility + transform-lock snapshot in ``scene.pb_dock_edit``.
  2. Mutes cast Actions / thermal modifiers and disables auto-keying while active.
  3. Isolates anchor + partner via undo-tracked ``hide_set`` flags (never unlinks collections).
  4. Self-healing ``load_post`` + ``cancel_dock_edit(scene)`` if a pose or puppet is deleted.

NOTE: Postponed annotations are intentionally omitted in this module.
"""

import json
import logging
import math
import uuid

import bpy
from bpy.app.handlers import persistent
import numpy as np
from mathutils import Matrix, Quaternion, Vector

from . import geometry

logger = logging.getLogger(__name__)

# Module-level transient state for live GPU drawing, twist/gap deltas, and worst-case preview.
_DRAW_HANDLER = None
_UPDATING_PARAMS = False
_OVERLAY_STATE = {
    "contact_anchor_bu": Vector((0.0, 0.0, 0.0)),
    "contact_partner_bu": Vector((0.0, 0.0, 0.0)),
    "contact_normal_bu": Vector((0.0, 0.0, 1.0)),
    "tol_offset_nm": 0.55,
    "tol_rot_deg": 45.0,
    "passes": True,
    "last_twist_deg": 0.0,
    "last_gap_nm": 0.25,
    "worst_case_backup": None,
}


# ---------------------------------------------------------------------------
# Helpers: scene / context resolution & matrix serialization
# ---------------------------------------------------------------------------

def _resolve_scene_and_vl(scene_or_context):
    if isinstance(scene_or_context, bpy.types.Scene):
        scene = scene_or_context
        vl = scene.view_layers[0] if len(scene.view_layers) > 0 else None
        return scene, vl
    scene = getattr(scene_or_context, "scene", None) or bpy.context.scene
    vl = getattr(scene_or_context, "view_layer", None)
    if vl is None and scene is not None and len(scene.view_layers) > 0:
        vl = scene.view_layers[0]
    return scene, vl


def _mat_to_list(mat):
    return [[float(mat[r][c]) for c in range(4)] for r in range(4)]


def _list_to_mat(rows):
    return Matrix(rows)


def _puppet_molecule_id(scene, puppet_id):
    """Best-effort molecule identifier owning ``puppet_id``."""
    item = geometry.find_puppet_item(scene, puppet_id)
    if item is None or not item.puppet_memberships:
        return ""
    by_id = {it.item_id: it for it in getattr(scene, "outliner_items", ())}
    for mid in item.puppet_memberships.split(","):
        m = by_id.get(mid)
        if m is None:
            continue
        if m.item_type == "DOMAIN" and m.parent_id:
            parent = by_id.get(m.parent_id)
            if parent is not None and parent.parent_id:
                return parent.parent_id
        if m.parent_id:
            return m.parent_id
        if "_chain_" in mid:
            return mid.split("_chain_")[0]
    return ""


def _puppet_all_objects(context, puppet_id):
    """Collect controller, member objects, attached ligands, and parent protein object."""
    scene = context.scene
    objs = []
    seen = set()

    def _add(o):
        if o is not None and o.name not in seen and o.name in scene.objects:
            seen.add(o.name)
            objs.append(o)

    ctrl = geometry.find_puppet_controller(scene, puppet_id)
    _add(ctrl)
    members, _o2m, owners = geometry.resolve_puppet_drawables(context, puppet_id)
    for m in members:
        _add(m)
    for o in owners:
        _add(o)
    return objs


def _tolerances_for_pose(scene, pose, partner_puppet_id):
    """Read (offset_nm, rot_deg, two_fold) from pose partner controller entry or active node."""
    tol_offset = 0.55
    tol_rot = 45.0
    two_fold = False
    if pose is not None:
        for t in pose.transforms:
            if t.puppet_id == partner_puppet_id and getattr(t, "is_controller", False):
                tol_offset = float(getattr(t, "capture_offset_nm", tol_offset))
                tol_rot = float(getattr(t, "capture_rotation_deg", tol_rot))
                two_fold = bool(getattr(t, "two_fold_symmetry", two_fold))
                break
    return tol_offset, tol_rot, two_fold


def _tag_view3d_redraw():
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return
    for window in wm.windows:
        if window.screen is None:
            continue
        for area in window.screen.areas:
            if area.type in ("VIEW_3D", "PROPERTIES", "NODE_EDITOR"):
                area.tag_redraw()


# ---------------------------------------------------------------------------
# Safety Guards 1, 2, 3: snapshot, mute actions/modifiers, isolate via hide_set
# ---------------------------------------------------------------------------

def _snapshot_objects(objects, view_layer):
    records = []
    for obj in objects:
        in_vl = view_layer is not None and obj.name in view_layer.objects
        records.append({
            "name": obj.name,
            "matrix_world": _mat_to_list(obj.matrix_world),
            "rotation_mode": str(obj.rotation_mode),
            "hide_viewport": bool(obj.hide_viewport),
            "hide_render": bool(obj.hide_render),
            "hide_get": bool(obj.hide_get(view_layer=view_layer)) if in_vl else False,
            "hide_select": bool(obj.hide_select),
            "lock_location": [bool(v) for v in obj.lock_location],
            "lock_rotation": [bool(v) for v in obj.lock_rotation],
            "lock_scale": [bool(v) for v in obj.lock_scale],
        })
    return records


def _restore_snapshot(records, view_layer):
    # Restore controllers first (parents before children so children's matrix_world is exact).
    for obj_pass in range(2):
        for rec in records:
            obj = bpy.data.objects.get(rec.get("name", ""))
            if obj is None:
                continue
            is_ctrl = bool(obj.get("pb_puppet_controller"))
            if (obj_pass == 0 and not is_ctrl) or (obj_pass == 1 and is_ctrl):
                continue
            obj.lock_location = tuple(rec.get("lock_location", (False, False, False)))
            obj.lock_rotation = tuple(rec.get("lock_rotation", (False, False, False)))
            obj.lock_scale = tuple(rec.get("lock_scale", (False, False, False)))
            obj.rotation_mode = rec.get("rotation_mode", obj.rotation_mode)
            mw = rec.get("matrix_world")
            if mw is not None:
                try:
                    obj.matrix_world = _list_to_mat(mw)
                except Exception:
                    pass
            obj.hide_viewport = bool(rec.get("hide_viewport", False))
            obj.hide_render = bool(rec.get("hide_render", False))
            obj.hide_select = bool(rec.get("hide_select", False))
            if view_layer is not None and obj.name in view_layer.objects:
                obj.hide_set(bool(rec.get("hide_get", False)), view_layer=view_layer)
        if view_layer is not None:
            view_layer.update()


def _mute_cast_animation(objects):
    """Guard 2: mute F-curves and thermal/Brownian modifiers on cast objects."""
    from ..utils.animation import get_fcurves_from_action

    records = []
    for obj in objects:
        entry = {"name": obj.name, "fcurves": [], "modifiers": []}
        ad = getattr(obj, "animation_data", None)
        if ad is not None and ad.action is not None:
            for fc in get_fcurves_from_action(ad.action, ad):
                entry["fcurves"].append({
                    "action": ad.action.name,
                    "data_path": fc.data_path,
                    "index": int(fc.array_index),
                    "was_mute": bool(fc.mute),
                })
                fc.mute = True
        for mod in obj.modifiers:
            is_thermal = (
                "thermal" in mod.name.lower()
                or "brownian" in mod.name.lower()
                or (mod.type == "NODES" and mod.node_group is not None
                    and "thermal" in mod.node_group.name.lower())
            )
            if is_thermal:
                entry["modifiers"].append({
                    "name": mod.name,
                    "was_show_viewport": bool(mod.show_viewport),
                })
                mod.show_viewport = False
        if entry["fcurves"] or entry["modifiers"]:
            records.append(entry)
    return records


def _unmute_cast_animation(records):
    from ..utils.animation import get_fcurves_from_action

    for entry in records:
        obj = bpy.data.objects.get(entry.get("name", ""))
        if obj is None:
            continue
        ad = getattr(obj, "animation_data", None)
        if ad is not None and ad.action is not None and entry.get("fcurves"):
            fc_lookup = {
                (fc.data_path, int(fc.array_index)): fc
                for fc in get_fcurves_from_action(ad.action, ad)
            }
            for f_rec in entry["fcurves"]:
                fc = fc_lookup.get((f_rec["data_path"], int(f_rec["index"])))
                if fc is not None:
                    fc.mute = bool(f_rec.get("was_mute", False))
        for m_rec in entry.get("modifiers", ()):
            mod = obj.modifiers.get(m_rec.get("name", ""))
            if mod is not None:
                mod.show_viewport = bool(m_rec.get("was_show_viewport", True))


def _isolate_cast_objects(scene, view_layer, keep_names):
    """Guard 3: hide non-cast scene objects using undo-tracked ``hide_set`` (never unlink!)."""
    hidden = []
    if view_layer is None:
        return hidden
    for obj in scene.objects:
        if obj.name in keep_names:
            continue
        if obj.type in ("CAMERA", "LIGHT", "LIGHT_PROBE"):
            continue
        if obj.get("pb_scene_lighting"):
            continue
        if obj.name not in view_layer.objects:
            continue
        if not obj.hide_get(view_layer=view_layer):
            hidden.append({"name": obj.name, "hide_get": False})
            obj.hide_set(True, view_layer=view_layer)
    return hidden


def _restore_hidden_scene_objects(hidden_records, view_layer):
    if view_layer is None:
        return
    for rec in hidden_records:
        obj = bpy.data.objects.get(rec.get("name", ""))
        if obj is not None and obj.name in view_layer.objects:
            obj.hide_set(bool(rec.get("hide_get", False)), view_layer=view_layer)


# ---------------------------------------------------------------------------
# Live diagnostics & parameter callbacks
# ---------------------------------------------------------------------------

def refresh_live_diagnostics(context):
    """Recompute live clash count, acceptance status, and GPU overlay anchor points."""
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if not de.active:
        return None

    pose = geometry.find_pose_by_uid(scene, de.pose_uid)
    tol_offset, tol_rot, two_fold = _tolerances_for_pose(scene, pose, de.partner_puppet_id)

    info = geometry.compute_interface_clash_and_error(
        context,
        de.anchor_puppet_id,
        de.partner_puppet_id,
        saved_pose=pose,
        tol_offset_nm=tol_offset,
        tol_rot_deg=tol_rot,
        two_fold=two_fold,
    )

    de.live_offset_nm = float(info["offset_nm"])
    de.live_rot_deg = float(info["rot_deg"])
    de.live_clashes = int(info["clashes"])
    de.live_passes = bool(info["passes"])
    de.live_status = str(info["status"])

    _OVERLAY_STATE["contact_anchor_bu"] = info["contact_anchor_bu"]
    _OVERLAY_STATE["contact_partner_bu"] = info["contact_partner_bu"]
    _OVERLAY_STATE["contact_normal_bu"] = info["contact_normal_bu"]
    _OVERLAY_STATE["tol_offset_nm"] = tol_offset
    _OVERLAY_STATE["tol_rot_deg"] = tol_rot
    _OVERLAY_STATE["passes"] = bool(info["passes"])

    _tag_view3d_redraw()
    return info


def _apply_move_mode(context):
    """Enforce ``WHOLE`` (select controller, prevent tearing chains apart) vs ``PART``."""
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if not de.active:
        return

    anchor_members, _o2m_a, _oa = geometry.resolve_puppet_drawables(context, de.anchor_puppet_id)
    partner_members, _o2m_p, _op = geometry.resolve_puppet_drawables(context, de.partner_puppet_id)
    ctrl_a = geometry.find_puppet_controller(scene, de.anchor_puppet_id)
    ctrl_b = geometry.find_puppet_controller(scene, de.partner_puppet_id)

    if de.move_mode == "WHOLE":
        for m in anchor_members + partner_members:
            m.hide_select = True
        if ctrl_a is not None:
            ctrl_a.hide_select = False
        if ctrl_b is not None:
            ctrl_b.hide_select = bool(de.lock_partner)
        # Select partner controller (or anchor if partner locked) for immediate G/R dragging.
        target = ctrl_a if de.lock_partner else (ctrl_b if ctrl_b is not None else ctrl_a)
        if target is not None and target.name in context.view_layer.objects:
            for o in context.selected_objects:
                o.select_set(False)
            target.select_set(True)
            context.view_layer.objects.active = target
    else:
        for m in anchor_members:
            m.hide_select = False
        for m in partner_members:
            m.hide_select = bool(de.lock_partner)
        if ctrl_a is not None:
            ctrl_a.hide_select = False
        if ctrl_b is not None:
            ctrl_b.hide_select = bool(de.lock_partner)


def _apply_partner_lock(context):
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if not de.active:
        return
    locked = bool(de.lock_partner)
    ctrl_b = geometry.find_puppet_controller(scene, de.partner_puppet_id)
    if ctrl_b is not None:
        ctrl_b.lock_location = (locked, locked, locked)
        ctrl_b.lock_rotation = (locked, locked, locked)
        ctrl_b.hide_select = locked
    partner_members, _o2m, _owners = geometry.resolve_puppet_drawables(context, de.partner_puppet_id)
    for m in partner_members:
        m.lock_location = (locked, locked, locked)
        m.lock_rotation = (locked, locked, locked)
        if locked:
            m.hide_select = True
    _apply_move_mode(context)


def on_dock_param_changed(context, prop_name):
    """Callback invoked by ``props.py`` when Dock Edit banner props change."""
    global _UPDATING_PARAMS
    if _UPDATING_PARAMS:
        return
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if not de.active:
        return

    _UPDATING_PARAMS = True
    try:
        if prop_name == "move_mode":
            _apply_move_mode(context)
        elif prop_name == "lock_partner":
            _apply_partner_lock(context)
        elif prop_name == "twist_deg":
            ctrl_b = geometry.find_puppet_controller(scene, de.partner_puppet_id)
            if ctrl_b is not None and not de.lock_partner:
                delta_deg = float(de.twist_deg) - float(_OVERLAY_STATE["last_twist_deg"])
                _OVERLAY_STATE["last_twist_deg"] = float(de.twist_deg)
                if abs(delta_deg) > 1e-6:
                    pivot = 0.5 * (
                        _OVERLAY_STATE["contact_anchor_bu"] + _OVERLAY_STATE["contact_partner_bu"]
                    )
                    axis = _OVERLAY_STATE["contact_normal_bu"].normalized()
                    if axis.length < 1e-6:
                        axis = Vector((0.0, 0.0, 1.0))
                    rot = Matrix.Rotation(math.radians(delta_deg), 4, axis)
                    xf = Matrix.Translation(pivot) @ rot @ Matrix.Translation(-pivot)
                    ctrl_b.matrix_world = xf @ ctrl_b.matrix_world
                    context.view_layer.update()
            refresh_live_diagnostics(context)
        elif prop_name == "gap_nm":
            ctrl_b = geometry.find_puppet_controller(scene, de.partner_puppet_id)
            if ctrl_b is not None and not de.lock_partner:
                delta_nm = float(de.gap_nm) - float(_OVERLAY_STATE["last_gap_nm"])
                _OVERLAY_STATE["last_gap_nm"] = float(de.gap_nm)
                if abs(delta_nm) > 1e-6:
                    axis = _OVERLAY_STATE["contact_normal_bu"].normalized()
                    if axis.length < 1e-6:
                        axis = Vector((0.0, 0.0, 1.0))
                    shift = axis * (delta_nm * geometry.BU_PER_NM)
                    ctrl_b.matrix_world = Matrix.Translation(shift) @ ctrl_b.matrix_world
                    context.view_layer.update()
            refresh_live_diagnostics(context)
    finally:
        _UPDATING_PARAMS = False


# ---------------------------------------------------------------------------
# Entry / Save / Cancel & Interactive Dock Helpers
# ---------------------------------------------------------------------------

def _capture_complex_pose(context, pose, anchor_puppet_id, partner_puppet_id):
    """Capture anchor + partner transforms with anchor-relative controller metadata + cache."""
    from datetime import datetime
    from ..panels import pose_library_panel

    scene = context.scene
    puppet_ids = [anchor_puppet_id, partner_puppet_id]

    # Prefer core-prereqs's capture_pose_into helper when available.
    capture_fn = getattr(pose_library_panel, "capture_pose_into", None)
    if capture_fn is not None:
        capture_fn(context, pose, puppet_ids)
    else:
        pose.transforms.clear()
        pose.puppet_ids = ",".join(puppet_ids)
        names = []
        for pid in puppet_ids:
            it = geometry.find_puppet_item(scene, pid)
            names.append(it.name if it is not None else pid)
            pose_library_panel.capture_puppet(context, pose, pid)
        pose.puppet_names = ", ".join(names)
        pose_library_panel.capture_filaments(context, pose)

    if not pose.uid:
        pose.uid = uuid.uuid4().hex
    pose.modified_timestamp = datetime.now().isoformat()

    # Ensure partner controller entry carries exact anchor_relative transform & slot_id.
    ctrl_a = geometry.find_puppet_controller(scene, anchor_puppet_id)
    ctrl_b = geometry.find_puppet_controller(scene, partner_puppet_id)
    if ctrl_a is not None and ctrl_b is not None:
        rel = ctrl_a.matrix_world.inverted() @ ctrl_b.matrix_world
        rel_loc = rel.to_translation()
        rel_q = rel.to_quaternion().normalized()
        partner_ctrl_entry = None
        for t in pose.transforms:
            if t.puppet_id == partner_puppet_id and getattr(t, "is_controller", False):
                partner_ctrl_entry = t
                break
        if partner_ctrl_entry is None:
            partner_ctrl_entry = pose.transforms.add()
            partner_ctrl_entry.puppet_id = partner_puppet_id
            it_b = geometry.find_puppet_item(scene, partner_puppet_id)
            partner_ctrl_entry.puppet_name = it_b.name if it_b is not None else partner_puppet_id
            partner_ctrl_entry.object_name = ctrl_b.name
            partner_ctrl_entry.is_controller = True
        if hasattr(partner_ctrl_entry, "anchor_puppet_id"):
            partner_ctrl_entry.anchor_puppet_id = anchor_puppet_id
        if hasattr(partner_ctrl_entry, "has_anchor_relative"):
            partner_ctrl_entry.has_anchor_relative = True
        if hasattr(partner_ctrl_entry, "anchor_relative_location"):
            partner_ctrl_entry.anchor_relative_location = (rel_loc.x, rel_loc.y, rel_loc.z)
        if hasattr(partner_ctrl_entry, "anchor_relative_rotation"):
            partner_ctrl_entry.anchor_relative_rotation = (rel_q.w, rel_q.x, rel_q.y, rel_q.z)

        # Cache interface patches & baseline overlap JSON on the partner controller entry.
        try:
            shape_a = geometry.build_puppet_shape(context, anchor_puppet_id, pose_uids=[pose.uid])
            shape_b = geometry.build_puppet_shape(context, partner_puppet_id, pose_uids=[pose.uid])
            try:
                dock = geometry.extract_dock_spec(
                    scene, pose, 0, 1, shape_a, shape_b, partner_slot=partner_puppet_id
                )
                if hasattr(partner_ctrl_entry, "dock_patches_json"):
                    partner_ctrl_entry.dock_patches_json = json.dumps({
                        "patch_anchor_nm": list(dock.patch_anchor_nm),
                        "patch_partner_nm": list(dock.patch_partner_nm),
                    })
                if hasattr(partner_ctrl_entry, "baseline_overlap_json"):
                    partner_ctrl_entry.baseline_overlap_json = json.dumps({
                        "baseline_overlap_nm": float(dock.baseline_overlap_nm),
                    })
            finally:
                geometry.release_frozen_datablocks(shape_a.frozen_datablocks)
                geometry.release_frozen_datablocks(shape_b.frozen_datablocks)
        except Exception as exc:
            logger.debug("Could not cache dock baseline overlap on pose: %s", exc)

    # Render anchor-matched 512px thumbnail (best-effort; never fail pose save).
    try:
        from ..core.pose_thumbnail import capture_pose_thumbnail
        capture_pose_thumbnail(context, pose)
    except Exception as exc:
        pose.thumbnail_stale = True
        logger.warning("Dock thumbnail capture failed for '%s': %s", pose.name, exc)


def _apply_saved_complex_pose(context, pose, anchor_puppet_id, partner_puppet_id):
    """Apply saved complex pose to anchor & partner controllers and members."""
    from ..panels import pose_library_panel

    scene = context.scene
    pose_idx = -1
    for i, p in enumerate(getattr(scene, "pose_library", ())):
        if p.uid == pose.uid:
            pose_idx = i
            break
    if pose_idx >= 0:
        try:
            bpy.ops.proteinblender.apply_pose(pose_index=pose_idx)
        except Exception:
            pass
    apply_rel = getattr(pose_library_panel, "apply_anchor_relative", None)
    if apply_rel is not None:
        try:
            apply_rel(context, pose)
        except Exception:
            pass
    context.view_layer.update()


def enter_dock_edit(
    context,
    pose_uid,
    anchor_puppet_id,
    partner_puppet_id,
    node=None,
    lock_partner=False,
    pose_name=None,
):
    """Enter transactional real-template 3D Dock Edit Mode with all 4 safety guards.

    Smart auto-detection for new docks:
      - If anchor & partner originate from the same imported complex and are touching,
        automatically uses their deposited crystal placement (``Use Deposited Placement``).
    """
    global _UPDATING_PARAMS
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if de.active:
        cancel_dock_edit(context)

    geometry.backfill_pose_uids(scene)
    if not anchor_puppet_id or not partner_puppet_id:
        raise ValueError("Both anchor and partner puppets are required to edit a dock.")
    if anchor_puppet_id == partner_puppet_id:
        raise ValueError("Anchor and partner puppets must be different puppets.")

    ctrl_a = geometry.find_puppet_controller(scene, anchor_puppet_id)
    ctrl_b = geometry.find_puppet_controller(scene, partner_puppet_id)
    if ctrl_a is None or ctrl_b is None:
        raise ValueError("Anchor or partner puppet controller is missing from the scene.")

    # Guard 1: Snapshot full JSON world-matrix + visibility of every touched cast object.
    cast_objs = _puppet_all_objects(context, anchor_puppet_id) + _puppet_all_objects(context, partner_puppet_id)
    # Deduplicate while preserving order.
    unique_cast_objs = []
    seen = set()
    for o in cast_objs:
        if o.name not in seen:
            seen.add(o.name)
            unique_cast_objs.append(o)

    snapshot_records = _snapshot_objects(unique_cast_objs, context.view_layer)
    # Guard 2: Mute cast Actions & thermal/Brownian modifiers + disable auto-keying.
    muted_records = _mute_cast_animation(unique_cast_objs)
    had_auto_key = bool(scene.tool_settings.use_keyframe_insert_auto)
    scene.tool_settings.use_keyframe_insert_auto = False

    # Ensure cast objects themselves are unhidden for editing.
    for o in unique_cast_objs:
        o.hide_viewport = False
        if o.name in context.view_layer.objects:
            o.hide_set(False, view_layer=context.view_layer)

    # Guard 3: Isolate cast via undo-tracked hide_set flags (never unlink collections!).
    hidden_records = _isolate_cast_objects(scene, context.view_layer, {o.name for o in unique_cast_objs})

    # Resolve or create the target complex ScenePose.
    pose = geometry.find_pose_by_uid(scene, pose_uid) if pose_uid else None
    entry_mode = "EXISTING"
    if pose is None:
        pose = scene.pose_library.add()
        it_a = geometry.find_puppet_item(scene, anchor_puppet_id)
        it_b = geometry.find_puppet_item(scene, partner_puppet_id)
        default_name = pose_name or f"{it_a.name if it_a else 'Anchor'}-{it_b.name if it_b else 'Partner'} Dock"
        pose.name = default_name
        pose.uid = uuid.uuid4().hex

        same_mol = (
            _puppet_molecule_id(scene, anchor_puppet_id)
            and _puppet_molecule_id(scene, anchor_puppet_id) == _puppet_molecule_id(scene, partner_puppet_id)
        )
        diag = geometry.compute_interface_clash_and_error(
            context, anchor_puppet_id, partner_puppet_id, saved_pose=None
        )
        if same_mol and diag["min_dist_nm"] < 0.8:
            entry_mode = "DEPOSITED"
        else:
            entry_mode = "MANUAL"

        _capture_complex_pose(context, pose, anchor_puppet_id, partner_puppet_id)

        if node is not None:
            if hasattr(node, "dock_pose_uid"):
                node.dock_pose_uid = pose.uid
            if hasattr(node, "partner_slot"):
                node.partner_slot = partner_puppet_id
    else:
        _apply_saved_complex_pose(context, pose, anchor_puppet_id, partner_puppet_id)

    # Persist transactional dock edit state on scene.pb_dock_edit.
    _UPDATING_PARAMS = True
    try:
        de.active = True
        de.pose_uid = pose.uid
        de.anchor_puppet_id = anchor_puppet_id
        de.partner_puppet_id = partner_puppet_id
        de.snapshot_json = json.dumps(snapshot_records, separators=(",", ":"))
        de.hidden_json = json.dumps(hidden_records, separators=(",", ":"))
        de.muted_actions_json = json.dumps(muted_records, separators=(",", ":"))
        de.had_auto_key = had_auto_key
        de.previewing_worst_case = False
        de.move_mode = "WHOLE"
        de.lock_partner = bool(lock_partner)
        de.twist_deg = 0.0
        _OVERLAY_STATE["last_twist_deg"] = 0.0
        _OVERLAY_STATE["worst_case_backup"] = None
    finally:
        _UPDATING_PARAMS = False

    info = refresh_live_diagnostics(context)
    if info is not None:
        _UPDATING_PARAMS = True
        try:
            gap_init = max(0.0, min(5.0, float(info["min_dist_nm"])))
            de.gap_nm = gap_init
            _OVERLAY_STATE["last_gap_nm"] = gap_init
        finally:
            _UPDATING_PARAMS = False

    _apply_partner_lock(context)
    _install_overlay()
    return pose, entry_mode


def face_to_face_align(context):
    """Move partner so its closest surface faces the anchor surface at ``de.gap_nm``."""
    global _UPDATING_PARAMS
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if not de.active:
        raise ValueError("Dock Edit Mode is not active.")
    if de.lock_partner:
        raise ValueError("Unlock partner before aligning Face to Face.")

    ctrl_b = geometry.find_puppet_controller(scene, de.partner_puppet_id)
    if ctrl_b is None:
        raise ValueError("Partner controller not found.")

    pts_a = geometry.evaluated_puppet_world_points_nm(context, de.anchor_puppet_id, max_points=900)
    pts_b = geometry.evaluated_puppet_world_points_nm(context, de.partner_puppet_id, max_points=900)
    if len(pts_a) == 0 or len(pts_b) == 0:
        raise ValueError("Could not evaluate surface points for anchor or partner.")

    center_a = pts_a.mean(axis=0)
    center_b = pts_b.mean(axis=0)

    # Use 3D cursor as anchor spot hint if placed near anchor; else face closest spots.
    cursor_nm = np.array(scene.cursor.location, dtype=np.float64) * geometry.NM_PER_BU
    dist_cursor_a = float(np.min(np.linalg.norm(pts_a - cursor_nm, axis=1)))
    if dist_cursor_a < 1.5:
        spot_a = pts_a[int(np.argmin(np.linalg.norm(pts_a - cursor_nm, axis=1)))]
    else:
        # Closest surface point on anchor facing partner center.
        dir_ab = center_b - center_a
        norm_ab = float(np.linalg.norm(dir_ab))
        u_ab = dir_ab / norm_ab if norm_ab > 1e-6 else np.array([1.0, 0.0, 0.0])
        spot_a = pts_a[int(np.argmax((pts_a - center_a) @ u_ab))]

    out_a = spot_a - center_a
    n_a = out_a / max(float(np.linalg.norm(out_a)), 1e-6)

    # Closest surface point on partner facing anchor spot.
    dir_ba = spot_a - center_b
    norm_ba = float(np.linalg.norm(dir_ba))
    u_ba = dir_ba / norm_ba if norm_ba > 1e-6 else -n_a
    spot_b = pts_b[int(np.argmax((pts_b - center_b) @ u_ba))]
    out_b = spot_b - center_b
    n_b = out_b / max(float(np.linalg.norm(out_b)), 1e-6)

    # Rotate partner so its outward normal n_b points opposite to n_a (-n_a).
    rot_q = Vector(n_b).rotation_difference(Vector(-n_a))
    spot_b_bu = Vector(spot_b * geometry.BU_PER_NM)
    target_b_bu = Vector((spot_a + n_a * max(0.05, float(de.gap_nm))) * geometry.BU_PER_NM)

    rot_mat = Matrix.Translation(spot_b_bu) @ rot_q.to_matrix().to_4x4() @ Matrix.Translation(-spot_b_bu)
    trans_mat = Matrix.Translation(target_b_bu - spot_b_bu)
    ctrl_b.matrix_world = trans_mat @ rot_mat @ ctrl_b.matrix_world
    context.view_layer.update()

    _UPDATING_PARAMS = True
    try:
        de.twist_deg = 0.0
        _OVERLAY_STATE["last_twist_deg"] = 0.0
        _OVERLAY_STATE["last_gap_nm"] = float(de.gap_nm)
    finally:
        _UPDATING_PARAMS = False

    return refresh_live_diagnostics(context)


def fit_from_complex(context, reference_mol_id=""):
    """Align partner to anchor using a reference complex via ``structural_alignment.fit_partner_from_complex``."""
    from ..core import domain_space, structural_alignment
    from ..utils.scene_manager import ProteinBlenderScene
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if not de.active:
        raise ValueError("Dock Edit Mode is not active.")
    if de.lock_partner:
        raise ValueError("Unlock partner before running Fit from Complex.")

    manager = ProteinBlenderScene.get_instance()
    a_mol_id = _puppet_molecule_id(scene, de.anchor_puppet_id)
    b_mol_id = _puppet_molecule_id(scene, de.partner_puppet_id)
    a_mol = manager.molecules.get(a_mol_id)
    b_mol = manager.molecules.get(b_mol_id)
    if a_mol is None or b_mol is None:
        raise ValueError("Could not resolve template molecules for anchor and partner.")

    # Choose reference complex molecule: explicit id, or another imported molecule in scene.
    ref_mol = manager.molecules.get(reference_mol_id) if reference_mol_id else None
    if ref_mol is None:
        candidates = [
            m for mid, m in manager.molecules.items()
            if mid not in (a_mol_id, b_mol_id) and m.object is not None
        ]
        if candidates:
            ref_mol = candidates[0]
        elif a_mol_id == b_mol_id:
            ref_mol = a_mol
        else:
            raise ValueError(
                "Import a reference complex PDB/mmCIF structure into the scene first to run Fit from Complex."
            )

    fit_fn = getattr(structural_alignment, "fit_partner_from_complex", None)
    if fit_fn is None:
        raise RuntimeError("structural_alignment.fit_partner_from_complex is not available.")

    # Pick representative chains for anchor and partner.
    ref_id = structural_alignment.read_identity(ref_mol)
    a_id = structural_alignment.read_identity(a_mol)
    b_id = structural_alignment.read_identity(b_mol)

    def _first_chain(ident):
        for ch in ident.chain:
            if ch:
                return ch
        return "A"

    ref_chains = list(dict.fromkeys(ch for ch in ref_id.chain if ch))
    a_chain = _first_chain(a_id)
    b_chain = _first_chain(b_id)
    ref_a_chain = a_chain if a_chain in ref_chains else (ref_chains[0] if ref_chains else "A")
    ref_b_chain = (
        b_chain if (b_chain in ref_chains and b_chain != ref_a_chain)
        else next((c for c in ref_chains if c != ref_a_chain), ref_a_chain)
    )

    anchor_fit = fit_fn(ref_mol, a_mol, ref_a_chain, a_chain, anchor_fit=None)
    partner_fit = fit_fn(ref_mol, b_mol, ref_b_chain, b_chain, anchor_fit=anchor_fit)

    fit_mat_fn = getattr(structural_alignment, "fit_matrix", None)
    if fit_mat_fn is not None:
        m_a = Matrix(fit_mat_fn(anchor_fit.rotation, anchor_fit.translation).tolist())
        m_b = Matrix(fit_mat_fn(partner_fit.rotation, partner_fit.translation).tolist())
    else:
        def _to_4x4(rot, trans):
            mat = Matrix.Identity(4)
            for r in range(3):
                for c in range(3):
                    mat[r][c] = float(rot[c, r])
                mat[r][3] = float(trans[r]) * structural_alignment.SCALE
            return mat
        m_a = _to_4x4(anchor_fit.rotation, anchor_fit.translation)
        m_b = _to_4x4(partner_fit.rotation, partner_fit.translation)

    w_a_render = a_mol.object.matrix_world @ Matrix.Translation(-domain_space.get_pivot(a_mol.object))
    w_b_render = b_mol.object.matrix_world @ Matrix.Translation(-domain_space.get_pivot(b_mol.object))
    delta_world = w_a_render @ m_a.inverted() @ m_b @ w_b_render.inverted()

    ctrl_b = geometry.find_puppet_controller(scene, de.partner_puppet_id)
    if ctrl_b is None:
        raise ValueError("Partner controller not found.")
    ctrl_b.matrix_world = delta_world @ ctrl_b.matrix_world
    context.view_layer.update()

    refresh_live_diagnostics(context)
    return partner_fit


def toggle_preview_worst_case(context):
    """Temporarily shift partner to the worst accepted (offset, rotation) boundary."""
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if not de.active:
        return False

    ctrl_b = geometry.find_puppet_controller(scene, de.partner_puppet_id)
    if ctrl_b is None:
        return False

    if not de.previewing_worst_case:
        _OVERLAY_STATE["worst_case_backup"] = ctrl_b.matrix_world.copy()
        pose = geometry.find_pose_by_uid(scene, de.pose_uid)
        tol_offset, tol_rot, _two_fold = _tolerances_for_pose(scene, pose, de.partner_puppet_id)

        pivot = 0.5 * (
            _OVERLAY_STATE["contact_anchor_bu"] + _OVERLAY_STATE["contact_partner_bu"]
        )
        normal = _OVERLAY_STATE["contact_normal_bu"].normalized()
        if normal.length < 1e-6:
            normal = Vector((0.0, 0.0, 1.0))
        ref_up = Vector((0.0, 0.0, 1.0)) if abs(normal.z) < 0.9 else Vector((1.0, 0.0, 0.0))
        tangent = normal.cross(ref_up).normalized()

        rot = Matrix.Rotation(math.radians(tol_rot * 0.98), 4, tangent)
        shift = Matrix.Translation(normal * (tol_offset * 0.98 * geometry.BU_PER_NM))
        xf = shift @ Matrix.Translation(pivot) @ rot @ Matrix.Translation(-pivot)

        ctrl_b.matrix_world = xf @ ctrl_b.matrix_world
        de.previewing_worst_case = True
        context.view_layer.update()
        refresh_live_diagnostics(context)
        return True

    backup = _OVERLAY_STATE.get("worst_case_backup")
    if backup is not None:
        ctrl_b.matrix_world = backup.copy()
    _OVERLAY_STATE["worst_case_backup"] = None
    de.previewing_worst_case = False
    context.view_layer.update()
    refresh_live_diagnostics(context)
    return False


def new_pose_from_this(context, name=None):
    """Create a fresh ScenePose UID with the same cast and partner locked for TS1..EP authoring."""
    global _UPDATING_PARAMS
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if not de.active:
        raise ValueError("Dock Edit Mode is not active.")

    if de.previewing_worst_case:
        toggle_preview_worst_case(context)

    current = geometry.find_pose_by_uid(scene, de.pose_uid)
    if current is not None:
        _capture_complex_pose(context, current, de.anchor_puppet_id, de.partner_puppet_id)

    base_name = current.name if current is not None else "Complex Pose"
    existing_names = {p.name for p in scene.pose_library}
    if not name:
        idx = 2
        candidate = f"{base_name} #{idx}"
        while candidate in existing_names:
            idx += 1
            candidate = f"{base_name} #{idx}"
        name = candidate

    new_pose = scene.pose_library.add()
    new_pose.name = name
    new_pose.uid = uuid.uuid4().hex
    _capture_complex_pose(context, new_pose, de.anchor_puppet_id, de.partner_puppet_id)

    _UPDATING_PARAMS = True
    try:
        de.pose_uid = new_pose.uid
        de.lock_partner = True
        de.move_mode = "PART"
        de.twist_deg = 0.0
        _OVERLAY_STATE["last_twist_deg"] = 0.0
    finally:
        _UPDATING_PARAMS = False

    _apply_partner_lock(context)
    refresh_live_diagnostics(context)
    return new_pose


def save_dock_edit(context):
    """Save current complex dock into its ScenePose and cleanly restore the scene."""
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if not de.active:
        return None

    if de.previewing_worst_case:
        toggle_preview_worst_case(context)

    pose = geometry.find_pose_by_uid(scene, de.pose_uid)
    if pose is not None:
        _capture_complex_pose(context, pose, de.anchor_puppet_id, de.partner_puppet_id)

    _teardown_dock_edit(scene, context.view_layer, restore_transforms=True)
    return pose


def cancel_dock_edit(scene_or_context):
    """Cancel Dock Edit Mode and restore full snapshot, visibility, actions, and auto-key."""
    scene, vl = _resolve_scene_and_vl(scene_or_context)
    if scene is None:
        return
    _teardown_dock_edit(scene, vl, restore_transforms=True)


def _teardown_dock_edit(scene, view_layer, restore_transforms=True):
    from . import props

    de = props.dock_edit(scene)
    _remove_overlay()

    if restore_transforms and de.snapshot_json:
        try:
            records = json.loads(de.snapshot_json)
            _restore_snapshot(records, view_layer)
        except (ValueError, TypeError) as exc:
            logger.warning("Failed to restore Dock Edit snapshot: %s", exc)

    if de.muted_actions_json:
        try:
            _unmute_cast_animation(json.loads(de.muted_actions_json))
        except (ValueError, TypeError) as exc:
            logger.warning("Failed to unmute cast actions: %s", exc)

    if de.hidden_json:
        try:
            _restore_hidden_scene_objects(json.loads(de.hidden_json), view_layer)
        except (ValueError, TypeError) as exc:
            logger.warning("Failed to restore isolated scene objects: %s", exc)

    try:
        scene.tool_settings.use_keyframe_insert_auto = bool(de.had_auto_key)
    except Exception:
        pass

    _OVERLAY_STATE["worst_case_backup"] = None
    de.active = False
    de.previewing_worst_case = False
    de.snapshot_json = ""
    de.hidden_json = ""
    de.muted_actions_json = ""
    de.live_status = ""
    if view_layer is not None:
        try:
            view_layer.update()
        except Exception:
            pass
    _tag_view3d_redraw()


# ---------------------------------------------------------------------------
# Lightweight GPU viewport overlay (Blender 5.0-5.2 UNIFORM_COLOR)
# ---------------------------------------------------------------------------

def _circle_ring_verts(center, normal, radius, segments=32):
    n = normal.normalized()
    if n.length < 1e-6:
        n = Vector((0.0, 0.0, 1.0))
    ref = Vector((0.0, 0.0, 1.0)) if abs(n.z) < 0.9 else Vector((1.0, 0.0, 0.0))
    u = n.cross(ref).normalized()
    v = n.cross(u).normalized()
    verts = []
    for i in range(segments + 1):
        ang = 2.0 * math.pi * (i / segments)
        verts.append(center + (u * math.cos(ang) + v * math.sin(ang)) * radius)
    return verts, u, v


def _draw_dock_overlay():
    """Draw interface patch dots, capture cone, and golden twist ring during Dock Edit Mode."""
    scene = getattr(bpy.context, "scene", None)
    if scene is None:
        return
    try:
        from . import props
        de = props.dock_edit(scene)
        if not de.active:
            return
    except Exception:
        return

    try:
        import gpu
        from gpu_extras.batch import batch_for_shader
    except Exception:
        return

    shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    p_a = _OVERLAY_STATE["contact_anchor_bu"]
    p_b = _OVERLAY_STATE["contact_partner_bu"]
    normal = _OVERLAY_STATE["contact_normal_bu"]
    if normal.length < 1e-6:
        normal = Vector((0.0, 0.0, 1.0))
    else:
        normal = normal.normalized()
    mid = 0.5 * (p_a + p_b)
    tol_bu = max(0.02, float(_OVERLAY_STATE["tol_offset_nm"]) * geometry.BU_PER_NM)
    rot_rad = math.radians(min(85.0, max(5.0, float(_OVERLAY_STATE["tol_rot_deg"]))))
    passes = bool(_OVERLAY_STATE["passes"])

    gpu.state.blend_set("ALPHA")
    gpu.state.depth_test_set("LESS_EQUAL")
    try:
        # 1. Golden contact-normal twist ring + orientation tick mark.
        ring_r = max(tol_bu * 1.15, 0.08)
        ring_verts, u_vec, _v_vec = _circle_ring_verts(mid, normal, ring_r, segments=40)
        gpu.state.line_width_set(2.5)
        shader.bind()
        shader.uniform_float("color", (0.95, 0.78, 0.22, 0.92))
        batch_ring = batch_for_shader(shader, "LINE_STRIP", {"pos": [tuple(p) for p in ring_verts]})
        batch_ring.draw(shader)

        # Twist orientation tick along local u_vec.
        tick_pts = [tuple(mid + u_vec * (ring_r * 0.75)), tuple(mid + u_vec * (ring_r * 1.35))]
        batch_tick = batch_for_shader(shader, "LINES", {"pos": tick_pts})
        batch_tick.draw(shader)

        # 2. Translucent capture cone from contact midpoint along outward normal.
        cone_h = max(tol_bu * 1.6, 0.10)
        cone_r = cone_h * math.tan(rot_rad)
        rim_verts, _, _ = _circle_ring_verts(mid + normal * cone_h, normal, cone_r, segments=24)
        tri_verts = []
        for i in range(len(rim_verts) - 1):
            tri_verts.extend([tuple(mid), tuple(rim_verts[i]), tuple(rim_verts[i + 1])])
        cone_color = (0.18, 0.85, 0.45, 0.16) if passes else (0.95, 0.30, 0.22, 0.20)
        shader.uniform_float("color", cone_color)
        batch_cone = batch_for_shader(shader, "TRIS", {"pos": tri_verts})
        batch_cone.draw(shader)

        # Cone rim outline.
        gpu.state.line_width_set(1.5)
        rim_color = (0.18, 0.85, 0.45, 0.65) if passes else (0.95, 0.30, 0.22, 0.70)
        shader.uniform_float("color", rim_color)
        batch_rim = batch_for_shader(shader, "LINE_STRIP", {"pos": [tuple(p) for p in rim_verts]})
        batch_rim.draw(shader)

        # 3. Interface patch dots (anchor + partner).
        gpu.state.point_size_set(10.0)
        dot_color = (0.20, 0.95, 0.50, 0.98) if passes else (1.0, 0.32, 0.24, 0.98)
        shader.uniform_float("color", dot_color)
        batch_pts = batch_for_shader(shader, "POINTS", {"pos": [tuple(p_a), tuple(p_b)]})
        batch_pts.draw(shader)
    finally:
        gpu.state.point_size_set(1.0)
        gpu.state.line_width_set(1.0)
        gpu.state.blend_set("NONE")


def _install_overlay():
    global _DRAW_HANDLER
    if bpy.app.background:
        return
    if _DRAW_HANDLER is None:
        _DRAW_HANDLER = bpy.types.SpaceView3D.draw_handler_add(
            _draw_dock_overlay, (), "WINDOW", "POST_VIEW"
        )
    _tag_view3d_redraw()


def _remove_overlay():
    global _DRAW_HANDLER
    if _DRAW_HANDLER is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(_DRAW_HANDLER, "WINDOW")
        except Exception:
            pass
        _DRAW_HANDLER = None
    _tag_view3d_redraw()


# ---------------------------------------------------------------------------
# Cut / Partition helper for React (Split)
# ---------------------------------------------------------------------------

def suggest_split_partition(context, substrate_puppet_id):
    """Automatically split a multi-member substrate into two balanced groups along its main axis."""
    members, _o2m, _owners = geometry.resolve_puppet_drawables(context, substrate_puppet_id)
    n = len(members)
    if n < 2:
        raise ValueError(
            "React (Split) requires a substrate puppet with at least 2 chains or split domains."
        )
    if n == 2:
        return [0], [1]

    # Evaluate centroid of each member and split along the principal PCA axis.
    from ..core import evaluated_bounds as ev_bounds

    centers = []
    for obj in members:
        c = ev_bounds.evaluated_center(context, {obj.name})
        if c is None:
            c = obj.matrix_world.to_translation()
        centers.append(np.array([c.x, c.y, c.z], dtype=np.float64))
    coords = np.stack(centers, axis=0)
    centered = coords - coords.mean(axis=0)
    _u, _s, vt = np.linalg.svd(centered, full_matrices=False)
    proj = centered @ vt[0]
    order = np.argsort(proj).tolist()
    half = n // 2
    group_a = sorted(order[:half])
    group_b = sorted(order[half:])
    return group_a, group_b


def partition_substrate_for_split(
    context,
    react_node,
    group_a_indices,
    group_b_indices,
    product_names=("", ""),
):
    """Validate member partition, create/update derived P1 & P2 cast items, and wire ``react_node``.

    Guarantees every member of the input substrate belongs to exactly one product group
    (``P1`` or ``P2``), creates virtual ``PB_AgentCastItem`` rows with
    ``is_derived_product=True``, and writes ``output_cast_uids`` + ``split_groups_json``.
    """
    from . import props

    scene = context.scene
    s = props.settings(scene)

    # Resolve input substrate cast item (explicit input_cast_uids or upstream held partner).
    in_uids = [
        int(tok.strip()) for tok in (getattr(react_node, "input_cast_uids", "") or "").split(",")
        if tok.strip().isdigit()
    ]
    src_cast = props.cast_by_uid(scene, in_uids[0]) if in_uids else None
    if src_cast is None:
        try:
            from . import brain_tree
            held_fn = getattr(brain_tree, "held_partner_cast", None)
            if held_fn is not None:
                src_cast = held_fn(scene, react_node)
        except Exception:
            src_cast = None
    if src_cast is None:
        raise ValueError("Select an input substrate cast member on the React node first.")
    if src_cast.is_derived_product:
        raise ValueError("Cannot split an already-derived split product.")

    members, _o2m, _owners = geometry.resolve_puppet_drawables(context, src_cast.puppet_id)
    n_members = len(members)
    if n_members < 2:
        raise ValueError(
            f"Substrate '{src_cast.name}' has only {n_members} member(s); split its chain/domains first."
        )

    ga = sorted({int(i) for i in group_a_indices})
    gb = sorted({int(i) for i in group_b_indices})
    if not ga or not gb:
        raise ValueError("Both P1 and P2 groups must contain at least one member.")
    if set(ga).intersection(gb):
        raise ValueError("Every member must belong to only one product group (overlap detected).")
    all_expected = set(range(n_members))
    if set(ga).union(gb) != all_expected:
        raise ValueError(
            f"Partition must cover every substrate member 0..{n_members - 1} exactly once."
        )

    existing_out_uids = [
        int(tok.strip()) for tok in (getattr(react_node, "output_cast_uids", "") or "").split(",")
        if tok.strip().isdigit()
    ]

    created_items = []
    for idx, (grp, suffix) in enumerate(((ga, "P1"), (gb, "P2"))):
        item = None
        if idx < len(existing_out_uids):
            cand = props.cast_by_uid(scene, existing_out_uids[idx])
            if cand is not None and cand.is_derived_product and cand.source_cast_uid == src_cast.uid:
                item = cand
        if item is None:
            item = s.cast.add()
            item.uid = props.new_uid(scene)
            item.is_derived_product = True
            item.source_cast_uid = int(src_cast.uid)
            item.count = 0
            item.mobility = float(src_cast.mobility)
            item.tumbling = float(src_cast.tumbling)
        custom_name = product_names[idx] if idx < len(product_names) else ""
        item.name = custom_name or f"{src_cast.name}_{suffix}"
        item.puppet_id = src_cast.puppet_id
        item.source_member_indices_json = json.dumps(grp, separators=(",", ":"))
        created_items.append(item)

    if hasattr(react_node, "react_mode"):
        react_node.react_mode = "SPLIT"
    if hasattr(react_node, "input_cast_uids") and not (react_node.input_cast_uids or "").strip():
        react_node.input_cast_uids = str(int(src_cast.uid))
    if hasattr(react_node, "output_cast_uids"):
        react_node.output_cast_uids = f"{created_items[0].uid},{created_items[1].uid}"
    if hasattr(react_node, "split_groups_json"):
        react_node.split_groups_json = json.dumps([ga, gb], separators=(",", ":"))

    return created_items[0], created_items[1]


# ---------------------------------------------------------------------------
# App handlers: Guard 4 load_post self-heal + live depsgraph update
# ---------------------------------------------------------------------------

@persistent
def _on_depsgraph_update_post(scene, depsgraph=None):
    global _UPDATING_PARAMS
    if _UPDATING_PARAMS or scene is None:
        return
    try:
        from . import props
        de = props.dock_edit(scene)
        if not de.active:
            return
        # Refresh only when an Object transform update actually happened (prevents feedback loops).
        if depsgraph is not None:
            if not any(
                isinstance(u.id, bpy.types.Object) and getattr(u, "is_updated_transform", False)
                for u in depsgraph.updates
            ):
                return
        ctx = bpy.context
        if getattr(ctx, "scene", None) == scene:
            _UPDATING_PARAMS = True
            try:
                refresh_live_diagnostics(ctx)
            finally:
                _UPDATING_PARAMS = False
    except Exception:
        pass


@persistent
def _on_load_post(_dummy):
    """Guard 4: self-heal Dock Edit Mode on reopen (cancel if pose/puppet vanished, else resume overlay)."""
    from . import props

    _remove_overlay()
    for scene in bpy.data.scenes:
        de = props.dock_edit(scene)
        if not de.active:
            continue
        pose = geometry.find_pose_by_uid(scene, de.pose_uid)
        ctrl_a = geometry.find_puppet_controller(scene, de.anchor_puppet_id)
        ctrl_b = geometry.find_puppet_controller(scene, de.partner_puppet_id)
        if pose is None or ctrl_a is None or ctrl_b is None:
            logger.info("Dock Edit Mode self-healed on load (missing pose or puppet).")
            cancel_dock_edit(scene)
        else:
            _install_overlay()


def register():
    if _on_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load_post)
    if _on_depsgraph_update_post not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph_update_post)


def unregister():
    _remove_overlay()
    for handler_list, fn in (
        (bpy.app.handlers.load_post, _on_load_post),
        (bpy.app.handlers.depsgraph_update_post, _on_depsgraph_update_post),
    ):
        for h in list(handler_list):
            if h == fn or getattr(h, "__name__", "") == fn.__name__:
                try:
                    handler_list.remove(h)
                except ValueError:
                    pass
