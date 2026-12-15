"""Transactional real-template 3D Dock Edit Mode, GPU overlay, and React(Split) Cut/Partition.

Moves real template puppets directly (never cloning MolecularNodes rigs) inside a
fully persisted transaction stored on ``scene.pb_dock_edit``:

  1. BEFORE the first scene mutation, the whole transaction is written to the
     scene: ``matrix_basis`` + ``matrix_parent_inverse`` (order independent),
     transform locks, visibility, view-layer hide flags, the originating view
     layer, selection + active object, viewport gizmo flags, F-curve / NLA /
     driver / ``PB Temperature Motion`` mutes (deduplicated), auto-key, the node
     assignment it may change and JSON backups of every pose it may overwrite.
  2. Cancel, an exception while entering, ``load_post`` self-heal and add-on
     ``unregister()`` restore all of it and roll back authored pose-library and
     node changes (poses created during the session are removed again).
  3. Isolation uses undo-tracked ``hide_set`` flags (collections are never
     unlinked).
  4. Twist/Gap, Face to Face and the worst-case preview keep their state in
     persisted JSON fields (never module globals), so undo and reload are safe.

Module globals hold only transient, derived data (GPU overlay points, sampled
surface point caches and puppet ownership maps), all of which are rebuilt on
demand.

NOTE: Postponed annotations are intentionally omitted in this module.
"""

import json
import logging
import math
import uuid
from types import SimpleNamespace

import bpy
from bpy.app.handlers import persistent
import numpy as np
from mathutils import Matrix, Quaternion, Vector

from . import geometry

logger = logging.getLogger(__name__)

THERMAL_MODIFIER_PREFIX = "PB Temperature Motion"
CLASH_CUTOFF_NM = 0.22
SURFACE_POINTS_PER_PUPPET = 1400
F2F_NORMAL_RADIUS_NM = 1.0
F2F_BACKOFF_STEP_NM = 0.05
F2F_BACKOFF_MAX_NM = 6.0
PICK_RADIUS_PX = 14.0

# Transient draw-only state (recomputed by ``refresh_live_diagnostics``).
_DRAW_HANDLER = None
_UPDATING_PARAMS = False
_OVERLAY_STATE = {
    "scene_name": "",
    "contact_anchor_bu": Vector((0.0, 0.0, 0.0)),
    "contact_partner_bu": Vector((0.0, 0.0, 0.0)),
    "contact_normal_bu": Vector((0.0, 0.0, 1.0)),
    "tol_offset_nm": 0.55,
    "tol_rot_deg": 45.0,
    "passes": True,
    "picks": [],  # [(point_bu, normal_bu, rgba)] Face to Face hits
}
# Transient caches: sampled surface points per owner (owner-local, BU) and
# ownership maps per puppet. Both are pure functions of scene data.
_POINT_CACHE = {}
_OWNER_CACHE = {}

# Persisted transaction fields that sibling ``props.py`` declares. Until that
# lands they are stored as ID properties under the very same names, which is
# exactly where the RNA properties store them once declared.
_DE_FIELD_DEFAULTS = {
    "worst_case_backup_json": "",
    "created_pose_uid": "",
    "prev_node_pose_uid": "",
    "prev_node_partner_slot": "",
    "prev_tree_name": "",
    "prev_node_name": "",
    "prev_selection_json": "",
    "prev_view_layer_name": "",
    "prev_gizmo_move": False,
    "prev_gizmo_rotate": False,
    "pose_backup_json": "",
    "f2f_anchor_local_json": "",
    "f2f_partner_local_json": "",
    "f2f_base_partner_json": "",
}


# ---------------------------------------------------------------------------
# Persisted-field helpers (safe before AND after the props.py merge)
# ---------------------------------------------------------------------------

def _de_get(de, name, default=None):
    if default is None:
        default = _DE_FIELD_DEFAULTS.get(name, "")
    if hasattr(de, name):
        try:
            return getattr(de, name)
        except Exception:
            return default
    try:
        value = de.get(name)
    except Exception:
        value = None
    if value is None:
        return default
    if isinstance(default, bool):
        return bool(value)
    return value


def _de_set(de, name, value):
    if hasattr(de, name):
        try:
            setattr(de, name, value)
            return
        except Exception:
            pass
    try:
        de[name] = value
    except Exception as exc:
        logger.debug("Could not persist dock edit field %s: %s", name, exc)


def _de_json(de, name, default):
    text = _de_get(de, name, "")
    if not text:
        return default
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return default


def _de_set_json(de, name, value):
    _de_set(de, name, json.dumps(value, separators=(",", ":")) if value else "")


# ---------------------------------------------------------------------------
# Scene / view layer / matrix helpers
# ---------------------------------------------------------------------------

def _resolve_scene_and_vl(scene_or_context):
    """Return ``(scene, view_layer)`` preferring the transaction's originating layer."""
    if isinstance(scene_or_context, bpy.types.Scene):
        scene = scene_or_context
        vl = None
    else:
        scene = getattr(scene_or_context, "scene", None) or bpy.context.scene
        vl = getattr(scene_or_context, "view_layer", None)
    if scene is None:
        return None, None
    try:
        from . import props
        name = _de_get(props.dock_edit(scene), "prev_view_layer_name", "")
    except Exception:
        name = ""
    if name and name in scene.view_layers:
        vl = scene.view_layers[name]
    if vl is None and len(scene.view_layers) > 0:
        vl = scene.view_layers[0]
    return scene, vl


def _mat_to_list(mat):
    return [[float(mat[r][c]) for c in range(4)] for r in range(4)]


def _list_to_mat(rows):
    return Matrix(rows)


def _rigid(mat):
    loc, rot, _scale = mat.decompose()
    return Matrix.LocRotScale(loc, rot, None)


def _mat_close(a, b, tol=1e-5):
    return all(abs(a[r][c] - b[r][c]) <= tol for r in range(4) for c in range(4))


def _np_mat(mat):
    return np.array([[float(mat[r][c]) for c in range(4)] for r in range(4)], dtype=np.float64)


def _apply_np(mat_np, pts):
    if len(pts) == 0:
        return np.zeros((0, 3), dtype=np.float64)
    return pts @ mat_np[:3, :3].T + mat_np[:3, 3]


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
        if m.item_type == "DNA_RNA":
            return m.item_id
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
    """Collect controller, member objects, attached ligands and drawable owners."""
    scene = context.scene
    objs = []
    seen = set()

    def _add(o):
        if o is not None and o.name not in seen and o.name in scene.objects:
            seen.add(o.name)
            objs.append(o)

    _add(geometry.find_puppet_controller(scene, puppet_id))
    members, _o2m, owners = geometry.resolve_puppet_drawables(context, puppet_id)
    for m in members:
        _add(m)
    for o in owners:
        _add(o)
    return objs


def _tolerances_for_pose(scene, pose, partner_puppet_id):
    """Read (offset_nm, rot_deg, two_fold) from the pose's partner controller entry."""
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


def _view3d_spaces():
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return []
    spaces = []
    for window in wm.windows:
        if window.screen is None:
            continue
        for area in window.screen.areas:
            if area.type != "VIEW_3D":
                continue
            for space in area.spaces:
                if space.type == "VIEW_3D":
                    spaces.append(space)
    return spaces


# ---------------------------------------------------------------------------
# Member identity: molecule, chain and residue range of a member object
# ---------------------------------------------------------------------------

def member_info(obj):
    """``(molecule, chain_id, start, end)`` of a PB domain/chain object, or None."""
    if obj is None:
        return None
    from ..utils.scene_manager import ProteinBlenderScene

    manager = ProteinBlenderScene.get_instance()
    for mol in manager.molecules.values():
        for dom in getattr(mol, "domains", {}).values():
            dobj = getattr(dom, "object", None)
            if dobj is not None and dobj.name == obj.name:
                return mol, str(dom.chain_id), int(dom.start), int(dom.end)
    return None


def member_render_matrix(obj):
    """World matrix mapping the molecule's mesh-local coordinates of ``obj`` to world."""
    from ..core import domain_space

    return obj.matrix_world @ Matrix.Translation(-domain_space.get_pivot(obj))


def _puppet_member_infos(context, puppet_id):
    members, _o2m, _owners = geometry.resolve_puppet_drawables(context, puppet_id)
    infos = []
    for m in members:
        info = member_info(m)
        if info is not None:
            infos.append((m, info))
    return infos


# ---------------------------------------------------------------------------
# Snapshot (collect -> persist -> mutate -> restore)
# ---------------------------------------------------------------------------

def _snapshot_objects(objects, view_layer):
    records = []
    for obj in objects:
        in_vl = view_layer is not None and obj.name in view_layer.objects
        records.append({
            "name": obj.name,
            "matrix_basis": _mat_to_list(obj.matrix_basis),
            "matrix_parent_inverse": _mat_to_list(obj.matrix_parent_inverse),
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
    """Restore local transforms order-independently via ``matrix_basis`` + parent inverse."""
    for rec in records:
        obj = bpy.data.objects.get(rec.get("name", ""))
        if obj is None:
            continue
        try:
            obj.lock_location = tuple(rec.get("lock_location", (False, False, False)))
            obj.lock_rotation = tuple(rec.get("lock_rotation", (False, False, False)))
            obj.lock_scale = tuple(rec.get("lock_scale", (False, False, False)))
            obj.rotation_mode = rec.get("rotation_mode", obj.rotation_mode)
            mpi = rec.get("matrix_parent_inverse")
            if mpi is not None:
                obj.matrix_parent_inverse = _list_to_mat(mpi)
            mb = rec.get("matrix_basis")
            if mb is not None:
                obj.matrix_basis = _list_to_mat(mb)
            elif rec.get("matrix_world") is not None:
                obj.matrix_world = _list_to_mat(rec["matrix_world"])
            obj.hide_viewport = bool(rec.get("hide_viewport", False))
            obj.hide_render = bool(rec.get("hide_render", False))
            obj.hide_select = bool(rec.get("hide_select", False))
            if view_layer is not None and obj.name in view_layer.objects:
                obj.hide_set(bool(rec.get("hide_get", False)), view_layer=view_layer)
        except Exception as exc:
            logger.warning("Dock Edit could not fully restore '%s': %s", obj.name, exc)
    if view_layer is not None:
        try:
            view_layer.update()
        except Exception:
            pass


def _is_thermal_modifier(mod):
    name = mod.name or ""
    if name.startswith(THERMAL_MODIFIER_PREFIX):
        return True
    low = name.lower()
    if "thermal" in low or "brownian" in low:
        return True
    group = getattr(mod, "node_group", None)
    if mod.type == "NODES" and group is not None:
        gname = group.name or ""
        return gname.startswith(THERMAL_MODIFIER_PREFIX) or "thermal" in gname.lower()
    return False


def _slot_identifier(ad):
    slot = getattr(ad, "action_slot", None)
    return str(getattr(slot, "identifier", "") or "") if slot is not None else ""


def _collect_mute_records(objects):
    """Collect (WITHOUT mutating) every animation channel Dock Edit will mute."""
    from ..utils.animation import get_fcurves_from_action

    records = []
    seen_fcurves = set()
    seen_actions = set()
    for obj in objects:
        entry = {"name": obj.name, "fcurves": [], "nla": [], "drivers": [], "modifiers": []}
        ad = getattr(obj, "animation_data", None)
        if ad is not None:
            if ad.action is not None:
                act_key = (ad.action.name, _slot_identifier(ad))
                if act_key not in seen_actions:
                    seen_actions.add(act_key)
                    for fc in get_fcurves_from_action(ad.action, ad):
                        key = act_key + (fc.data_path, int(fc.array_index))
                        if key in seen_fcurves:
                            continue
                        seen_fcurves.add(key)
                        entry["fcurves"].append({
                            "action": ad.action.name,
                            "data_path": fc.data_path,
                            "index": int(fc.array_index),
                            "was_mute": bool(fc.mute),
                        })
            for track in getattr(ad, "nla_tracks", ()):
                entry["nla"].append({"name": track.name, "was_mute": bool(track.mute)})
            for fc in getattr(ad, "drivers", ()):
                entry["drivers"].append({
                    "data_path": fc.data_path,
                    "index": int(fc.array_index),
                    "was_mute": bool(fc.mute),
                })
        for mod in obj.modifiers:
            if _is_thermal_modifier(mod):
                entry["modifiers"].append({
                    "name": mod.name,
                    "was_show_viewport": bool(mod.show_viewport),
                    "was_show_render": bool(mod.show_render),
                })
        if entry["fcurves"] or entry["nla"] or entry["drivers"] or entry["modifiers"]:
            records.append(entry)
    return records


def _fcurve_lookup(obj):
    from ..utils.animation import get_fcurves_from_action

    ad = getattr(obj, "animation_data", None)
    if ad is None or ad.action is None:
        return {}
    return {(fc.data_path, int(fc.array_index)): fc for fc in get_fcurves_from_action(ad.action, ad)}


def _set_animation_mutes(records, mute):
    """``mute=True`` mutes every recorded channel; ``False`` restores recorded values."""
    for entry in records:
        obj = bpy.data.objects.get(entry.get("name", ""))
        if obj is None:
            continue
        ad = getattr(obj, "animation_data", None)
        try:
            if entry.get("fcurves"):
                lookup = _fcurve_lookup(obj)
                for rec in entry["fcurves"]:
                    fc = lookup.get((rec["data_path"], int(rec["index"])))
                    if fc is not None:
                        fc.mute = True if mute else bool(rec.get("was_mute", False))
            if ad is not None:
                for rec in entry.get("nla", ()):
                    track = ad.nla_tracks.get(rec.get("name", ""))
                    if track is not None:
                        track.mute = True if mute else bool(rec.get("was_mute", False))
                if entry.get("drivers"):
                    drivers = {(fc.data_path, int(fc.array_index)): fc for fc in ad.drivers}
                    for rec in entry["drivers"]:
                        fc = drivers.get((rec["data_path"], int(rec["index"])))
                        if fc is not None:
                            fc.mute = True if mute else bool(rec.get("was_mute", False))
            for rec in entry.get("modifiers", ()):
                mod = obj.modifiers.get(rec.get("name", ""))
                if mod is None:
                    continue
                if mute:
                    mod.show_viewport = False
                    mod.show_render = False
                else:
                    mod.show_viewport = bool(rec.get("was_show_viewport", True))
                    mod.show_render = bool(rec.get("was_show_render", True))
        except Exception as exc:
            logger.warning("Dock Edit animation guard failed on '%s': %s", obj.name, exc)


def _collect_isolation(scene, view_layer, keep_names):
    """Collect (WITHOUT mutating) the scene objects Dock Edit will hide."""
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
    return hidden


def _apply_isolation(hidden_records, view_layer):
    if view_layer is None:
        return
    for rec in hidden_records:
        obj = bpy.data.objects.get(rec.get("name", ""))
        if obj is not None and obj.name in view_layer.objects:
            obj.hide_set(True, view_layer=view_layer)


def _restore_hidden_scene_objects(hidden_records, view_layer):
    if view_layer is None:
        return
    for rec in hidden_records:
        obj = bpy.data.objects.get(rec.get("name", ""))
        if obj is not None and obj.name in view_layer.objects:
            try:
                obj.hide_set(bool(rec.get("hide_get", False)), view_layer=view_layer)
            except Exception:
                pass


def _collect_selection(view_layer):
    if view_layer is None:
        return {"selected": [], "active": ""}
    selected = []
    for obj in view_layer.objects:
        try:
            if obj.select_get(view_layer=view_layer):
                selected.append(obj.name)
        except Exception:
            pass
    active = view_layer.objects.active
    return {"selected": selected, "active": active.name if active is not None else ""}


def _restore_selection(record, view_layer):
    if view_layer is None or not isinstance(record, dict):
        return
    wanted = set(record.get("selected", ()))
    for obj in view_layer.objects:
        try:
            obj.select_set(obj.name in wanted, view_layer=view_layer)
        except Exception:
            pass
    active = bpy.data.objects.get(record.get("active", "") or "")
    try:
        view_layer.objects.active = active if (active is not None and active.name in view_layer.objects) else None
    except Exception:
        pass


def _collect_gizmos():
    spaces = _view3d_spaces()
    if not spaces:
        return False, False
    sp = spaces[0]
    return (bool(getattr(sp, "show_gizmo_object_translate", False)),
            bool(getattr(sp, "show_gizmo_object_rotate", False)))


def _set_gizmos(move, rotate):
    for sp in _view3d_spaces():
        try:
            sp.show_gizmo_object_translate = bool(move)
            sp.show_gizmo_object_rotate = bool(rotate)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Pose (de)serialization, backup and rollback
# ---------------------------------------------------------------------------

def _rna_to_dict(struct):
    data = {}
    for prop in struct.bl_rna.properties:
        ident = prop.identifier
        if ident == "rna_type" or prop.type == "COLLECTION":
            continue
        try:
            value = getattr(struct, ident)
        except Exception:
            continue
        if prop.type == "POINTER":
            if value is not None and isinstance(value, bpy.types.ID):
                data[ident] = {"__id__": value.name}
            continue
        if prop.type in {"STRING", "ENUM"}:
            if prop.type == "ENUM" and getattr(prop, "is_enum_flag", False):
                data[ident] = sorted(value)
            else:
                data[ident] = value
        elif prop.type in {"BOOLEAN", "INT", "FLOAT"}:
            if getattr(prop, "is_array", False) or getattr(prop, "array_length", 0) > 0:
                data[ident] = [float(v) if prop.type == "FLOAT" else v for v in value]
            else:
                data[ident] = value
    return data


def _dict_to_rna(struct, data):
    for ident, value in data.items():
        if ident in {"rna_type"}:
            continue
        prop = struct.bl_rna.properties.get(ident)
        if prop is None or prop.is_readonly:
            continue
        try:
            if prop.type == "POINTER":
                if isinstance(value, dict) and "__id__" in value:
                    images = getattr(bpy.data, "images", None)
                    target = images.get(value["__id__"]) if images is not None else None
                    if target is not None:
                        setattr(struct, ident, target)
                continue
            if prop.type == "ENUM" and getattr(prop, "is_enum_flag", False):
                setattr(struct, ident, set(value))
            else:
                setattr(struct, ident, value)
        except Exception as exc:
            logger.debug("Pose restore skipped %s: %s", ident, exc)


def _serialize_pose(pose):
    data = _rna_to_dict(pose)
    data.pop("color_choice", None)  # menu index is derived from color_uid
    data["__transforms__"] = [_rna_to_dict(t) for t in pose.transforms]
    data["__colors__"] = [
        (_rna_to_dict(v), [_rna_to_dict(m) for m in v.members])
        for v in pose.color_variants
    ]
    return data


def _deserialize_pose(pose, data):
    _dict_to_rna(pose, {k: v for k, v in data.items() if not k.startswith("__")})
    pose.transforms.clear()
    for tdata in data.get("__transforms__", ()):
        t = pose.transforms.add()
        _dict_to_rna(t, tdata)
    if "__colors__" in data:
        pose.color_variants.clear()
        for settings, members in data["__colors__"]:
            variant = pose.color_variants.add()
            _dict_to_rna(variant, settings)
            for member in members:
                _dict_to_rna(variant.members.add(), member)


def _pose_index(scene, uid):
    for i, p in enumerate(getattr(scene, "pose_library", ())):
        if p.uid == uid:
            return i
    return -1


def _created_uids(de):
    return [u for u in (_de_get(de, "created_pose_uid", "") or "").split(",") if u]


def _add_created_uid(de, uid):
    uids = _created_uids(de)
    if uid and uid not in uids:
        uids.append(uid)
    _de_set(de, "created_pose_uid", ",".join(uids))


def _backup_pose_once(scene, de, uid):
    """Back up an EXISTING (pre-session) pose before Dock Edit overwrites it."""
    if not uid or uid in _created_uids(de):
        return
    backups = _de_json(de, "pose_backup_json", {})
    if uid in backups:
        return
    pose = geometry.find_pose_by_uid(scene, uid)
    if pose is None:
        return
    backups[uid] = _serialize_pose(pose)
    _de_set_json(de, "pose_backup_json", backups)


def _rollback_authoring(scene, de):
    """Undo pose-library and node changes made during this Dock Edit session."""
    for uid in _created_uids(de):
        idx = _pose_index(scene, uid)
        if idx >= 0:
            scene.pose_library.remove(idx)
    backups = _de_json(de, "pose_backup_json", {})
    for uid, data in backups.items():
        idx = _pose_index(scene, uid)
        if idx < 0:
            scene.pose_library.add()
            idx = len(scene.pose_library) - 1
        _deserialize_pose(scene.pose_library[idx], data)
    if hasattr(scene, "active_pose_index") and len(scene.pose_library) > 0:
        if scene.active_pose_index >= len(scene.pose_library):
            scene.active_pose_index = len(scene.pose_library) - 1

    tree_name = _de_get(de, "prev_tree_name", "")
    node_name = _de_get(de, "prev_node_name", "")
    if tree_name and node_name:
        tree = bpy.data.node_groups.get(tree_name)
        node = tree.nodes.get(node_name) if tree is not None else None
        if node is not None:
            if hasattr(node, "dock_pose_uid"):
                node.dock_pose_uid = _de_get(de, "prev_node_pose_uid", "")
            if hasattr(node, "partner_slot"):
                node.partner_slot = _de_get(de, "prev_node_partner_slot", "")


# ---------------------------------------------------------------------------
# Sampled surface points (owner-local caches: drags never re-evaluate geometry)
# ---------------------------------------------------------------------------

def invalidate_point_cache(puppet_id=None):
    if puppet_id is None:
        _POINT_CACHE.clear()
        _OWNER_CACHE.clear()
    else:
        _POINT_CACHE.pop(puppet_id, None)
        _OWNER_CACHE.pop(puppet_id, None)


def _owner_signature(owners):
    return tuple(
        (o.name, getattr(getattr(o, "data", None), "name", ""), len(o.modifiers)) for o in owners
    )


def _puppet_point_cache(context, puppet_id):
    from ..core import evaluated_bounds as ev_bounds

    _members, _o2m, owners = geometry.resolve_puppet_drawables(context, puppet_id)
    sig = _owner_signature(owners)
    cached = _POINT_CACHE.get(puppet_id)
    if cached is not None and cached["sig"] == sig:
        return cached
    chunks = []
    names = {o.name for o in owners}
    if names:
        for name, world_bu, _radii, _lin in ev_bounds.evaluated_points(context, names):
            obj = bpy.data.objects.get(name)
            if obj is None or len(world_bu) == 0:
                continue
            inv = _np_mat(obj.matrix_world.inverted_safe())
            chunks.append((name, _apply_np(inv, np.asarray(world_bu, dtype=np.float64))))
    total = sum(len(c[1]) for c in chunks)
    entries = []
    for name, pts in chunks:
        keep = max(8, int(round(SURFACE_POINTS_PER_PUPPET * len(pts) / max(total, 1))))
        if len(pts) > keep:
            idx = np.linspace(0, len(pts) - 1, keep).astype(np.int64)
            pts = pts[idx]
        entries.append((name, pts))
    cached = {"sig": sig, "entries": entries}
    if total > 0:
        _POINT_CACHE[puppet_id] = cached
    return cached


def puppet_world_points_nm(context, puppet_id):
    """Cached evaluated surface sample of ``puppet_id`` in world nanometres."""
    cached = _puppet_point_cache(context, puppet_id)
    out = []
    for name, local in cached["entries"]:
        obj = bpy.data.objects.get(name)
        if obj is None:
            continue
        out.append(_apply_np(_np_mat(obj.matrix_world), local) * geometry.NM_PER_BU)
    if not out:
        return np.zeros((0, 3), dtype=np.float64)
    return np.concatenate(out, axis=0)


def _nearest(pts_ref, pts_query):
    """``(distances, indices)`` of each query point's nearest reference point."""
    if len(pts_ref) == 0 or len(pts_query) == 0:
        return np.zeros(0), np.zeros(0, dtype=np.int64)
    try:
        from scipy.spatial import cKDTree
        d, idx = cKDTree(pts_ref).query(pts_query)
        return np.asarray(d, dtype=np.float64), np.asarray(idx, dtype=np.int64)
    except Exception:
        d_out = np.empty(len(pts_query))
        i_out = np.empty(len(pts_query), dtype=np.int64)
        for start in range(0, len(pts_query), 200):
            sub = pts_query[start:start + 200]
            diff = sub[:, None, :] - pts_ref[None, :, :]
            d2 = np.einsum("bki,bki->bk", diff, diff)
            idx = np.argmin(d2, axis=1)
            d_out[start:start + 200] = np.sqrt(d2[np.arange(len(sub)), idx])
            i_out[start:start + 200] = idx
        return d_out, i_out


def _count_clashes(pts_a, pts_b, cutoff=CLASH_CUTOFF_NM):
    d, _idx = _nearest(pts_a, pts_b)
    return int(np.sum(d < cutoff)) if len(d) else 0


# ---------------------------------------------------------------------------
# Live diagnostics (cached points; same readout as geometry.compute_interface_*)
# ---------------------------------------------------------------------------

def _rigid_rel(ctrl_a, ctrl_b):
    return _rigid(ctrl_a.matrix_world).inverted() @ _rigid(ctrl_b.matrix_world)


def _saved_patch_in_frames(pts_a_nm, pts_b_nm, a_rigid, b_rigid, saved_rel):
    """Saved-dock interface contact midpoint in anchor and partner rigid controller frames (BU).

    Maps ``pts_b_nm`` back to the saved dock placement so the patch stays invariant
    as the user moves or rotates the partner (matching ``engine.py``'s fixed patch).
    """
    if len(pts_a_nm) == 0 or len(pts_b_nm) == 0:
        return None, None
    b_saved = a_rigid @ saved_rel
    delta = _np_mat(b_saved @ b_rigid.inverted_safe())
    pts_b_saved_nm = _apply_np(delta, pts_b_nm * geometry.BU_PER_NM) * geometry.NM_PER_BU
    d, idx = _nearest(pts_a_nm, pts_b_saved_nm)
    min_d = float(d.min())
    close = d <= (min_d + 0.35)
    c_b = pts_b_saved_nm[close].mean(axis=0)
    c_a = pts_a_nm[idx[close]].mean(axis=0)
    mid_bu = Vector(0.5 * (c_a + c_b) * geometry.BU_PER_NM)
    patch_in_a = a_rigid.inverted_safe() @ mid_bu
    patch_in_b = saved_rel.inverted_safe() @ patch_in_a
    return patch_in_a, patch_in_b


def compute_live_diagnostics(context, anchor_puppet_id, partner_puppet_id, saved_rel=None,
                             tol_offset_nm=0.55, tol_rot_deg=45.0, two_fold=False):
    scene = context.scene
    pts_a = puppet_world_points_nm(context, anchor_puppet_id)
    pts_b = puppet_world_points_nm(context, partner_puppet_id)

    clashes = 0
    min_dist_nm = math.inf
    contact_a = np.zeros(3)
    contact_b = np.zeros(3)
    normal = np.array([0.0, 0.0, 1.0])
    have_points = len(pts_a) > 0 and len(pts_b) > 0
    if have_points:
        d, idx = _nearest(pts_a, pts_b)
        min_dist_nm = float(d.min())
        clashes = int(np.sum(d < CLASH_CUTOFF_NM))
        close = d <= (min_dist_nm + 0.35)
        contact_b = pts_b[close].mean(axis=0)
        contact_a = pts_a[idx[close]].mean(axis=0)
        vec = contact_b - contact_a
        vn = float(np.linalg.norm(vec))
        if vn > 1e-6:
            normal = vec / vn
        else:
            dv = pts_b.mean(axis=0) - pts_a.mean(axis=0)
            dn = float(np.linalg.norm(dv))
            normal = dv / dn if dn > 1e-6 else np.array([0.0, 0.0, 1.0])

    offset_nm = 0.0
    rot_deg = 0.0
    available = True
    patch_world_a = Vector(contact_a * geometry.BU_PER_NM)
    patch_world_b = Vector(contact_b * geometry.BU_PER_NM)
    ctrl_a = geometry.find_puppet_controller(scene, anchor_puppet_id)
    ctrl_b = geometry.find_puppet_controller(scene, partner_puppet_id)
    if ctrl_a is not None and ctrl_b is not None and saved_rel is not None:
        a_rigid = _rigid(ctrl_a.matrix_world)
        b_rigid = _rigid(ctrl_b.matrix_world)
        live_rel = a_rigid.inverted_safe() @ b_rigid
        patch_in_a, patch_in_b = _saved_patch_in_frames(pts_a, pts_b, a_rigid, b_rigid, saved_rel)
        if patch_in_a is not None and patch_in_b is not None:
            patch_world_a = a_rigid @ patch_in_a
            patch_world_b = b_rigid @ patch_in_b
            offset_nm = float((patch_world_b - patch_world_a).length) * geometry.NM_PER_BU
        else:
            offset_nm = float((live_rel.to_translation() - saved_rel.to_translation()).length) * geometry.NM_PER_BU
        q_live = live_rel.to_quaternion().normalized()
        q_saved = saved_rel.to_quaternion().normalized()
        rot_deg = geometry.rotation_error_deg(
            (q_live.w, q_live.x, q_live.y, q_live.z),
            (q_saved.w, q_saved.x, q_saved.y, q_saved.z),
            two_fold_symmetry=two_fold,
        )
    elif saved_rel is not None:
        available = False

    offset_ok = offset_nm <= tol_offset_nm + 1e-6
    rot_ok = rot_deg <= tol_rot_deg + 1e-6
    passes = bool(available and have_points and offset_ok and rot_ok)
    if not have_points:
        status = "Geometry unavailable: no evaluated surface points"
    elif not available:
        status = "Geometry unavailable: missing puppet controller"
    elif offset_ok and rot_ok:
        status = f"{offset_nm:.2f} nm, {rot_deg:.0f} deg - Geometry passes"
    elif not offset_ok and not rot_ok:
        status = (f"Would miss: offset {offset_nm:.2f} nm > {tol_offset_nm:.2f} nm, "
                  f"rotation {rot_deg:.0f} deg > {tol_rot_deg:.0f} deg")
    elif not offset_ok:
        status = f"Would miss: offset {offset_nm:.2f} nm > {tol_offset_nm:.2f} nm"
    else:
        status = f"Would miss: rotation {rot_deg:.0f} deg > {tol_rot_deg:.0f} deg"
    if have_points and clashes:
        status += f" | {clashes} clash point(s)"

    return {
        "clashes": clashes,
        "min_dist_nm": min_dist_nm if math.isfinite(min_dist_nm) else 0.0,
        "offset_nm": offset_nm,
        "rot_deg": rot_deg,
        "passes": passes,
        "status": status,
        "contact_anchor_bu": patch_world_a,
        "contact_partner_bu": patch_world_b,
        "contact_normal_bu": Vector(normal),
    }


def _saved_rel_for(scene, de, pose):
    if pose is None:
        return None
    rel = geometry.extract_pose_controller_relative(
        scene, pose, de.anchor_puppet_id, de.partner_puppet_id
    )
    return _rigid(rel) if rel is not None else None


def refresh_live_diagnostics(context, reference_rel=None):
    """Recompute live clash count, acceptance status, and GPU overlay anchor points."""
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if not de.active:
        return None

    pose = geometry.find_pose_by_uid(scene, de.pose_uid)
    tol_offset, tol_rot, two_fold = _tolerances_for_pose(scene, pose, de.partner_puppet_id)
    if reference_rel is None and de.previewing_worst_case:
        backup = _de_json(de, "worst_case_backup_json", None)
        if isinstance(backup, dict) and backup.get("reference_rel"):
            reference_rel = _list_to_mat(backup["reference_rel"])
    saved_rel = reference_rel if reference_rel is not None else _saved_rel_for(scene, de, pose)
    info = compute_live_diagnostics(
        context, de.anchor_puppet_id, de.partner_puppet_id, saved_rel=saved_rel,
        tol_offset_nm=tol_offset, tol_rot_deg=tol_rot, two_fold=two_fold,
    )

    de.live_offset_nm = float(info["offset_nm"])
    de.live_rot_deg = float(info["rot_deg"])
    de.live_clashes = int(info["clashes"])
    de.live_passes = bool(info["passes"])
    de.live_status = str(info["status"])

    _OVERLAY_STATE["scene_name"] = scene.name
    _OVERLAY_STATE["contact_anchor_bu"] = info["contact_anchor_bu"]
    _OVERLAY_STATE["contact_partner_bu"] = info["contact_partner_bu"]
    _OVERLAY_STATE["contact_normal_bu"] = info["contact_normal_bu"]
    _OVERLAY_STATE["tol_offset_nm"] = tol_offset
    _OVERLAY_STATE["tol_rot_deg"] = tol_rot
    _OVERLAY_STATE["passes"] = bool(info["passes"])

    _tag_view3d_redraw()
    return info


# ---------------------------------------------------------------------------
# Move: Whole Protein | One Part, partner lock and selection redirect (DP2)
# ---------------------------------------------------------------------------

def _puppet_object_map(context, puppet_id):
    """``{object name: logical member name}`` for every object of ``puppet_id``.

    The controller maps to itself; drawables and ligands map to their member.
    """
    scene = context.scene
    cached = _OWNER_CACHE.get(puppet_id)
    if cached is not None and all(n in bpy.data.objects for n in cached["names"]):
        return cached
    members, o2m, owners = geometry.resolve_puppet_drawables(context, puppet_id)
    mapping = {}
    for m in members:
        mapping[m.name] = m.name
    for o in owners:
        idx = o2m.get(o.name)
        if idx is not None and 0 <= idx < len(members):
            mapping[o.name] = members[idx].name
    ctrl = geometry.find_puppet_controller(scene, puppet_id)
    ctrl_name = ctrl.name if ctrl is not None else ""
    if ctrl_name:
        mapping[ctrl_name] = ctrl_name
    cached = {
        "map": mapping,
        "controller": ctrl_name,
        "members": [m.name for m in members],
        "names": set(mapping.keys()),
    }
    _OWNER_CACHE[puppet_id] = cached
    return cached


def _owning_puppet(context, de, obj):
    """``(puppet_id, mapped object name)`` for ``obj`` or one of its parents."""
    maps = (
        (de.anchor_puppet_id, _puppet_object_map(context, de.anchor_puppet_id)),
        (de.partner_puppet_id, _puppet_object_map(context, de.partner_puppet_id)),
    )
    cur = obj
    depth = 0
    while cur is not None and depth < 32:
        for pid, cached in maps:
            mapped = cached["map"].get(cur.name)
            if mapped is not None:
                return pid, mapped
        cur = cur.parent
        depth += 1
    return "", ""


def _set_selection(view_layer, names, active_name):
    wanted = set(names)
    for obj in list(bpy.context.selected_objects) if bpy.context.view_layer == view_layer else view_layer.objects:
        if obj.name not in wanted:
            try:
                obj.select_set(False, view_layer=view_layer)
            except Exception:
                pass
    for name in wanted:
        obj = bpy.data.objects.get(name)
        if obj is not None and obj.name in view_layer.objects:
            try:
                obj.select_set(True, view_layer=view_layer)
            except Exception:
                pass
    active = bpy.data.objects.get(active_name) if active_name else None
    if active is not None and active.name in view_layer.objects:
        view_layer.objects.active = active


def redirect_selection(context):
    """Route any selected member/ligand/drawable to its puppet controller (``WHOLE``)
    or logical member (``PART``); the locked partner never stays selected.

    Called by ``handlers/selection_sync.py`` whenever the selection changes during
    Dock Edit. Returns True when the selection was changed.
    """
    from . import props

    scene = getattr(context, "scene", None)
    if scene is None:
        return False
    de = props.dock_edit(scene)
    if not de.active:
        return False
    vl = getattr(context, "view_layer", None)
    if vl is None:
        return False

    try:
        selected = [o for o in context.selected_objects]
    except Exception:
        return False
    active = vl.objects.active
    if not selected:
        return False
    locked_pid = de.partner_puppet_id if de.lock_partner else ""

    focus = active if (active is not None and active in selected) else selected[0]
    if de.move_mode == "WHOLE":
        pid, _mapped = _owning_puppet(context, de, focus)
        if not pid:
            for o in selected:
                pid, _mapped = _owning_puppet(context, de, o)
                if pid:
                    break
        if not pid:
            return False
        if pid == locked_pid:
            pid = de.anchor_puppet_id
        ctrl_name = _puppet_object_map(context, pid)["controller"]
        if not ctrl_name:
            return False
        if ({o.name for o in selected} == {ctrl_name}
                and active is not None and active.name == ctrl_name):
            return False
        _set_selection(vl, [ctrl_name], ctrl_name)
        return True

    wanted = []
    active_name = ""
    for o in selected:
        pid, mapped = _owning_puppet(context, de, o)
        if not pid or pid == locked_pid:
            continue
        if mapped not in wanted:
            wanted.append(mapped)
        if o == focus:
            active_name = mapped
    if not active_name and wanted:
        active_name = wanted[0]
    current = {o.name for o in selected}
    if current == set(wanted) and (active is not None and active.name == active_name or not wanted):
        return False
    _set_selection(vl, wanted, active_name)
    return True


def _apply_move_mode(context):
    """``WHOLE``: members selectable but transform-locked (controllers move the rigid
    puppet; G/R/S can never tear a dimer). ``PART``: members move individually.
    ``hide_select`` is only ever set on the locked partner."""
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if not de.active:
        return
    whole = de.move_mode == "WHOLE"
    for pid in (de.anchor_puppet_id, de.partner_puppet_id):
        locked = bool(de.lock_partner) and pid == de.partner_puppet_id
        ctrl = geometry.find_puppet_controller(scene, pid)
        objs = _puppet_all_objects(context, pid)
        members, _o2m, _owners = geometry.resolve_puppet_drawables(context, pid)
        member_names = {m.name for m in members}
        for obj in objs:
            obj.hide_select = locked
            if ctrl is not None and obj.name == ctrl.name:
                flag = locked
            elif obj.name in member_names:
                flag = locked or whole
            else:
                # Ligands / morph outputs riding on a member: same guard as members.
                flag = locked or whole
            obj.lock_location = (flag, flag, flag)
            obj.lock_rotation = (flag, flag, flag)
            obj.lock_scale = (flag, flag, flag)

    vl = context.view_layer
    if vl is not None:
        selected = []
        try:
            selected = list(context.selected_objects)
        except Exception:
            pass
        if not selected or de.move_mode == "WHOLE":
            target_pid = de.anchor_puppet_id if de.lock_partner else de.partner_puppet_id
            ctrl = geometry.find_puppet_controller(scene, target_pid)
            if ctrl is not None and ctrl.name in vl.objects:
                _set_selection(vl, [ctrl.name], ctrl.name)
        else:
            redirect_selection(context)


def _apply_partner_lock(context):
    _apply_move_mode(context)


# ---------------------------------------------------------------------------
# Face to Face frames + absolute Twist/Gap (persisted on PB_DockEditState)
# ---------------------------------------------------------------------------

def _f2f_state(de):
    anchor = _de_json(de, "f2f_anchor_local_json", None)
    base = _de_json(de, "f2f_base_partner_json", None)
    if not isinstance(anchor, dict) or not isinstance(base, dict):
        return None, None
    if "point" not in anchor or "normal" not in anchor or "base_rel" not in base:
        return None, None
    return anchor, base


def _anchor_frame_world(ctrl_a, anchor_local):
    a_mw = ctrl_a.matrix_world
    pa = a_mw @ Vector(anchor_local["point"])
    na = (a_mw.to_quaternion() @ Vector(anchor_local["normal"])).normalized()
    if na.length < 1e-9:
        na = Vector((0.0, 0.0, 1.0))
    return pa, na


def _f2f_partner_world(ctrl_a, anchor_local, base_rel, twist_deg, gap_nm):
    pa, na = _anchor_frame_world(ctrl_a, anchor_local)
    base_w = ctrl_a.matrix_world @ base_rel
    rot = Matrix.Rotation(math.radians(twist_deg), 4, na)
    return (Matrix.Translation(pa + na * (gap_nm * geometry.BU_PER_NM)) @ rot
            @ Matrix.Translation(-pa) @ base_w)


def _f2f_store(de, ctrl_a, ctrl_b, anchor_local, partner_local, base_rel, twist, gap):
    _de_set_json(de, "f2f_anchor_local_json", anchor_local)
    if partner_local is not None:
        _de_set_json(de, "f2f_partner_local_json", partner_local)
    _de_set_json(de, "f2f_base_partner_json", {
        "base_rel": _mat_to_list(base_rel),
        "last_twist": float(twist),
        "last_gap": float(gap),
        "last_rel": _mat_to_list(ctrl_a.matrix_world.inverted_safe() @ ctrl_b.matrix_world),
    })


def _f2f_init_from_contact(context, info, gap_nm):
    """Define the Twist/Gap frame so the CURRENT placement is (twist 0, gap ``gap_nm``)."""
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    ctrl_a = geometry.find_puppet_controller(scene, de.anchor_puppet_id)
    ctrl_b = geometry.find_puppet_controller(scene, de.partner_puppet_id)
    if ctrl_a is None or ctrl_b is None or info is None:
        return
    pa = Vector(info["contact_anchor_bu"])
    na = Vector(info["contact_normal_bu"]).normalized()
    if na.length < 1e-9:
        na = Vector((0.0, 0.0, 1.0))
    a_inv = ctrl_a.matrix_world.inverted_safe()
    anchor_local = {
        "point": list(a_inv @ pa),
        "normal": list(ctrl_a.matrix_world.to_quaternion().inverted() @ na),
    }
    base_w = Matrix.Translation(-na * (gap_nm * geometry.BU_PER_NM)) @ ctrl_b.matrix_world
    _f2f_store(de, ctrl_a, ctrl_b, anchor_local, None, a_inv @ base_w, 0.0, gap_nm)


def _f2f_apply_params(context):
    """Place the partner ABSOLUTELY from the stored base frame (undo/reload safe)."""
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    ctrl_a = geometry.find_puppet_controller(scene, de.anchor_puppet_id)
    ctrl_b = geometry.find_puppet_controller(scene, de.partner_puppet_id)
    if ctrl_a is None or ctrl_b is None or de.lock_partner:
        return False
    anchor_local, base = _f2f_state(de)
    if anchor_local is None:
        info = refresh_live_diagnostics(context)
        _f2f_init_from_contact(context, info, float(de.gap_nm))
        anchor_local, base = _f2f_state(de)
        if anchor_local is None:
            return False
    base_rel = _list_to_mat(base["base_rel"])
    last_twist = float(base.get("last_twist", 0.0))
    last_gap = float(base.get("last_gap", 0.0))
    live_rel = ctrl_a.matrix_world.inverted_safe() @ ctrl_b.matrix_world
    last_rel = base.get("last_rel")
    if last_rel is not None and not _mat_close(live_rel, _list_to_mat(last_rel), 1e-5):
        # The partner was moved by hand since: re-base so the hand placement equals
        # (last_twist, last_gap) and the sliders keep working absolutely from it.
        pa, na = _anchor_frame_world(ctrl_a, anchor_local)
        base_w = (Matrix.Translation(pa) @ Matrix.Rotation(math.radians(-last_twist), 4, na)
                  @ Matrix.Translation(-(pa + na * (last_gap * geometry.BU_PER_NM)))
                  @ ctrl_b.matrix_world)
        base_rel = ctrl_a.matrix_world.inverted_safe() @ base_w
    twist = float(de.twist_deg)
    gap = float(de.gap_nm)
    ctrl_b.matrix_world = _f2f_partner_world(ctrl_a, anchor_local, base_rel, twist, gap)
    context.view_layer.update()
    _f2f_store(de, ctrl_a, ctrl_b, anchor_local, None, base_rel, twist, gap)
    return True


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
        if prop_name in ("move_mode", "lock_partner"):
            _apply_move_mode(context)
        elif prop_name in ("twist_deg", "gap_nm"):
            if not de.lock_partner:
                _f2f_apply_params(context)
            refresh_live_diagnostics(context)
    finally:
        _UPDATING_PARAMS = False


# ---------------------------------------------------------------------------
# Capture / apply complex poses
# ---------------------------------------------------------------------------

def _capture_supports_preserve(capture_fn):
    try:
        import inspect
        return "preserve_other_puppets" in inspect.signature(capture_fn).parameters
    except (TypeError, ValueError):
        return False


_PARTNER_META_FIELDS = (
    "capture_offset_nm", "capture_rotation_deg", "two_fold_symmetry",
)


def _capture_complex_pose(context, pose, anchor_puppet_id, partner_puppet_id, thumbnail=True):
    """Capture anchor + partner into ``pose`` while preserving untouched puppets and
    the partner's authored tolerances; caches dock patches/baseline."""
    from datetime import datetime
    from ..panels import pose_library_panel

    scene = context.scene
    before = _serialize_pose(pose)
    old_ids = [p for p in (pose.puppet_ids or "").split(",") if p]
    edited = {anchor_puppet_id, partner_puppet_id}
    if anchor_puppet_id in old_ids and partner_puppet_id in old_ids:
        ordered = list(old_ids)
    else:
        ordered = [anchor_puppet_id, partner_puppet_id] + [p for p in old_ids if p not in edited]
    capture_ids = [p for p in ordered if p in edited]
    old_meta = {}
    for t in before.get("__transforms__", ()):
        if t.get("is_controller"):
            old_meta[t.get("puppet_id", "")] = {k: t[k] for k in _PARTNER_META_FIELDS if k in t}

    capture_fn = getattr(pose_library_panel, "capture_pose_into", None)
    if capture_fn is not None:
        if _capture_supports_preserve(capture_fn):
            capture_fn(context, pose, capture_ids, preserve_other_puppets=True)
        else:
            capture_fn(context, pose, capture_ids)
    else:
        pose.transforms.clear()
        pose.puppet_ids = ",".join(capture_ids)
        for pid in capture_ids:
            pose_library_panel.capture_puppet(context, pose, pid)
        pose_library_panel.capture_filaments(context, pose)

    # Re-add untouched partner puppets of 3+ puppet poses and restore the order.
    present = {t.puppet_id for t in pose.transforms}
    for tdata in before.get("__transforms__", ()):
        pid = tdata.get("puppet_id", "")
        if pid in edited or pid in present:
            continue
        t = pose.transforms.add()
        _dict_to_rna(t, tdata)
    pose.puppet_ids = ",".join(ordered)
    names = []
    for pid in ordered:
        it = geometry.find_puppet_item(scene, pid)
        names.append(it.name if it is not None else pid)
    pose.puppet_names = ", ".join(names)

    # Restore authored dock tolerances on every recaptured controller entry.
    for t in pose.transforms:
        if not getattr(t, "is_controller", False):
            continue
        meta = old_meta.get(t.puppet_id)
        if meta:
            for key, value in meta.items():
                if hasattr(t, key):
                    try:
                        setattr(t, key, value)
                    except Exception:
                        pass

    if not pose.uid:
        pose.uid = uuid.uuid4().hex
    pose.modified_timestamp = datetime.now().isoformat()

    # Partner controller entry: rigid anchor-relative transform (same basis as apply).
    pose_anchor = ordered[0] if ordered else anchor_puppet_id
    ctrl_anchor = geometry.find_puppet_controller(scene, pose_anchor)
    anchor_rigid = _rigid(ctrl_anchor.matrix_world) if ctrl_anchor is not None else None
    partner_entry = None
    for pid in capture_ids:
        if pid == pose_anchor or anchor_rigid is None:
            continue
        ctrl = geometry.find_puppet_controller(scene, pid)
        if ctrl is None:
            continue
        entry = None
        for t in pose.transforms:
            if t.puppet_id == pid and getattr(t, "is_controller", False):
                entry = t
                break
        if entry is None:
            entry = pose.transforms.add()
            entry.puppet_id = pid
            it = geometry.find_puppet_item(scene, pid)
            entry.puppet_name = it.name if it is not None else pid
            entry.object_name = ctrl.name
            entry.is_controller = True
            if hasattr(entry, "slot_id"):
                entry.slot_id = f"{pid}:controller"
            meta = old_meta.get(pid)
            if meta:
                for key, value in meta.items():
                    if hasattr(entry, key):
                        setattr(entry, key, value)
        rel_fn = getattr(pose_library_panel, "anchor_relative_transform", None)
        if rel_fn is not None:
            rel_loc, rel_q = rel_fn(ctrl_anchor.matrix_world, ctrl.matrix_world)
            rel_loc = Vector(rel_loc)
            rel_q = Quaternion(rel_q).normalized()
        else:
            rel = anchor_rigid.inverted() @ _rigid(ctrl.matrix_world)
            rel_loc = rel.to_translation()
            rel_q = rel.to_quaternion().normalized()
        if hasattr(entry, "anchor_puppet_id"):
            entry.anchor_puppet_id = pose_anchor
        if hasattr(entry, "has_anchor_relative"):
            entry.has_anchor_relative = True
        if hasattr(entry, "anchor_relative_location"):
            entry.anchor_relative_location = tuple(rel_loc)
        if hasattr(entry, "anchor_relative_rotation"):
            entry.anchor_relative_rotation = (rel_q.w, rel_q.x, rel_q.y, rel_q.z)
        if pid == partner_puppet_id:
            partner_entry = entry

    if partner_entry is not None:
        a_id, b_id = pose_anchor, partner_puppet_id
        try:
            shape_a = geometry.build_puppet_shape(context, a_id, pose_uids=[pose.uid])
            shape_b = geometry.build_puppet_shape(context, b_id, pose_uids=[pose.uid])
            try:
                dock = geometry.extract_dock_spec(
                    scene, pose, 0, 1, shape_a, shape_b, partner_slot=b_id
                )
                if hasattr(partner_entry, "dock_patches_json"):
                    partner_entry.dock_patches_json = json.dumps({
                        "patch_anchor_nm": list(dock.patch_anchor_nm),
                        "patch_partner_nm": list(dock.patch_partner_nm),
                    })
                if hasattr(partner_entry, "baseline_overlap_json"):
                    partner_entry.baseline_overlap_json = json.dumps({
                        "baseline_overlap_nm": float(dock.baseline_overlap_nm),
                    })
            finally:
                geometry.release_frozen_datablocks(shape_a.frozen_datablocks)
                geometry.release_frozen_datablocks(shape_b.frozen_datablocks)
        except Exception as exc:
            logger.debug("Could not cache dock baseline overlap on pose: %s", exc)

    if thumbnail:
        try:
            from ..core.pose_thumbnail import capture_pose_thumbnail
            capture_pose_thumbnail(context, pose)
        except Exception as exc:
            pose.thumbnail_stale = True
            logger.warning("Dock thumbnail capture failed for '%s': %s", pose.name, exc)
    elif hasattr(pose, "thumbnail_stale"):
        pose.thumbnail_stale = True


def _pose_entry_matrix(t):
    from mathutils import Euler

    loc = Vector(t.location)
    rot = Euler(t.rotation_euler).to_quaternion()
    return Matrix.LocRotScale(loc, rot, Vector(t.scale))


def _apply_pose_transforms_only(context, pose, puppet_ids):
    """Apply ONLY transforms of ``puppet_ids`` from ``pose`` (never colors/filaments,
    never puppets outside the transaction)."""
    from ..panels import pose_library_panel

    scene = context.scene
    wanted = [p for p in puppet_ids if p]
    resolve = getattr(pose_library_panel, "resolve_transform_object", None)
    rows = {it.item_id: it for it in scene.outliner_items if "_ref_" not in it.item_id}
    try:
        pose_library_panel.backfill_slot_ids(scene, pose)
    except Exception:
        pass

    ctrls = {pid: geometry.find_puppet_controller(scene, pid) for pid in wanted}
    for t in pose.transforms:
        if t.puppet_id not in ctrls or not t.is_controller:
            continue
        ctrl = ctrls[t.puppet_id]
        prot = bpy.data.objects.get(t.protein_object_name) if t.protein_object_name else None
        if ctrl is not None and prot is not None:
            ctrl.matrix_world = prot.matrix_world @ _pose_entry_matrix(t)
    context.view_layer.update()

    pose_ids = [p for p in (pose.puppet_ids or "").split(",") if p]
    pose_anchor = pose_ids[0] if pose_ids else ""
    anchor_ctrl = geometry.find_puppet_controller(scene, pose_anchor) if pose_anchor else None
    if anchor_ctrl is not None:
        anchor_rigid = _rigid(anchor_ctrl.matrix_world)
        for t in pose.transforms:
            if (t.puppet_id not in ctrls or t.puppet_id == pose_anchor or not t.is_controller
                    or not getattr(t, "has_anchor_relative", False)):
                continue
            ctrl = ctrls[t.puppet_id]
            if ctrl is None:
                continue
            q = Quaternion(tuple(t.anchor_relative_rotation))
            if q.magnitude < 1e-9:
                q = Quaternion()
            rel = Matrix.Translation(Vector(t.anchor_relative_location)) @ q.normalized().to_matrix().to_4x4()
            world = anchor_rigid @ rel
            ctrl.matrix_world = Matrix.LocRotScale(
                world.to_translation(), world.to_quaternion(), ctrl.matrix_world.to_scale()
            )
        context.view_layer.update()

    for t in pose.transforms:
        if t.puppet_id not in ctrls or t.is_controller:
            continue
        obj = resolve(scene, t, rows) if resolve is not None else bpy.data.objects.get(t.object_name)
        if obj is None:
            continue
        ctrl = ctrls[t.puppet_id]
        if ctrl is not None:
            obj.matrix_world = ctrl.matrix_world @ _pose_entry_matrix(t)
        else:
            obj.location = Vector(t.location)
            obj.rotation_euler = tuple(t.rotation_euler)
            obj.scale = Vector(t.scale)
    context.view_layer.update()
    apply_dna_bends = getattr(pose_library_panel, "apply_dna_bends", None)
    if apply_dna_bends is not None:
        apply_dna_bends(pose, puppet_ids=wanted)


# Back-compat alias.
def _apply_saved_complex_pose(context, pose, anchor_puppet_id, partner_puppet_id):
    _apply_pose_transforms_only(context, pose, [anchor_puppet_id, partner_puppet_id])


# ---------------------------------------------------------------------------
# Entry / New Pose / Save / Cancel
# ---------------------------------------------------------------------------

def enter_dock_edit(
    context,
    pose_uid,
    anchor_puppet_id,
    partner_puppet_id,
    node=None,
    lock_partner=False,
    pose_name=None,
):
    """Enter transactional real-template 3D Dock Edit Mode.

    Returns ``(pose, entry_mode)`` where ``entry_mode`` is ``EXISTING``,
    ``DEPOSITED`` (same imported complex, touching) or ``MANUAL``.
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
    if geometry.find_puppet_controller(scene, anchor_puppet_id) is None or \
            geometry.find_puppet_controller(scene, partner_puppet_id) is None:
        raise ValueError("Anchor or partner puppet controller is missing from the scene.")

    invalidate_point_cache()
    vl = context.view_layer
    pose = geometry.find_pose_by_uid(scene, pose_uid) if pose_uid else None
    existing_uid = pose.uid if pose is not None else ""

    # ---- 1. Collect the full transaction (no mutation yet) --------------------
    unique_objs = []
    seen = set()
    for o in _puppet_all_objects(context, anchor_puppet_id) + _puppet_all_objects(context, partner_puppet_id):
        if o.name not in seen:
            seen.add(o.name)
            unique_objs.append(o)
    # Also snapshot & mute any DNA/RNA bend curves and control nodes belonging
    # to these puppets so Cancel restores spline bends cleanly without forcing
    # hidden guide curves/nodes visible during Dock Edit.
    bend_rig_objs = []
    bend_rig_seen = set()
    try:
        from ..dna_builder import bender
        for o in list(unique_objs):
            if o.get("pb_is_nucleic_acid", False):
                for bo in [bender.get_bend_curve(o), *bender.get_bend_nodes(o)]:
                    if (bo is not None and bo.name in scene.objects
                            and bo.name not in seen and bo.name not in bend_rig_seen):
                        bend_rig_seen.add(bo.name)
                        bend_rig_objs.append(bo)
    except Exception:
        pass
    snapshot_records = _snapshot_objects(unique_objs + bend_rig_objs, vl)
    muted_records = _collect_mute_records(unique_objs + bend_rig_objs)
    hidden_records = _collect_isolation(scene, vl, seen)
    selection = _collect_selection(vl)
    gizmo_move, gizmo_rotate = _collect_gizmos()
    had_auto_key = bool(scene.tool_settings.use_keyframe_insert_auto)

    entry_mode = "EXISTING"
    if pose is None:
        same_mol = (
            _puppet_molecule_id(scene, anchor_puppet_id)
            and _puppet_molecule_id(scene, anchor_puppet_id) == _puppet_molecule_id(scene, partner_puppet_id)
        )
        diag = compute_live_diagnostics(context, anchor_puppet_id, partner_puppet_id)
        entry_mode = "DEPOSITED" if (same_mol and diag["min_dist_nm"] < 0.8) else "MANUAL"

    tree_name = node_name = prev_node_uid = prev_node_slot = ""
    if node is not None:
        try:
            tree_name = node.id_data.name
            node_name = node.name
            prev_node_uid = str(getattr(node, "dock_pose_uid", "") or "")
            prev_node_slot = str(getattr(node, "partner_slot", "") or "")
        except Exception:
            tree_name = node_name = ""

    # ---- 2. Persist it BEFORE the first scene mutation ------------------------
    _UPDATING_PARAMS = True
    try:
        de.active = True
        de.pose_uid = existing_uid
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
        for name, default in _DE_FIELD_DEFAULTS.items():
            _de_set(de, name, default)
        _de_set(de, "prev_view_layer_name", vl.name if vl is not None else "")
        _de_set_json(de, "prev_selection_json", selection)
        _de_set(de, "prev_gizmo_move", bool(gizmo_move))
        _de_set(de, "prev_gizmo_rotate", bool(gizmo_rotate))
        _de_set(de, "prev_tree_name", tree_name)
        _de_set(de, "prev_node_name", node_name)
        _de_set(de, "prev_node_pose_uid", prev_node_uid)
        _de_set(de, "prev_node_partner_slot", prev_node_slot)
    finally:
        _UPDATING_PARAMS = False

    # ---- 3. Mutate (any failure rolls the whole transaction back) -------------
    try:
        _set_animation_mutes(muted_records, True)
        scene.tool_settings.use_keyframe_insert_auto = False
        for o in unique_objs:
            o.hide_viewport = False
            if vl is not None and o.name in vl.objects:
                o.hide_set(False, view_layer=vl)
        _apply_isolation(hidden_records, vl)
        invalidate_point_cache()

        if pose is None:
            new_uid = uuid.uuid4().hex
            it_a = geometry.find_puppet_item(scene, anchor_puppet_id)
            it_b = geometry.find_puppet_item(scene, partner_puppet_id)
            default_name = pose_name or f"{it_a.name if it_a else 'Anchor'}-{it_b.name if it_b else 'Partner'} Dock"
            scene.pose_library.add()
            new_pose = scene.pose_library[len(scene.pose_library) - 1]
            new_pose.name = default_name
            new_pose.uid = new_uid
            _add_created_uid(de, new_uid)
            de.pose_uid = new_uid
            _capture_complex_pose(context, new_pose, anchor_puppet_id, partner_puppet_id, thumbnail=False)
            if node is not None:
                node = bpy.data.node_groups[tree_name].nodes[node_name] if tree_name else node
                if hasattr(node, "dock_pose_uid"):
                    node.dock_pose_uid = new_uid
                if hasattr(node, "partner_slot"):
                    node.partner_slot = partner_puppet_id
        else:
            _apply_pose_transforms_only(context, pose, [anchor_puppet_id, partner_puppet_id])

        _set_gizmos(True, True)
        info = refresh_live_diagnostics(context)
        gap_init = 0.25
        if info is not None:
            gap_init = max(0.0, min(5.0, float(info["min_dist_nm"])))
        _UPDATING_PARAMS = True
        try:
            de.gap_nm = gap_init
        finally:
            _UPDATING_PARAMS = False
        _f2f_init_from_contact(context, info, gap_init)
        _apply_move_mode(context)
        _install_overlay()
    except Exception:
        logger.exception("Dock Edit entry failed; rolling back the transaction")
        cancel_dock_edit(context)
        raise

    return geometry.find_pose_by_uid(scene, de.pose_uid), entry_mode


def new_pose_from_this(context, name=None):
    """Save the current pose and start a new ScenePose (partner locked) for TS..EP authoring."""
    global _UPDATING_PARAMS
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if not de.active:
        raise ValueError("Dock Edit Mode is not active.")
    if de.previewing_worst_case:
        backup = _de_json(de, "worst_case_backup_json", None)
        if not (isinstance(backup, dict) and backup.get("partner_matrix")):
            _teardown_dock_edit(scene, context.view_layer, commit=False)
            raise ValueError(
                "Worst-case preview backup is missing (legacy save mid-preview); "
                "cancelled Dock Edit to avoid saving a displaced preview."
            )
        toggle_preview_worst_case(context)

    cur_uid = de.pose_uid
    current = geometry.find_pose_by_uid(scene, cur_uid)
    base_name = current.name if current is not None else "Complex Pose"
    if current is not None:
        _backup_pose_once(scene, de, cur_uid)
        current = geometry.find_pose_by_uid(scene, cur_uid)
        _capture_complex_pose(context, current, de.anchor_puppet_id, de.partner_puppet_id, thumbnail=False)

    existing_names = {p.name for p in scene.pose_library}
    if not name:
        idx = 2
        name = f"{base_name} #{idx}"
        while name in existing_names:
            idx += 1
            name = f"{base_name} #{idx}"

    new_uid = uuid.uuid4().hex
    scene.pose_library.add()
    new_pose = scene.pose_library[len(scene.pose_library) - 1]
    new_pose.name = name
    new_pose.uid = new_uid
    _add_created_uid(de, new_uid)
    _capture_complex_pose(context, new_pose, de.anchor_puppet_id, de.partner_puppet_id, thumbnail=True)

    _UPDATING_PARAMS = True
    try:
        de.pose_uid = new_uid
        de.lock_partner = True
        de.move_mode = "PART"
        de.twist_deg = 0.0
    finally:
        _UPDATING_PARAMS = False

    _apply_move_mode(context)
    refresh_live_diagnostics(context)
    return geometry.find_pose_by_uid(scene, new_uid)


def save_dock_edit(context):
    """Save the current complex dock into its ScenePose and cleanly restore the scene."""
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if not de.active:
        return None
    if de.previewing_worst_case:
        backup = _de_json(de, "worst_case_backup_json", None)
        if not (isinstance(backup, dict) and backup.get("partner_matrix")):
            _teardown_dock_edit(scene, context.view_layer, commit=False)
            raise ValueError(
                "Worst-case preview backup is missing (legacy save mid-preview); "
                "cancelled Dock Edit to avoid saving a displaced preview."
            )
        toggle_preview_worst_case(context)

    uid = de.pose_uid
    pose = geometry.find_pose_by_uid(scene, uid)
    if pose is None:
        _teardown_dock_edit(scene, context.view_layer, commit=False)
        raise ValueError("The dock pose was deleted during editing; Dock Edit was cancelled.")
    _backup_pose_once(scene, de, uid)
    pose = geometry.find_pose_by_uid(scene, uid)
    _capture_complex_pose(context, pose, de.anchor_puppet_id, de.partner_puppet_id, thumbnail=True)
    _teardown_dock_edit(scene, context.view_layer, commit=True)
    return geometry.find_pose_by_uid(scene, uid)


def cancel_dock_edit(scene_or_context):
    """Cancel Dock Edit Mode: restore everything and roll back authored poses/nodes."""
    scene, vl = _resolve_scene_and_vl(scene_or_context)
    if scene is None:
        return
    _teardown_dock_edit(scene, vl, commit=False)


def _teardown_dock_edit(scene, view_layer, commit=False):
    global _UPDATING_PARAMS
    from . import props

    de = props.dock_edit(scene)
    _remove_overlay()
    _OVERLAY_STATE["picks"] = []
    if not de.active:
        # Inactive Cancel must never touch auto-key or any other scene setting.
        return

    name = _de_get(de, "prev_view_layer_name", "")
    if name and name in scene.view_layers:
        view_layer = scene.view_layers[name]
    elif view_layer is None and len(scene.view_layers) > 0:
        view_layer = scene.view_layers[0]

    steps = []
    if not commit:
        steps.append(("roll back authored poses", lambda: _rollback_authoring(scene, de)))
    steps.extend([
        ("restore objects", lambda: _restore_snapshot(json.loads(de.snapshot_json or "[]"), view_layer)),
        ("restore animation", lambda: _set_animation_mutes(json.loads(de.muted_actions_json or "[]"), False)),
        ("restore isolation", lambda: _restore_hidden_scene_objects(json.loads(de.hidden_json or "[]"), view_layer)),
        ("restore selection", lambda: _restore_selection(_de_json(de, "prev_selection_json", {}), view_layer)),
        ("restore gizmos", lambda: _set_gizmos(_de_get(de, "prev_gizmo_move", False),
                                                _de_get(de, "prev_gizmo_rotate", False))),
        ("restore auto-key", lambda: setattr(scene.tool_settings, "use_keyframe_insert_auto",
                                              bool(de.had_auto_key))),
    ])
    for label, fn in steps:
        try:
            fn()
        except Exception as exc:
            logger.warning("Dock Edit teardown could not %s: %s", label, exc)

    _UPDATING_PARAMS = True
    try:
        de.active = False
        de.previewing_worst_case = False
        de.snapshot_json = ""
        de.hidden_json = ""
        de.muted_actions_json = ""
        de.live_status = ""
        for fname, default in _DE_FIELD_DEFAULTS.items():
            _de_set(de, fname, default)
    finally:
        _UPDATING_PARAMS = False
    invalidate_point_cache()
    if view_layer is not None:
        try:
            view_layer.update()
        except Exception:
            pass
    _tag_view3d_redraw()


# ---------------------------------------------------------------------------
# Face to Face (2-click picks or automatic facing surfaces)
# ---------------------------------------------------------------------------

def _pca_normal(pts, spot, center, radius_nm=F2F_NORMAL_RADIUS_NM):
    """Outward surface normal at ``spot``: smallest PCA axis of points within ``radius_nm``."""
    near = pts[np.linalg.norm(pts - spot, axis=1) <= radius_nm]
    outward = spot - center
    on = float(np.linalg.norm(outward))
    outward = outward / on if on > 1e-9 else np.array([0.0, 0.0, 1.0])
    if len(near) >= 4:
        cov = np.cov((near - near.mean(axis=0)).T)
        try:
            w, v = np.linalg.eigh(cov)
            n = v[:, int(np.argmin(w))]
            if float(np.dot(n, outward)) < 0.0:
                n = -n
            # A planar patch near the rim can tilt sideways; blend toward outward.
            if float(np.dot(n, outward)) < 0.2:
                n = n + outward
            nn = float(np.linalg.norm(n))
            if nn > 1e-9:
                return n / nn
        except np.linalg.LinAlgError:
            pass
    return outward


def _facing_spots(pts_a, pts_b):
    """Closest facing surface points of two point clouds (world nm)."""
    d, idx = _nearest(pts_a, pts_b)
    if len(d) and float(d.min()) > 0.3:
        j = int(np.argmin(d))
        return pts_a[int(idx[j])], pts_b[j]
    center_a = pts_a.mean(axis=0)
    center_b = pts_b.mean(axis=0)
    u = center_b - center_a
    un = float(np.linalg.norm(u))
    u = u / un if un > 1e-9 else np.array([1.0, 0.0, 0.0])
    spot_a = pts_a[int(np.argmax((pts_a - center_a) @ u))]
    v = spot_a - center_b
    vn = float(np.linalg.norm(v))
    v = v / vn if vn > 1e-9 else -u
    spot_b = pts_b[int(np.argmax((pts_b - center_b) @ v))]
    return spot_a, spot_b


def compute_pick_normal(context, puppet_id, pick_bu):
    """PCA outward normal (unit world ``Vector``) at ``pick_bu`` on ``puppet_id``."""
    pts = puppet_world_points_nm(context, puppet_id)
    if len(pts) == 0:
        return Vector((0.0, 0.0, 1.0))
    p = np.array(pick_bu, dtype=np.float64) * geometry.NM_PER_BU
    spot = pts[int(np.argmin(np.linalg.norm(pts - p, axis=1)))]
    return Vector(_pca_normal(pts, spot, pts.mean(axis=0))).normalized()


def pick_puppet_point(context, region, rv3d, coord, puppet_id, radius_px=PICK_RADIUS_PX):
    """Front-most sampled surface point of ``puppet_id`` under ``coord`` (region px).

    Works for every representation (meshes and point clouds) because it picks on
    the same cached evaluated surface sample the dock tools use. Returns a world
    ``Vector`` (BU) or None.
    """
    if region is None or rv3d is None:
        return None
    pts = puppet_world_points_nm(context, puppet_id) * geometry.BU_PER_NM
    if len(pts) == 0:
        return None
    pm = _np_mat(rv3d.perspective_matrix)
    hom = np.concatenate([pts, np.ones((len(pts), 1))], axis=1) @ pm.T
    w = hom[:, 3]
    valid = w > 1e-9
    if not np.any(valid):
        return None
    ndc = hom[:, :3] / np.where(valid, w, 1.0)[:, None]
    sx = (ndc[:, 0] + 1.0) * 0.5 * region.width
    sy = (ndc[:, 1] + 1.0) * 0.5 * region.height
    dist = np.hypot(sx - float(coord[0]), sy - float(coord[1]))
    cand = valid & (dist <= radius_px)
    if not np.any(cand):
        return None
    ids = np.nonzero(cand)[0]
    best = ids[int(np.argmin(ndc[ids, 2]))]
    return Vector(pts[best])


def face_to_face_align(context, anchor_pick=None, partner_pick=None):
    """Rotate the partner minimally so its surface faces the anchor's, place it at
    ``de.gap_nm`` and back off until there are no clashes.

    ``anchor_pick`` / ``partner_pick`` are optional world-space (BU) picks from the
    interactive 2-click mode; without them the closest facing surfaces are used.
    """
    global _UPDATING_PARAMS
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if not de.active:
        raise ValueError("Dock Edit Mode is not active.")
    if de.lock_partner:
        raise ValueError("Unlock partner before aligning Face to Face.")
    if de.previewing_worst_case:
        backup = _de_json(de, "worst_case_backup_json", None)
        if not (isinstance(backup, dict) and backup.get("partner_matrix")):
            _teardown_dock_edit(scene, context.view_layer, commit=False)
            raise ValueError(
                "Worst-case preview backup is missing (legacy save mid-preview); "
                "cancelled Dock Edit to avoid saving a displaced preview."
            )
        toggle_preview_worst_case(context)

    ctrl_a = geometry.find_puppet_controller(scene, de.anchor_puppet_id)
    ctrl_b = geometry.find_puppet_controller(scene, de.partner_puppet_id)
    if ctrl_a is None or ctrl_b is None:
        raise ValueError("Anchor or partner controller not found.")

    pts_a = puppet_world_points_nm(context, de.anchor_puppet_id)
    pts_b = puppet_world_points_nm(context, de.partner_puppet_id)
    if len(pts_a) == 0 or len(pts_b) == 0:
        raise ValueError("Could not evaluate surface points for anchor or partner.")

    auto_a, auto_b = _facing_spots(pts_a, pts_b)
    if anchor_pick is not None:
        p = np.array(anchor_pick, dtype=np.float64) * geometry.NM_PER_BU
        spot_a = pts_a[int(np.argmin(np.linalg.norm(pts_a - p, axis=1)))]
    else:
        spot_a = auto_a
    if partner_pick is not None:
        p = np.array(partner_pick, dtype=np.float64) * geometry.NM_PER_BU
        spot_b = pts_b[int(np.argmin(np.linalg.norm(pts_b - p, axis=1)))]
    else:
        spot_b = auto_b
    n_a = _pca_normal(pts_a, spot_a, pts_a.mean(axis=0))
    n_b = _pca_normal(pts_b, spot_b, pts_b.mean(axis=0))

    pa = Vector(spot_a * geometry.BU_PER_NM)
    pb = Vector(spot_b * geometry.BU_PER_NM)
    na = Vector(n_a).normalized()
    rot_q = Vector(n_b).rotation_difference(-na)
    b_live = ctrl_b.matrix_world.copy()
    base_w = Matrix.Translation(pa) @ rot_q.to_matrix().to_4x4() @ Matrix.Translation(-pb) @ b_live

    # Clash back-off along the anchor normal, starting at the requested gap.
    b_local = _np_mat(b_live.inverted_safe())
    pts_b_local = _apply_np(b_local, pts_b * geometry.BU_PER_NM)
    gap = max(0.0, float(de.gap_nm))
    best_gap, best_clash = gap, None
    while gap <= F2F_BACKOFF_MAX_NM + 1e-9:
        cand = Matrix.Translation(na * (gap * geometry.BU_PER_NM)) @ base_w
        world_b = _apply_np(_np_mat(cand), pts_b_local) * geometry.NM_PER_BU
        clashes = _count_clashes(pts_a, world_b)
        if best_clash is None or clashes < best_clash:
            best_gap, best_clash = gap, clashes
        if clashes == 0:
            break
        gap += F2F_BACKOFF_STEP_NM
    gap = round(best_gap, 4)

    ctrl_b.matrix_world = Matrix.Translation(na * (gap * geometry.BU_PER_NM)) @ base_w
    context.view_layer.update()

    a_inv = ctrl_a.matrix_world.inverted_safe()
    anchor_local = {
        "point": list(a_inv @ pa),
        "normal": list(ctrl_a.matrix_world.to_quaternion().inverted() @ na),
    }
    b_inv_live = b_live.inverted_safe()
    partner_local = {
        "point": list(b_inv_live @ pb),
        "normal": list(b_live.to_quaternion().inverted() @ Vector(n_b)),
    }
    _UPDATING_PARAMS = True
    try:
        de.twist_deg = 0.0
        de.gap_nm = min(5.0, gap)
    finally:
        _UPDATING_PARAMS = False
    _f2f_store(de, ctrl_a, ctrl_b, anchor_local, partner_local, a_inv @ base_w, 0.0, gap)

    pb_new = ctrl_b.matrix_world @ Vector(partner_local["point"])
    nb_new = ctrl_b.matrix_world.to_quaternion() @ Vector(partner_local["normal"])
    _OVERLAY_STATE["picks"] = [
        (pa.copy(), na.copy(), (0.25, 0.75, 1.0, 1.0)),
        (pb_new.copy(), nb_new.normalized(), (1.0, 0.55, 0.15, 1.0)),
    ]
    info = refresh_live_diagnostics(context)
    if info is not None:
        info["gap_nm"] = gap
        info["backoff_clashes"] = int(best_clash or 0)
    return info


# ---------------------------------------------------------------------------
# Fit from Complex (per-member chain + residue range, absolute live frames)
# ---------------------------------------------------------------------------

def _core_fit(fixed, mobile):
    """Kabsch fit with iterative outlier pruning (> 2 A), as match_structures' CORE."""
    from ..core import structural_alignment as sa

    selected = np.arange(len(fixed))
    minimum = max(3, int(np.ceil(len(fixed) / 2)))
    rotation, translation = sa.rigid_fit(fixed, mobile)
    for _ in range(30):
        dist = np.linalg.norm(mobile @ rotation + translation - fixed, axis=1)
        if dist[selected].max() <= 2.0 or len(selected) <= minimum:
            break
        remove = max(1, min(int(np.ceil(len(selected) * 0.1)),
                            int(np.ceil(np.sum(dist[selected] > 2.0) * 0.5))))
        remove = min(remove, len(selected) - minimum)
        selected = selected[np.argsort(dist[selected])[:-remove]]
        rotation, translation = sa.rigid_fit(fixed[selected], mobile[selected])
    dist = np.linalg.norm(mobile @ rotation + translation - fixed, axis=1)
    rmsd = float(np.sqrt(np.mean(dist[selected] ** 2)))
    return rotation, translation, rmsd, int(len(selected))


def fit_member_to_reference(ref_mol, mol, chain, start, end, exclude_ref_chains=(),
                            near_ref_point=None, prefer_chain=None):
    """Fit residues ``chain:start-end`` of template ``mol`` onto ``ref_mol``.

    Proteins match by sequence-aligned alpha carbons, DNA/RNA by backbone P and
    C4'. Among equally good reference chains (homodimers, palindromic duplexes),
    the one whose matched atoms lie closest to ``near_ref_point`` (reference
    mesh-local Angstrom) wins. Returns a ``SimpleNamespace`` with ``rotation``,
    ``translation`` (``template @ R + t`` lands on the reference, Angstrom),
    ``method``, ``rmsd`` (A), ``matched`` (atoms) and ``ref_chain``; ``matched``
    is 0 and ``method`` ``"NONE"`` when nothing corresponds.
    """
    from ..core import structural_alignment as sa

    a = sa.read_identity(ref_mol)
    b = sa.read_identity(mol)
    p = sa.positions(ref_mol.object)
    q = sa.positions(mol.object)
    candidates = []

    try:
        bc = sa.protein_chains(b)
    except ValueError:
        bc = {}
    if chain in bc:
        residues = [r for r in bc[chain] if int(start) <= int(r["key"][1]) <= int(end)]
        try:
            ac = sa.protein_chains(a)
        except ValueError:
            ac = {}
        if len(residues) >= 3:
            for rc, rres in ac.items():
                if rc in exclude_ref_chains:
                    continue
                try:
                    pairs, ident = sa.sequence_pair(rres, residues)
                except ValueError:
                    continue
                if len(pairs) < 3 or ident < 0.3:
                    continue
                ia = [rres[i]["ca"] for i, _ in pairs]
                ib = [residues[j]["ca"] for _, j in pairs]
                candidates.append((ident * len(pairs), rc, "PROTEIN_CA", ia, ib))

    if not candidates:
        bn = sa.nucleic_chains(b)
        if chain in bn:
            residues = [r for r in bn[chain] if int(start) <= int(r["key"][1]) <= int(end)]
            an = sa.nucleic_chains(a)
            for rc, rres in an.items():
                if rc in exclude_ref_chains or not residues:
                    continue
                try:
                    pairs = sa._nucleic_pairs(rres, residues)
                except Exception:
                    continue
                if len(pairs) < 2:
                    continue
                ident = sum(rres[i]["code"] == residues[j]["code"] for i, j in pairs) / max(1, len(pairs))
                if ident < 0.5:
                    continue
                ia, ib = [], []
                for i, j in pairs:
                    ra, rb = rres[i], residues[j]
                    for atom in ("p", "c4"):
                        if atom in ra and atom in rb:
                            ia.append(ra[atom])
                            ib.append(rb[atom])
                if len(ia) >= 3:
                    candidates.append((ident * len(pairs), rc, "NUCLEIC_BACKBONE", ia, ib))

    if not candidates:
        # Fallback to structural_alignment.fit_partner_from_complex (e.g. ligands / modified chains),
        # strictly rejecting zero-match ANCHOR_FALLBACK results.
        ref_chains = [ch for ch in dict.fromkeys(ch for ch in a.chain if ch) if ch not in exclude_ref_chains]
        if prefer_chain and prefer_chain in ref_chains:
            ref_chains.remove(prefer_chain)
            ref_chains.insert(0, prefer_chain)
        for rc in ref_chains:
            try:
                pf = sa.fit_partner(a, p, b, q, rc, chain, anchor_fit=None)
            except Exception:
                continue
            aligned = bool(getattr(pf, "aligned", True))
            matched = int(getattr(pf, "matched_atoms", getattr(pf, "matched", 0)) or 0)
            if aligned and matched >= 3 and getattr(pf, "method", "") not in ("ANCHOR", "ANCHOR_FALLBACK", "NONE"):
                return SimpleNamespace(
                    rotation=np.asarray(pf.rotation, dtype=np.float64),
                    translation=np.asarray(pf.translation, dtype=np.float64),
                    method=str(pf.method),
                    rmsd=pf.rmsd,
                    matched=matched,
                    matched_atoms=matched,
                    aligned=True,
                    ref_chain=rc,
                )

    if not candidates:
        return SimpleNamespace(rotation=np.eye(3), translation=np.zeros(3), method="ANCHOR_FALLBACK",
                               rmsd=None, matched=0, matched_atoms=0, aligned=False, ref_chain="")

    best_score = max(c[0] for c in candidates)
    good = [c for c in candidates if c[0] >= 0.9 * best_score]
    if near_ref_point is not None and len(good) > 1:
        near = np.asarray(near_ref_point, dtype=np.float64)
        good.sort(key=lambda c: float(np.linalg.norm(p[c[3]].mean(axis=0) - near)))
    elif prefer_chain is not None:
        good.sort(key=lambda c: (c[1] != prefer_chain, -c[0]))
    else:
        good.sort(key=lambda c: -c[0])

    for _score, rc, method, ia, ib in good:
        try:
            rotation, translation, rmsd, n = _core_fit(p[ia], q[ib])
        except ValueError:
            continue
        return SimpleNamespace(rotation=rotation, translation=translation, method=method,
                               rmsd=rmsd, matched=n, matched_atoms=n, aligned=True, ref_chain=rc)
    return SimpleNamespace(rotation=np.eye(3), translation=np.zeros(3), method="ANCHOR_FALLBACK",
                           rmsd=None, matched=0, matched_atoms=0, aligned=False, ref_chain="")


def _member_world_centroid_bu(obj, mol, chain, start, end):
    """World centroid (BU) of the atoms belonging to ``chain:start-end`` on ``obj``."""
    from ..core import structural_alignment as sa

    try:
        ident = sa.read_identity(mol)
        pos = sa.positions(mol.object)
        idx = [
            i for i, (ch, res) in enumerate(zip(ident.chain, ident.residue))
            if ch == chain and int(start) <= int(res) <= int(end)
        ]
        if idx:
            mean_bu = Vector((pos[idx].mean(axis=0) * sa.SCALE).tolist())
            return member_render_matrix(obj) @ mean_bu
    except Exception:
        pass
    return obj.matrix_world.translation.copy()


def capture_pose_from_reference(
    context,
    puppet_ids,
    reference_mol_id,
    pose_name="",
    restore_templates=True,
):
    """Align every domain/chain member of ``puppet_ids`` onto ``reference_mol_id``,
    capture a crystallographic ScenePose, and restore template transforms.

    Returns ``(pose_uid, fit_reports)``. Raises ``ValueError`` if any member fails
    to match the reference structure.
    """
    from ..core import domain_space
    from ..utils.scene_manager import ProteinBlenderScene

    scene = context.scene
    pids = [p for p in puppet_ids if p]
    if not pids:
        raise ValueError("At least one puppet ID is required to capture a pose from structure.")
    manager = ProteinBlenderScene.get_instance()
    ref_mol = manager.molecules.get(reference_mol_id)
    if ref_mol is None or getattr(ref_mol, "object", None) is None:
        raise ValueError(f"Reference structure '{reference_mol_id}' is not loaded in the scene.")

    # Snapshot every touched puppet object before moving anything.
    all_objs = []
    seen = set()
    for pid in pids:
        for o in _puppet_all_objects(context, pid):
            if o.name not in seen:
                seen.add(o.name)
                all_objs.append(o)
    snap = _snapshot_objects(all_objs, context.view_layer)

    anchor_infos = _puppet_member_infos(context, pids[0])
    if not anchor_infos:
        raise ValueError(f"Anchor puppet '{pids[0]}' has no resolvable domain/chain members.")

    # Core reference frame: largest member of the anchor puppet.
    core_obj, core_info = max(anchor_infos, key=lambda pair: pair[1][3] - pair[1][2] + 1)
    core_mol, core_chain, core_start, core_end = core_info
    core_fit = fit_member_to_reference(
        ref_mol, core_mol, core_chain, core_start, core_end, prefer_chain=core_chain
    )
    if not getattr(core_fit, "aligned", False) or core_fit.matched == 0:
        raise ValueError(
            f"Anchor core {core_chain}:{core_start}-{core_end} matched 0 atoms in '{reference_mol_id}'."
        )
    w_core = member_render_matrix(core_obj)
    f_core = fit_world_matrix(core_fit)
    ref_to_world = w_core @ f_core.inverted_safe()

    fit_reports = []
    try:
        # Track reference chains already claimed by full-chain members so homodimer
        # chains (e.g. EcoRV A & B) or cleaved duplex fragments don't collapse onto one chain.
        used_chain_ranges = []
        for pid in pids:
            infos = _puppet_member_infos(context, pid)
            if not infos:
                raise ValueError(f"Puppet '{pid}' has no resolvable members.")
            # Align larger / longer members first so chains anchor cleanly.
            for obj, (mol, chain, start, end) in infos:
                centroid_world = _member_world_centroid_bu(obj, mol, chain, start, end)
                near_bu = f_core @ w_core.inverted_safe() @ centroid_world
                near_a = np.array([near_bu.x, near_bu.y, near_bu.z], dtype=np.float64) / 0.01

                # Exclude a reference chain only if a PREVIOUS member from a DIFFERENT
                # (chain, range) already claimed overlapping residues on that same ref chain.
                exclude = set()
                for prev_rc, prev_lo, prev_hi in used_chain_ranges:
                    if not (end < prev_lo or start > prev_hi):
                        exclude.add(prev_rc)

                fit = fit_member_to_reference(
                    ref_mol, mol, chain, start, end,
                    exclude_ref_chains=exclude,
                    near_ref_point=near_a,
                    prefer_chain=chain if chain not in exclude else None,
                )
                if not getattr(fit, "aligned", False) or fit.matched == 0:
                    # Retry without exclusion in case reference splits one chain into two or merges ranges.
                    fit = fit_member_to_reference(
                        ref_mol, mol, chain, start, end,
                        near_ref_point=near_a,
                    )
                if not getattr(fit, "aligned", False) or fit.matched == 0:
                    raise ValueError(
                        f"Member '{obj.name}' ({chain}:{start}-{end}) matched 0 atoms in '{reference_mol_id}'."
                    )
                used_chain_ranges.append((fit.ref_chain, start, end))
                f_m = fit_world_matrix(fit)
                pivot = domain_space.get_pivot(obj)
                obj.matrix_world = ref_to_world @ f_m @ Matrix.Translation(pivot)
                fit_reports.append({
                    "object": obj.name,
                    "chain": chain,
                    "range": (start, end),
                    "ref_chain": fit.ref_chain,
                    "method": fit.method,
                    "rmsd": fit.rmsd,
                    "matched": fit.matched,
                })
        context.view_layer.update()

        if not pose_name:
            it0 = geometry.find_puppet_item(scene, pids[0])
            base = it0.name if it0 is not None else pids[0]
            pose_name = f"{base} ({reference_mol_id})"

        before_len = len(scene.pose_library)
        res = bpy.ops.proteinblender.create_pose(
            "EXEC_DEFAULT",
            pose_name=pose_name,
            puppet_ids=",".join(pids),
        )
        if "FINISHED" not in res or len(scene.pose_library) <= before_len:
            raise RuntimeError(f"Could not capture pose '{pose_name}' from '{reference_mol_id}'.")
        geometry.backfill_pose_uids(scene)
        pose_uid = str(scene.pose_library[len(scene.pose_library) - 1].uid)
    finally:
        if restore_templates:
            _restore_snapshot(snap, context.view_layer)

    return pose_uid, fit_reports


def fit_world_matrix(fit):
    """4x4 (BU) taking template mesh-local coordinates onto reference mesh-local."""
    from ..core import structural_alignment as sa

    return Matrix(sa.fit_matrix(fit.rotation, fit.translation).tolist())


def _primary_member(context, puppet_id):
    """Largest member with a resolvable chain/range: ``(obj, (mol, chain, start, end))``."""
    infos = _puppet_member_infos(context, puppet_id)
    if not infos:
        return None, None
    infos.sort(key=lambda x: -(x[1][3] - x[1][2] + 1))
    return infos[0]


def fit_from_complex(context, reference_mol_id=""):
    """Place the partner as a reference complex has it, relative to the LIVE anchor.

    Each puppet's ACTUAL member chain and residue range is fitted. The target is
    absolute (built from the live anchor and partner member matrices), so
    repeating Fit never compounds. A partner without any correspondence raises.
    """
    from ..utils.scene_manager import ProteinBlenderScene
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if not de.active:
        raise ValueError("Dock Edit Mode is not active.")
    if de.lock_partner:
        raise ValueError("Unlock partner before running Fit from Complex.")
    if de.previewing_worst_case:
        backup = _de_json(de, "worst_case_backup_json", None)
        if not (isinstance(backup, dict) and backup.get("partner_matrix")):
            _teardown_dock_edit(scene, context.view_layer, commit=False)
            raise ValueError(
                "Worst-case preview backup is missing (legacy save mid-preview); "
                "cancelled Dock Edit to avoid saving a displaced preview."
            )
        toggle_preview_worst_case(context)

    a_obj, a_info = _primary_member(context, de.anchor_puppet_id)
    b_obj, b_info = _primary_member(context, de.partner_puppet_id)
    if a_obj is None or b_obj is None:
        raise ValueError("Could not resolve chain/residue ranges for anchor and partner members.")
    a_mol, a_chain, a_start, a_end = a_info
    b_mol, b_chain, b_start, b_end = b_info

    manager = ProteinBlenderScene.get_instance()
    template_ids = {getattr(a_mol, "identifier", ""), getattr(b_mol, "identifier", "")}
    refs = []
    if reference_mol_id:
        ref = manager.molecules.get(reference_mol_id)
        if ref is None:
            raise ValueError(f"Reference complex '{reference_mol_id}' is not in the scene.")
        refs.append(ref)
    else:
        refs.extend(m for mid, m in manager.molecules.items()
                    if mid not in template_ids and getattr(m, "object", None) is not None)
        if not refs and getattr(a_mol, "identifier", "") == getattr(b_mol, "identifier", ""):
            refs.append(a_mol)
    if not refs:
        raise ValueError("Import a reference complex PDB/mmCIF structure into the scene first.")

    w_a = member_render_matrix(a_obj)
    w_b = member_render_matrix(b_obj)
    errors = []
    for ref in refs:
        try:
            anchor_fit = fit_member_to_reference(ref, a_mol, a_chain, a_start, a_end, prefer_chain=a_chain)
            if not getattr(anchor_fit, "aligned", True) or anchor_fit.matched == 0 or anchor_fit.method == "ANCHOR_FALLBACK":
                errors.append(f"{getattr(ref, 'identifier', '?')}: anchor chain {a_chain} matches nothing")
                continue
            m_a = fit_world_matrix(anchor_fit)
            # Expected reference-local position of the partner if it already sat as
            # it does now: disambiguates homodimer / palindromic reference chains.
            b_center = _member_world_centroid_bu(b_obj, b_mol, b_chain, b_start, b_end)
            near_bu = m_a @ w_a.inverted_safe() @ b_center
            near_a = np.array([near_bu.x, near_bu.y, near_bu.z], dtype=np.float64) / 0.01
            partner_fit = fit_member_to_reference(
                ref, b_mol, b_chain, b_start, b_end,
                exclude_ref_chains=(anchor_fit.ref_chain,) if anchor_fit.ref_chain else (),
                near_ref_point=near_a,
            )
            if (not getattr(partner_fit, "aligned", True) or partner_fit.matched == 0) and \
                    getattr(ref, "identifier", "") == getattr(b_mol, "identifier", ""):
                partner_fit = fit_member_to_reference(ref, b_mol, b_chain, b_start, b_end,
                                                      near_ref_point=near_a)
            if (not getattr(partner_fit, "aligned", True)
                    or getattr(partner_fit, "matched_atoms", partner_fit.matched) == 0
                    or partner_fit.method in ("ANCHOR", "ANCHOR_FALLBACK", "NONE")):
                errors.append(f"{getattr(ref, 'identifier', '?')}: partner chain {b_chain} "
                              f"has 0 matched atoms (ANCHOR_FALLBACK refused)")
                continue
        except ValueError as exc:
            errors.append(f"{getattr(ref, 'identifier', '?')}: {exc}")
            continue
        m_b = fit_world_matrix(partner_fit)
        delta = w_a @ m_a.inverted_safe() @ m_b @ w_b.inverted_safe()
        ctrl_b = geometry.find_puppet_controller(scene, de.partner_puppet_id)
        if ctrl_b is None:
            raise ValueError("Partner controller not found.")
        ctrl_b.matrix_world = delta @ ctrl_b.matrix_world
        context.view_layer.update()
        info = refresh_live_diagnostics(context)
        if info is not None:
            gap = max(0.0, min(5.0, float(info["min_dist_nm"])))
            _UPDATING_PARAMS_guarded_set(de, "twist_deg", 0.0)
            _UPDATING_PARAMS_guarded_set(de, "gap_nm", gap)
            _f2f_init_from_contact(context, info, gap)
        return SimpleNamespace(
            method=partner_fit.method, rmsd=partner_fit.rmsd, matched=partner_fit.matched,
            matched_atoms=partner_fit.matched, aligned=True, anchor_method=anchor_fit.method,
            anchor_rmsd=anchor_fit.rmsd, reference=getattr(ref, "identifier", ""),
            ref_anchor_chain=anchor_fit.ref_chain, ref_partner_chain=partner_fit.ref_chain,
        )
    raise ValueError("Fit from Complex failed: " + "; ".join(errors))


def _UPDATING_PARAMS_guarded_set(de, name, value):
    global _UPDATING_PARAMS
    _UPDATING_PARAMS = True
    try:
        setattr(de, name, value)
    finally:
        _UPDATING_PARAMS = False


# ---------------------------------------------------------------------------
# Worst-case preview (persisted backup; stays inside the tolerance window)
# ---------------------------------------------------------------------------

def toggle_preview_worst_case(context):
    """Toggle the partner at 0.98x the accepted offset and rotation.

    The rotation is about the partner's interface patch (as ``engine.py`` scores
    capture), the shift is tangential, and the shift is bisected down if needed so
    the displayed offset never exceeds the tolerance. The pre-preview matrix is
    persisted in ``worst_case_backup_json`` (undo/reload safe).
    """
    from . import props

    scene = context.scene
    de = props.dock_edit(scene)
    if not de.active:
        return False
    ctrl_a = geometry.find_puppet_controller(scene, de.anchor_puppet_id)
    ctrl_b = geometry.find_puppet_controller(scene, de.partner_puppet_id)
    if ctrl_a is None or ctrl_b is None:
        return False

    if de.previewing_worst_case:
        backup = _de_json(de, "worst_case_backup_json", None)
        if isinstance(backup, dict) and backup.get("partner_matrix"):
            ctrl_b.matrix_world = _list_to_mat(backup["partner_matrix"])
        _de_set(de, "worst_case_backup_json", "")
        de.previewing_worst_case = False
        context.view_layer.update()
        refresh_live_diagnostics(context)
        return False

    pose = geometry.find_pose_by_uid(scene, de.pose_uid)
    tol_offset, tol_rot, _two_fold = _tolerances_for_pose(scene, pose, de.partner_puppet_id)
    b0 = ctrl_b.matrix_world.copy()
    ref_rel = _rigid_rel(ctrl_a, ctrl_b)
    info = compute_live_diagnostics(
        context, de.anchor_puppet_id, de.partner_puppet_id, saved_rel=ref_rel,
        tol_offset_nm=tol_offset, tol_rot_deg=tol_rot,
    )
    # Pivot about the exact interface patch point (so rotation contributes 0 patch offset,
    # matching engine.py's patch-centered capture check).
    pivot = Vector(info["contact_partner_bu"])
    normal = Vector(info["contact_normal_bu"]).normalized()
    if normal.length < 1e-6:
        normal = Vector((0.0, 0.0, 1.0))
    ref_up = Vector((0.0, 0.0, 1.0)) if abs(normal.z) < 0.9 else Vector((1.0, 0.0, 0.0))
    tangent = normal.cross(ref_up).normalized()
    shift_dir = normal.cross(tangent).normalized()
    rot = Matrix.Rotation(math.radians(tol_rot * 0.98), 4, tangent)
    rot_about = Matrix.Translation(pivot) @ rot @ Matrix.Translation(-pivot)

    _de_set_json(de, "worst_case_backup_json", {
        "partner_matrix": _mat_to_list(b0),
        "reference_rel": _mat_to_list(ref_rel),
    })
    de.previewing_worst_case = True

    shift = Matrix.Translation(shift_dir * (tol_offset * 0.98 * geometry.BU_PER_NM))
    ctrl_b.matrix_world = shift @ rot_about @ b0
    context.view_layer.update()
    refresh_live_diagnostics(context, reference_rel=ref_rel)
    return True


# ---------------------------------------------------------------------------
# Lightweight GPU viewport overlay (state-safe on Blender 5.0-5.2 / Vulkan)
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


def _builtin_shader(gpu, *names):
    for name in names:
        try:
            return name, gpu.shader.from_builtin(name)
        except Exception:
            continue
    return None, None


def _draw_dock_overlay():
    """Draw interface patch dots, capture cone, twist ring and Face to Face picks."""
    scene = getattr(bpy.context, "scene", None)
    if scene is None:
        return
    try:
        from . import props
        if not props.dock_edit(scene).active:
            return
    except Exception:
        return
    try:
        import gpu
        from gpu_extras.batch import batch_for_shader
    except Exception:
        return

    _line_name, line_shader = _builtin_shader(gpu, "POLYLINE_UNIFORM_COLOR", "UNIFORM_COLOR")
    _tri_name, tri_shader = _builtin_shader(gpu, "UNIFORM_COLOR")
    _pt_name, point_shader = _builtin_shader(gpu, "POINT_UNIFORM_COLOR", "UNIFORM_COLOR")
    if line_shader is None or tri_shader is None or point_shader is None:
        return

    if _OVERLAY_STATE.get("scene_name") not in ("", scene.name):
        return
    p_a = _OVERLAY_STATE["contact_anchor_bu"]
    p_b = _OVERLAY_STATE["contact_partner_bu"]
    normal = _OVERLAY_STATE["contact_normal_bu"]
    normal = Vector((0.0, 0.0, 1.0)) if normal.length < 1e-6 else normal.normalized()
    mid = 0.5 * (p_a + p_b)
    tol_bu = max(0.02, float(_OVERLAY_STATE["tol_offset_nm"]) * geometry.BU_PER_NM)
    rot_rad = math.radians(min(85.0, max(5.0, float(_OVERLAY_STATE["tol_rot_deg"]))))
    passes = bool(_OVERLAY_STATE["passes"])

    state = gpu.state
    prev = {}
    for key, getter in (("depth", "depth_test_get"), ("blend", "blend_get"),
                        ("line", "line_width_get"), ("point", "point_size_get"),
                        ("mask", "depth_mask_get")):
        fn = getattr(state, getter, None)
        if fn is not None:
            try:
                prev[key] = fn()
            except Exception:
                pass

    viewport = None
    try:
        viewport = tuple(state.viewport_get()[2:4])
    except Exception:
        viewport = None

    def _lines(prim, verts, color, width):
        try:
            state.line_width_set(width)
        except Exception:
            pass
        line_shader.bind()
        try:
            if viewport is not None:
                line_shader.uniform_float("viewportSize", viewport)
                line_shader.uniform_float("lineWidth", width)
        except Exception:
            pass
        line_shader.uniform_float("color", color)
        batch_for_shader(line_shader, prim, {"pos": [tuple(p) for p in verts]}).draw(line_shader)

    try:
        state.blend_set("ALPHA")
        state.depth_test_set("LESS_EQUAL")

        ring_r = max(tol_bu * 1.15, 0.08)
        ring_verts, u_vec, _v_vec = _circle_ring_verts(mid, normal, ring_r, segments=40)
        _lines("LINE_STRIP", ring_verts, (0.95, 0.78, 0.22, 0.92), 2.5)
        _lines("LINES", [mid + u_vec * (ring_r * 0.75), mid + u_vec * (ring_r * 1.35)],
               (0.95, 0.78, 0.22, 0.92), 2.5)

        cone_h = max(tol_bu * 1.6, 0.10)
        cone_r = cone_h * math.tan(rot_rad)
        rim_verts, _, _ = _circle_ring_verts(mid + normal * cone_h, normal, cone_r, segments=24)
        tri_verts = []
        for i in range(len(rim_verts) - 1):
            tri_verts.extend([tuple(mid), tuple(rim_verts[i]), tuple(rim_verts[i + 1])])
        tri_shader.bind()
        tri_shader.uniform_float("color", (0.18, 0.85, 0.45, 0.16) if passes else (0.95, 0.30, 0.22, 0.20))
        batch_for_shader(tri_shader, "TRIS", {"pos": tri_verts}).draw(tri_shader)
        _lines("LINE_STRIP", rim_verts,
               (0.18, 0.85, 0.45, 0.65) if passes else (0.95, 0.30, 0.22, 0.70), 1.5)

        for point, n_vec, color in _OVERLAY_STATE.get("picks", ()):
            _lines("LINES", [point, point + Vector(n_vec) * max(0.15, ring_r)], color, 2.0)

        try:
            state.point_size_set(10.0)
        except Exception:
            pass
        point_shader.bind()
        point_shader.uniform_float("color", (0.20, 0.95, 0.50, 0.98) if passes else (1.0, 0.32, 0.24, 0.98))
        pts = [tuple(p_a), tuple(p_b)] + [tuple(p) for p, _n, _c in _OVERLAY_STATE.get("picks", ())]
        batch_for_shader(point_shader, "POINTS", {"pos": pts}).draw(point_shader)
    except Exception as exc:
        logger.debug("Dock overlay draw failed: %s", exc)
    finally:
        for key, setter in (("depth", "depth_test_set"), ("blend", "blend_set"),
                            ("line", "line_width_set"), ("point", "point_size_set"),
                            ("mask", "depth_mask_set")):
            fn = getattr(state, setter, None)
            if fn is None:
                continue
            try:
                if key in prev:
                    fn(prev[key])
                elif key == "depth":
                    fn("NONE")
                elif key == "blend":
                    fn("NONE")
                elif key in ("line", "point"):
                    fn(1.0)
            except Exception:
                pass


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
    return sorted(order[:half]), sorted(order[half:])


def partition_substrate_for_split(
    context,
    react_node,
    group_a_indices,
    group_b_indices,
    product_names=("", ""),
):
    """Validate member partition, create/update derived P1 & P2 cast items, and wire ``react_node``.

    Every member of the input substrate belongs to exactly one product group.
    ``PB_AgentCastItem`` rows are NEVER held across ``s.cast.add()`` (Blender may
    reallocate the collection): plain values are copied first and rows are
    re-resolved by uid.
    """
    from . import props

    scene = context.scene
    s = props.settings(scene)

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
    src_uid = int(src_cast.uid)
    src_name = str(src_cast.name)
    src_pid = str(src_cast.puppet_id)
    src_mobility = float(src_cast.mobility)
    src_tumbling = float(src_cast.tumbling)
    src_derived = bool(src_cast.is_derived_product)
    src_cast = None  # never touch the row again after this point
    if src_derived:
        raise ValueError("Cannot split an already-derived split product.")

    members, _o2m, _owners = geometry.resolve_puppet_drawables(context, src_pid)
    n_members = len(members)
    if n_members < 2:
        raise ValueError(
            f"Substrate '{src_name}' has only {n_members} member(s); split its chain/domains first."
        )

    ga = sorted({int(i) for i in group_a_indices})
    gb = sorted({int(i) for i in group_b_indices})
    if not ga or not gb:
        raise ValueError("Both P1 and P2 groups must contain at least one member.")
    if set(ga).intersection(gb):
        raise ValueError("Every member must belong to only one product group (overlap detected).")
    if set(ga).union(gb) != set(range(n_members)):
        raise ValueError(
            f"Partition must cover every substrate member 0..{n_members - 1} exactly once."
        )

    existing_out_uids = [
        int(tok.strip()) for tok in (getattr(react_node, "output_cast_uids", "") or "").split(",")
        if tok.strip().isdigit()
    ]

    out_uids = []
    for idx, (grp, suffix) in enumerate(((ga, "P1"), (gb, "P2"))):
        item_uid = None
        if idx < len(existing_out_uids):
            cand = props.cast_by_uid(scene, existing_out_uids[idx])
            if cand is not None and cand.is_derived_product and int(cand.source_cast_uid) == src_uid:
                item_uid = int(cand.uid)
        if item_uid is None:
            item_uid = int(props.new_uid(scene))
            row = s.cast.add()
            row.uid = item_uid
            row.is_derived_product = True
            row.source_cast_uid = src_uid
            row.count = 0
            row.mobility = src_mobility
            row.tumbling = src_tumbling
            row = None
        item = props.cast_by_uid(scene, item_uid)
        custom_name = product_names[idx] if idx < len(product_names) else ""
        item.name = custom_name or f"{src_name}_{suffix}"
        item.puppet_id = src_pid
        item.source_member_indices_json = json.dumps(grp, separators=(",", ":"))
        out_uids.append(item_uid)

    if hasattr(react_node, "react_mode"):
        react_node.react_mode = "SPLIT"
    if hasattr(react_node, "input_cast_uids") and not (react_node.input_cast_uids or "").strip():
        react_node.input_cast_uids = str(src_uid)
    if hasattr(react_node, "output_cast_uids"):
        react_node.output_cast_uids = f"{out_uids[0]},{out_uids[1]}"
    if hasattr(react_node, "split_groups_json"):
        react_node.split_groups_json = json.dumps([ga, gb], separators=(",", ":"))

    return props.cast_by_uid(scene, out_uids[0]), props.cast_by_uid(scene, out_uids[1])


# ---------------------------------------------------------------------------
# App handlers: load_post self-heal + live depsgraph update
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
    """Self-heal Dock Edit Mode on reopen (cancel if pose/puppet vanished, else resume)."""
    from . import props

    _remove_overlay()
    invalidate_point_cache()
    for scene in bpy.data.scenes:
        de = props.dock_edit(scene)
        if not de.active:
            continue
        pose = geometry.find_pose_by_uid(scene, de.pose_uid)
        ctrl_a = geometry.find_puppet_controller(scene, de.anchor_puppet_id)
        ctrl_b = geometry.find_puppet_controller(scene, de.partner_puppet_id)
        if pose is None or ctrl_a is None or ctrl_b is None or not de.snapshot_json:
            logger.info("Dock Edit Mode self-healed on load (missing pose, puppet or snapshot).")
            cancel_dock_edit(scene)
        else:
            _install_overlay()


def register():
    if _on_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load_post)
    if _on_depsgraph_update_post not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph_update_post)


def unregister():
    # Roll back any open transaction while its recovery data still exists.
    try:
        from . import props
        for scene in bpy.data.scenes:
            de = getattr(scene, "pb_dock_edit", None)
            if de is not None and de.active:
                cancel_dock_edit(scene)
    except Exception as exc:
        logger.warning("Could not cancel Dock Edit during unregister: %s", exc)
    _remove_overlay()
    invalidate_point_cache()
    for handler_list, fn in (
        (bpy.app.handlers.load_post, _on_load_post),
        (bpy.app.handlers.depsgraph_update_post, _on_depsgraph_update_post),
    ):
        for h in list(handler_list):
            # A reload can leave the old function installed. Other modules
            # also have an _on_load_post, so match its owner as well.
            if (getattr(h, "__module__", "") == fn.__module__
                    and getattr(h, "__name__", "") == fn.__name__):
                try:
                    handler_list.remove(h)
                except ValueError:
                    pass
