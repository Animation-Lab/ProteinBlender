"""Simulation configuration assembly, Blender 5.0+ slotted-Action baking, and cleanup.

Compiles all cast puppets and ``PBBrainTree`` graphs into a bpy-free ``SimConfig``,
runs ``engine.Simulation(config).run()`` offline, and bulk-writes native Blender 5.0+
slotted Action F-curves (``fcurve_ensure_for_datablock`` + ``foreach_set``) with
zero per-frame simulation Python handlers.
"""

from dataclasses import replace as dc_replace
import hashlib
import json
import logging
import math
import uuid
from typing import Dict, List, Optional, Sequence, Tuple

import bpy
from bpy.app.handlers import persistent
import numpy as np
from mathutils import Matrix, Quaternion, Vector

from . import cache, colors, geometry
from ..core import pose_colors
from .spec import (
    BoxSpec,
    BrainSpec,
    CastSpec,
    DockSpec,
    EventRecord,
    NODE_POSE,
    NODE_REACT,
    REACT_SPLIT,
    REACT_SWAP,
    ReactSpec,
    SimConfig,
    SimResult,
    WAIT_RANDOM,
    WALL_BOUNCE,
    WALL_WRAP,
)

logger = logging.getLogger(__name__)

SIM_TAG = "pb_agent_sim_managed"
PREVIEW_TAG = "pb_agent_sim_preview"
ACTION_TAG = "pb_agent_sim_action"
GENERATED_TAG = "pb_sim_generated"
SCENE_NAME_TAG = "pb_sim_scene_name"
CAST_UID_TAG = "pb_sim_cast_uid"
CAST_NAME_TAG = "pb_sim_cast_name"
INSTANCE_IDX_TAG = "pb_sim_instance_idx"

COLLECTION_NAME = "PB Simulation"
PREVIEW_COLLECTION_NAME = "PB Simulation Preview"

# Tracks the placement-input signature that produced the last preview_placement()
# result so stale placement_ok=False flags never block Simulate after box/count edits.
_LAST_PLACEMENT_SIG: Dict[str, str] = {}


# ---------------------------------------------------------------------------
# Readiness checks & stale-bake signature (strictly read-only, safe in draw())
# ---------------------------------------------------------------------------

def _placement_inputs_sig(scene) -> str:
    """Lightweight deterministic signature of inputs that affect Frame-1 placement."""
    from . import props

    s = props.settings(scene)
    box = s.box
    if box is not None and box.name in scene.objects:
        mw = box.matrix_world
        disp = abs(float(getattr(box, "empty_display_size", 1.0))) if box.type == "EMPTY" else 1.0
        cols = mw.to_3x3().col
        world_size = [round(float(cols[i].length) * disp * props.NM_PER_SCALE, 4) for i in range(3)]
    else:
        world_size = [round(float(v), 4) for v in s.box_size_nm]
    payload = {
        "box_size": world_size,
        "prop_size": [round(float(v), 4) for v in s.box_size_nm],
        "wall_mode": str(s.wall_mode),
        "seed": int(s.seed),
        "cast": [
            (int(c.uid), str(c.puppet_id), int(c.count), bool(getattr(c, "is_derived_product", False)))
            for c in s.cast
        ],
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha1(blob).hexdigest()


def readiness_problems(scene, *, include_placement_preview: bool = True) -> List[str]:
    """Return a list of plain-English problems blocking simulation, or ``[]`` if ready."""
    from . import brain_tree, props

    problems: List[str] = []
    s = props.settings(scene)
    de = props.dock_edit(scene)

    if de is not None and de.active:
        problems.append("Finish or cancel 3D Dock Edit Mode before simulating.")

    if s.box is None or s.box.name not in scene.objects:
        problems.append("Simulation Box is missing. Create or restore the box first.")

    if len(s.cast) == 0:
        problems.append("Add at least one puppet to the simulation cast.")
        return problems

    active_total = sum(
        int(c.count) for c in s.cast if not getattr(c, "is_derived_product", False)
    )
    if active_total <= 0:
        problems.append("Set count >= 1 on at least one cast puppet.")

    puppets_by_id = {
        it.item_id: it
        for it in getattr(scene, "outliner_items", ())
        if it.item_type == "PUPPET"
    }
    pose_uids = {p.uid for p in getattr(scene, "pose_library", ()) if p.uid}

    for item in s.cast:
        if getattr(item, "is_derived_product", False):
            src = props.cast_by_uid(scene, item.source_cast_uid)
            if src is None:
                problems.append(
                    f"Derived split product '{item.name}' is missing its source substrate."
                )
            continue

        if item.puppet_id not in puppets_by_id:
            problems.append(f"Puppet '{item.name}' is no longer in the scene.")
            continue

        if item.brain is not None:
            prefix = f"{item.name}: "
            try:
                errs = brain_tree.validate_brain_tree(scene, item)
                for err in errs:
                    msg = err if err.startswith(prefix) else f"{prefix}{err}"
                    if msg not in problems:
                        problems.append(msg)
            except Exception as exc:
                problems.append(f"{item.name}: brain validation error ({exc})")

            # Extra check for dangling pose UIDs directly on active (unmuted) nodes.
            for node in getattr(item.brain, "nodes", ()):
                if getattr(node, "mute", False):
                    continue
                p_uid = getattr(node, "pose_uid", "") or ""
                if p_uid and p_uid not in pose_uids:
                    msg = f"{item.name}: node '{node.label or node.name}' references a missing pose."
                    if msg not in problems:
                        problems.append(msg)

    # Flexible linker guard.
    for warn in geometry.detect_cast_linkers(scene, s.cast):
        problems.append(warn)

    # Box overflow check from last placement preview ONLY if inputs have not changed.
    if include_placement_preview and not s.placement_ok and s.placement_summary:
        last_sig = _LAST_PLACEMENT_SIG.get(scene.name)
        if last_sig and last_sig == _placement_inputs_sig(scene):
            problems.append(f"Box placement failed: {s.placement_summary}")

    return problems


def _serialize_brain_for_sig(tree, scene) -> object:
    if tree is None:
        return None
    nodes_data = []
    for node in sorted(tree.nodes, key=lambda n: n.name):
        parent = node.parent
        parent_name = parent.name if parent is not None else ""
        seq_frames = 0
        if parent is not None and getattr(parent, "bl_idname", "") == "NodeFrame":
            seq_frames = int(parent.get("pb_sequence_frames", 0) or 0)
        entry = [
            node.bl_idname,
            node.name,
            bool(getattr(node, "mute", False)),
            getattr(node, "node_id", ""),
            getattr(node, "pose_uid", ""),
            bool(getattr(node, "start_here", False)),
            int(getattr(node, "blend_frames", 0)),
            getattr(node, "wait_mode", ""),
            (node.wait_min_frames, node.wait_max_frames)
            if getattr(node, "wait_mode", "") == WAIT_RANDOM
            else round(float(getattr(node, "wait_frames", 0.0)), 4),
            getattr(node, "dock_pose_uid", ""),
            getattr(node, "partner_slot", ""),
            round(float(getattr(node, "capture_offset_nm", 0.0)), 4),
            round(float(getattr(node, "capture_rotation_deg", 0.0)), 4),
            bool(getattr(node, "two_fold_symmetry", False)),
            round(float(getattr(node, "chance_pct", 0.0)), 4),
            getattr(node, "settle_mode", ""),
            int(getattr(node, "settle_frames", 0)),
            round(float(getattr(node, "max_settle_nm", 0.0)), 4),
            round(float(getattr(node, "max_settle_deg", 0.0)), 4),
            getattr(node, "react_mode", ""),
            getattr(node, "input_cast_uids", ""),
            getattr(node, "output_cast_uids", ""),
            getattr(node, "split_groups_json", ""),
            bool(getattr(node, "release_all", True)),
            getattr(node, "target_node_id", ""),
            parent_name,
            seq_frames,
        ]
        if node.bl_idname == "PBNodePose" and node.color_uid != pose_colors.KEEP:
            pose = geometry.find_pose_by_uid(scene, node.pose_uid)
            swatches = {}
            if pose and (node.color_uid == pose_colors.CAPTURED
                         or pose_colors.variant(pose, node.color_uid)):
                swatches = pose_colors.palette(pose, node.color_uid)
            entry.extend([node.color_uid, pose_colors.duration_frames(scene, node), swatches])
        nodes_data.append(entry)

    links_data = sorted(
        (
            lk.from_node.name,
            lk.from_socket.name,
            lk.to_node.name,
            lk.to_socket.name,
            bool(getattr(lk, "is_muted", False)),
        )
        for lk in tree.links
        if lk.is_valid
    )

    # Record relative visual ordering of multi-branch fan-outs (used by brain_tree.next_nodes).
    fanout_order = []
    by_socket: Dict[Tuple[str, str], List[object]] = {}
    for lk in tree.links:
        if lk.is_valid and not getattr(lk, "is_muted", False):
            by_socket.setdefault((lk.from_node.name, lk.from_socket.name), []).append(lk.to_node)
    for key in sorted(by_socket.keys()):
        targets = by_socket[key]
        if len(targets) > 1:
            ordered = [
                tn.name
                for tn in sorted(
                    targets,
                    key=lambda n: (-float(n.location.y), float(n.location.x), n.name),
                )
            ]
            fanout_order.append([key[0], key[1], ordered])

    return {
        "name": tree.name,
        "nodes": nodes_data,
        "links": links_data,
        "fanout_order": fanout_order,
    }


def _safe_prop_val(val):
    """Convert an IDProperty/modifier input value into a deterministic JSON-serializable value."""
    if val is None or isinstance(val, (bool, int, str)):
        return val
    if isinstance(val, float):
        return round(val, 5)
    if isinstance(val, bpy.types.ID):
        return f"ID:{type(val).__name__}:{val.name}"
    try:
        seq = list(val)
        return [_safe_prop_val(x) for x in seq[:16]]
    except TypeError:
        return str(type(val).__name__)


def _material_sig(mat) -> object:
    if mat is None:
        return None
    orig = geometry.resolve_original_material(mat)
    if orig is None:
        return None
    sig = {
        "name": orig.name,
        "diffuse": [round(float(v), 4) for v in getattr(orig, "diffuse_color", (0.0, 0.0, 0.0, 1.0))],
    }
    nt = getattr(orig, "node_tree", None)
    if nt is not None:
        n_nodes = len(nt.nodes)
        n_links = len(nt.links)
        key_vals = []
        for nd in sorted(nt.nodes, key=lambda n: n.name):
            if nd.type in ("BSDF_PRINCIPLED", "RGB", "EMISSION", "MIX_SHADER"):
                vals = []
                for inp in nd.inputs[:6]:
                    dv = getattr(inp, "default_value", None)
                    if dv is not None:
                        vals.append((inp.name, _safe_prop_val(dv)))
                key_vals.append((nd.name, nd.type, vals))
        sig["nt"] = (n_nodes, n_links, key_vals)
    return sig


def _template_revision_for_puppet(
    scene,
    puppet_id: str,
    sim_hidden: Dict[str, dict],
    has_saved_poses: bool,
) -> object:
    """Fast, strictly read-only revision fingerprint of a cast puppet's templates.

    Captures authored visibility (excluding simulation-induced hiding), mesh/pointcloud
    geometry bounds & counts, visual styles/modifiers, materials, ligands, and live
    transforms (when the puppet has no saved poses).
    """
    from ..core import hetero_groups, morphsets
    from ..utils.chain_utils import get_puppet_member_objects
    from ..utils.scene_manager import ProteinBlenderScene

    puppet_item = geometry.find_puppet_item(scene, puppet_id)
    if puppet_item is None:
        return None

    scene_obj_names = set(scene.objects.keys())
    sm = ProteinBlenderScene.get_instance()
    raw_members = get_puppet_member_objects(scene, sm, puppet_item)
    ctrl = geometry.find_puppet_controller(scene, puppet_id)

    # Pick active view layer if bound to this scene, else first view layer.
    ctx_vl = getattr(bpy.context, "view_layer", None)
    ctx_scene = getattr(bpy.context, "scene", None)
    if ctx_vl is not None and ctx_scene == scene:
        vl = ctx_vl
    else:
        vl = scene.view_layers[0] if len(scene.view_layers) > 0 else None

    tracked = []
    seen = set()

    def _add(o):
        if o is None or o.name in seen or o.name not in scene_obj_names:
            return
        seen.add(o.name)
        tracked.append(o)

    for obj in raw_members:
        if obj is None or obj.name not in scene_obj_names:
            continue
        _add(obj)
        if obj.get(morphsets.TAG):
            for disp in geometry._resolve_morphset_display_objects(scene, obj):
                _add(disp)
                for lig in hetero_groups.ligands_on(disp):
                    _add(lig)
        else:
            for lig in hetero_groups.ligands_on(obj):
                _add(lig)

    ctrl_inv = ctrl.matrix_world.inverted() if ctrl is not None else Matrix.Identity(4)

    obj_sigs = []
    for obj in tracked:
        rec = sim_hidden.get(obj.name)
        authored_hide_vp = bool(obj.hide_viewport)
        in_vl = vl is not None and obj.name in vl.objects
        cur_hg = bool(obj.hide_get(view_layer=vl)) if in_vl else False
        # Simulation hiding sets hide_set(True) without modifying hide_viewport.
        authored_hide_get = bool(rec.get("hide_get", False)) if (rec is not None and cur_hg) else cur_hg

        data = obj.data
        data_sig = None
        if data is not None:
            if isinstance(data, bpy.types.Mesh):
                data_sig = ("MESH", data.name, len(data.vertices), len(data.polygons))
            elif hasattr(bpy.types, "PointCloud") and isinstance(data, bpy.types.PointCloud):
                data_sig = ("PC", data.name, len(data.points))
            else:
                data_sig = (obj.type, data.name)

        bbox_sig = [round(float(c), 4) for corner in obj.bound_box for c in corner]

        mods_sig = []
        from ..utils import gn_compat
        for mod in obj.modifiers:
            ng = getattr(mod, "node_group", None)
            m_items = []
            if mod.type == "NODES" and ng is not None:
                iface = getattr(ng, "interface", None)
                items_tree = getattr(iface, "items_tree", ()) if iface is not None else ()
                for item in items_tree:
                    if getattr(item, "in_out", "") != "INPUT":
                        continue
                    if getattr(item, "socket_type", "") == "NodeSocketGeometry":
                        continue
                    ident = getattr(item, "identifier", "")
                    if not ident:
                        continue
                    val = gn_compat.read_modifier_socket(mod, ident, None)
                    m_items.append((ident, _safe_prop_val(val)))
            mods_sig.append((
                mod.name,
                mod.type,
                bool(mod.show_viewport),
                bool(mod.show_render),
                ng.name if ng is not None else "",
                m_items,
            ))

        mats_sig = [(slot.link, _material_sig(slot.material)) for slot in obj.material_slots]

        entry = {
            "name": obj.name,
            "type": obj.type,
            "hide_vp": authored_hide_vp,
            "hide_get": authored_hide_get,
            "data": data_sig,
            "bbox": bbox_sig,
            "d_style": str(getattr(obj, "domain_style", "")),
            "d_color": [round(float(v), 4) for v in getattr(obj, "domain_color", ())],
            "mods": mods_sig,
            "mats": mats_sig,
        }
        if not has_saved_poses:
            rel = ctrl_inv @ obj.matrix_world
            entry["live_rel"] = [round(float(rel[r][c]), 4) for r in range(4) for c in range(4)]
            if obj.get("pb_is_nucleic_acid", False):
                try:
                    from ..dna_builder import bender
                    entry["dna_bend"] = bender.capture_pose_state(obj)
                except Exception:
                    pass
        obj_sigs.append(entry)

    return {
        "memberships": str(getattr(puppet_item, "puppet_memberships", "")),
        "controller": str(getattr(puppet_item, "controller_object_name", "")),
        "objects": obj_sigs,
    }


def compute_signature(scene) -> str:
    """Compute a deterministic SHA1 signature over cast, box, run settings, brains, poses & templates.

    Returns ``"__ERROR__"`` if signature computation raises so callers never mistake
    a broken state for an up-to-date bake.
    """
    try:
        from . import props

        s = props.settings(scene)
        box = s.box
        if box is not None and box.name in scene.objects:
            mw = box.matrix_world
            box_data = {
                "name": box.name,
                "matrix_world": [round(float(mw[r][c]), 5) for r in range(4) for c in range(4)],
                "disp_size": round(float(getattr(box, "empty_display_size", 1.0)), 5),
                "size_nm": [round(float(v), 4) for v in s.box_size_nm],
                "wall_mode": s.wall_mode,
            }
        else:
            box_data = {
                "size_nm": [round(float(v), 4) for v in s.box_size_nm],
                "wall_mode": s.wall_mode,
            }

        sim_hidden = geometry._sim_hidden_originals_map(scene)

        cast_puppets = set()
        for c in s.cast:
            if c.puppet_id:
                cast_puppets.add(c.puppet_id)

        poses_by_puppet: Dict[str, int] = {}
        poses_data = []
        for pose in getattr(scene, "pose_library", ()):
            pids = [p for p in (pose.puppet_ids or "").split(",") if p]
            if not (cast_puppets.intersection(pids)):
                continue
            for pid in pids:
                poses_by_puppet[pid] = poses_by_puppet.get(pid, 0) + 1
            t_list = []
            for t in pose.transforms:
                t_list.append([
                    t.puppet_id,
                    t.object_name,
                    getattr(t, "slot_id", ""),
                    bool(t.is_controller),
                    [round(float(v), 5) for v in t.location],
                    [round(float(v), 5) for v in t.rotation_euler],
                    [round(float(v), 5) for v in t.scale],
                    bool(getattr(t, "has_anchor_relative", False)),
                    [round(float(v), 5) for v in getattr(t, "anchor_relative_location", (0, 0, 0))],
                    [round(float(v), 5) for v in getattr(t, "anchor_relative_rotation", (1, 0, 0, 0))],
                    round(float(getattr(t, "capture_offset_nm", 0.55)), 4),
                    round(float(getattr(t, "capture_rotation_deg", 45.0)), 4),
                    bool(getattr(t, "two_fold_symmetry", False)),
                ])
            poses_data.append({
                "uid": pose.uid,
                "name": pose.name,
                "puppet_ids": pose.puppet_ids,
                "modified": pose.modified_timestamp,
                "transforms": t_list,
                "filament_states": str(getattr(pose, "filament_states", "") or ""),
                "dna_bend_states": str(getattr(pose, "dna_bend_states", "") or ""),
            })

        cast_data = []
        for c in s.cast:
            is_derived = bool(getattr(c, "is_derived_product", False))
            tmpl_rev = (
                None
                if is_derived or not c.puppet_id
                else _template_revision_for_puppet(
                    scene,
                    c.puppet_id,
                    sim_hidden,
                    has_saved_poses=(poses_by_puppet.get(c.puppet_id, 0) > 0),
                )
            )
            cast_data.append({
                "uid": int(c.uid),
                "name": c.name,
                "puppet_id": c.puppet_id,
                "count": int(c.count),
                "mobility": round(float(c.mobility), 4),
                "tumbling": round(float(c.tumbling), 4),
                "is_derived": is_derived,
                "source_cast_uid": int(c.source_cast_uid),
                "source_members": c.source_member_indices_json,
                "brain": _serialize_brain_for_sig(c.brain, scene),
                "template": tmpl_rev,
            })

        payload = {
            "box": box_data,
            "run": {
                "frame_start": int(s.frame_start),
                "frames": int(s.frames),
                "ns_per_frame": round(float(s.ns_per_frame), 6),
                "seed": int(s.seed),
                "skip_idle_wait": bool(s.skip_idle_wait),
                "hide_originals": bool(s.hide_originals),
                "chem_on": bool(s.chemistry_clock_enabled),
                "chem_ms": round(float(s.chemistry_ms_per_frame), 6),
            },
            "cast": cast_data,
            "poses": poses_data,
        }
        blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha1(blob).hexdigest()
    except Exception as exc:
        logger.warning("compute_signature failed: %s", exc)
        return "__ERROR__"


# ---------------------------------------------------------------------------
# SimConfig builder
# ---------------------------------------------------------------------------

def _parse_int_list(json_str: str) -> List[int]:
    if not json_str:
        return []
    try:
        vals = json.loads(json_str)
        if isinstance(vals, list):
            return [int(v) for v in vals]
    except (ValueError, TypeError):
        pass
    return []


def _box_world_rigid(scene) -> Tuple[Vector, Quaternion, Tuple[float, float, float]]:
    """Return unscaled ``(box_loc_bu, box_rot_quat, box_size_nm)`` for the simulation box."""
    from . import props

    s = props.settings(scene)
    if s.box is not None and s.box.name in scene.objects:
        props.sync_props_from_box(scene)
        mw = s.box.matrix_world
        loc = mw.to_translation().copy()
        rot = mw.to_quaternion().normalized()
        # Derive world-space extents directly from world matrix columns so parented
        # scaled boxes match their visible wireframe dimensions accurately.
        disp = abs(float(getattr(s.box, "empty_display_size", 1.0))) if s.box.type == "EMPTY" else 1.0
        cols = mw.to_3x3().col
        size_nm = tuple(
            min(500.0, max(2.0, float(cols[i].length) * disp * props.NM_PER_SCALE))
            for i in range(3)
        )
    else:
        loc = Vector((0.0, 0.0, 0.0))
        rot = Quaternion((1.0, 0.0, 0.0, 0.0))
        size_nm = (float(s.box_size_nm[0]), float(s.box_size_nm[1]), float(s.box_size_nm[2]))
    return loc, rot, size_nm


def _enrich_brain_nodes(
    scene,
    cast_idx: int,
    brain: Optional[BrainSpec],
    shapes: Sequence[geometry.PuppetShape],
    docks: Dict[str, DockSpec],
) -> Optional[BrainSpec]:
    """Populate complex-pose partner poses/baselines and React substrate-relative transforms."""
    if brain is None:
        return None

    anchor_shape = shapes[cast_idx]
    new_nodes = dict(brain.nodes)

    # Lookup 2-fold flip quaternions by partner type for this anchor so complex
    # baselines account for both unflipped and flipped symmetric bindings.
    flip_by_partner: Dict[int, Tuple[float, float, float, float]] = {}
    flip_by_puppet: Dict[str, Tuple[float, float, float, float]] = {}
    for dock in docks.values():
        if dock.anchor_type == cast_idx and dock.two_fold_symmetry and dock.has_flip_quat:
            flip_by_partner.setdefault(int(dock.partner_type), dock.flip_quat_wxyz)
            if 0 <= dock.partner_type < len(shapes):
                flip_by_puppet.setdefault(shapes[dock.partner_type].puppet_id, dock.flip_quat_wxyz)

    # First pass: hydrate complex_partners, complex_partner_poses, and complex_pair_baselines_nm
    # on every multi-puppet NODE_POSE node (ES, TS, EP).
    for nid, node in list(new_nodes.items()):
        if node.kind != NODE_POSE or not node.pose_uid:
            continue
        pose = geometry.find_pose_by_uid(scene, node.pose_uid)
        if pose is None:
            continue
        pose_pids = [p for p in (pose.puppet_ids or "").split(",") if p]
        if len(pose_pids) < 2:
            continue
        partners = []
        partner_poses = []
        pair_baselines = []
        for other_idx, other_shape in enumerate(shapes):
            if other_idx == cast_idx:
                continue
            if other_shape.puppet_id not in pose_pids:
                continue

            # Partner's conformation index matching this complex pose.
            if node.pose_uid in other_shape.pose_uids:
                p_pose_idx = int(other_shape.pose_uids.index(node.pose_uid))
            else:
                p_pose_idx = -1

            if not other_shape.is_derived_product:
                rel = geometry.extract_root_relative_transform(
                    scene, pose, anchor_shape, other_shape
                )
                if rel is not None:
                    partners.append((other_idx, rel[0], rel[1]))
                    partner_poses.append((other_idx, p_pose_idx))
                    ov_nm = geometry.compute_pair_baseline_overlap_nm(
                        anchor_shape,
                        other_shape,
                        node.pose_uid,
                        rel[0],
                        rel[1],
                        flip_quat_wxyz=flip_by_partner.get(other_idx),
                    )
                    pair_baselines.append((other_idx, float(ov_nm)))
            else:
                # Derived split products keep their live post-cleavage transforms
                # (do NOT override via complex_partners), but DO get partner pose index
                # and crystal baseline overlap so post-cleavage EP transitions never
                # falsely block against the ES substrate baseline!
                rel_prod = geometry.extract_root_relative_transform(
                    scene, pose, anchor_shape, other_shape
                )
                if rel_prod is not None:
                    partner_poses.append((other_idx, p_pose_idx))
                    ov_nm = geometry.compute_pair_baseline_overlap_nm(
                        anchor_shape,
                        other_shape,
                        node.pose_uid,
                        rel_prod[0],
                        rel_prod[1],
                    )
                    # Also check the parent's flipped orientation if the parent substrate had 2-fold dock.
                    parent_flip = flip_by_puppet.get(other_shape.puppet_id)
                    if parent_flip is not None:
                        # Find the non-derived parent shape sharing puppet_id.
                        parent_shape = next(
                            (sh for sh in shapes if not sh.is_derived_product and sh.puppet_id == other_shape.puppet_id),
                            None,
                        )
                        if parent_shape is not None:
                            parent_rel = geometry.extract_root_relative_transform(
                                scene, pose, anchor_shape, parent_shape
                            )
                            if parent_rel is not None:
                                p_pos, p_quat = parent_rel
                                p_quat_flip = geometry._quat_mul_tuple(p_quat, parent_flip)
                                p_mat_flip = (
                                    Matrix.Translation(Vector(p_pos) * geometry.BU_PER_NM)
                                    @ Quaternion(p_quat_flip).to_matrix().to_4x4()
                                )
                                prod_flip_mat = p_mat_flip @ other_shape.offset_from_source_root_bu
                                fl_loc, fl_quat, _ = geometry._rigid_decompose(prod_flip_mat)
                                fl_pos_nm = (
                                    fl_loc[0] * geometry.NM_PER_BU,
                                    fl_loc[1] * geometry.NM_PER_BU,
                                    fl_loc[2] * geometry.NM_PER_BU,
                                )
                                ov_flip = geometry.compute_pair_baseline_overlap_nm(
                                    anchor_shape, other_shape, node.pose_uid, fl_pos_nm, fl_quat
                                )
                                ov_nm = max(ov_nm, ov_flip)
                    pair_baselines.append((other_idx, float(ov_nm)))

        if partners or partner_poses or pair_baselines:
            new_nodes[nid] = dc_replace(
                node,
                complex_partners=tuple(partners),
                complex_partner_poses=tuple(partner_poses),
                complex_pair_baselines_nm=tuple(pair_baselines),
            )

    # Build quick lookup from partner_type -> dock rel transform for fallback in React nodes.
    dock_rel_by_partner: Dict[int, Tuple[Tuple[float, float, float], Tuple[float, float, float, float]]] = {}
    for dock in docks.values():
        if dock.anchor_type == cast_idx:
            dock_rel_by_partner.setdefault(dock.partner_type, (dock.rel_pos_nm, dock.rel_quat_wxyz))

    # Build upstream pose lookup (node_id -> parent pose node_id) so React knows its entry pose.
    parent_pose_of: Dict[str, str] = {}
    for nid, node in new_nodes.items():
        if node.kind == NODE_POSE:
            # BFS downstream until next POSE
            stack = list(node.outputs)
            visited = set()
            while stack:
                cur = stack.pop()
                if not cur or cur in visited:
                    continue
                visited.add(cur)
                cnode = new_nodes.get(cur)
                if cnode is None or cnode.kind == NODE_POSE:
                    continue
                parent_pose_of.setdefault(cur, nid)
                stack.extend(cnode.outputs)

    # Second pass: hydrate ReactSpec output_rel_*, output_sub_rel_*, and split_member_groups.
    for nid, node in list(new_nodes.items()):
        if node.kind != NODE_REACT or node.react is None:
            continue
        react = node.react

        # Look for downstream POSE node (e.g., EP) and upstream POSE node (e.g., TS3/ES).
        dest_pose = None
        for out_id in node.outputs:
            out_n = new_nodes.get(out_id)
            if out_n is not None and out_n.kind == NODE_POSE and out_n.pose_uid:
                dest_pose = geometry.find_pose_by_uid(scene, out_n.pose_uid)
                break
        src_pose = None
        src_pose_nid = parent_pose_of.get(nid)
        if src_pose_nid and new_nodes[src_pose_nid].pose_uid:
            src_pose = geometry.find_pose_by_uid(scene, new_nodes[src_pose_nid].pose_uid)

        out_positions = []
        out_quats = []
        out_sub_positions = []
        out_sub_quats = []
        split_groups = []

        if react.mode == REACT_SPLIT:
            in_type = react.input_types[0] if react.input_types else -1
            sub_rel = None
            if 0 <= in_type < len(shapes):
                for candidate_pose in (src_pose, dest_pose):
                    if candidate_pose is not None:
                        sub_rel = geometry.extract_root_relative_transform(
                            scene, candidate_pose, anchor_shape, shapes[in_type]
                        )
                        if sub_rel is not None:
                            break
                if sub_rel is None:
                    sub_rel = dock_rel_by_partner.get(in_type)

            if sub_rel is None:
                sub_mat_bu = Matrix.Identity(4)
            else:
                s_pos, s_quat = sub_rel
                sub_mat_bu = (
                    Matrix.Translation(Vector(s_pos) * geometry.BU_PER_NM)
                    @ Quaternion(s_quat).to_matrix().to_4x4()
                )

            for out_t in react.output_types:
                if 0 <= out_t < len(shapes):
                    out_shape = shapes[out_t]
                    # Substrate-root-relative offset (composed with live held substrate at cleavage).
                    sub_loc_bu, sub_q, _sub_sc = geometry._rigid_decompose(
                        out_shape.offset_from_source_root_bu
                    )
                    if sub_q[0] < 0.0:
                        sub_q = (-sub_q[0], -sub_q[1], -sub_q[2], -sub_q[3])
                    out_sub_positions.append((
                        float(sub_loc_bu[0]) * geometry.NM_PER_BU,
                        float(sub_loc_bu[1]) * geometry.NM_PER_BU,
                        float(sub_loc_bu[2]) * geometry.NM_PER_BU,
                    ))
                    out_sub_quats.append((
                        float(sub_q[0]), float(sub_q[1]), float(sub_q[2]), float(sub_q[3])
                    ))

                    # Also keep anchor-relative fallback populated for backwards compatibility.
                    prod_mat_bu = sub_mat_bu @ out_shape.offset_from_source_root_bu
                    loc_bu = prod_mat_bu.to_translation()
                    quat = prod_mat_bu.to_quaternion().normalized()
                    if quat.w < 0.0:
                        quat = Quaternion((-quat.w, -quat.x, -quat.y, -quat.z))
                    out_positions.append((
                        float(loc_bu.x) * geometry.NM_PER_BU,
                        float(loc_bu.y) * geometry.NM_PER_BU,
                        float(loc_bu.z) * geometry.NM_PER_BU,
                    ))
                    out_quats.append((float(quat.w), float(quat.x), float(quat.y), float(quat.z)))
                    split_groups.append(tuple(int(i) for i in out_shape.source_member_indices))
                else:
                    out_sub_positions.append((0.0, 0.0, 0.0))
                    out_sub_quats.append((1.0, 0.0, 0.0, 0.0))
                    out_positions.append((0.0, 0.0, 0.0))
                    out_quats.append((1.0, 0.0, 0.0, 0.0))
                    split_groups.append(())
        else:
            # REACT_SWAP: read output product transform from destination complex pose or input dock.
            fallback_rel = None
            if react.input_types:
                in_t = react.input_types[0]
                if src_pose is not None and 0 <= in_t < len(shapes):
                    fallback_rel = geometry.extract_root_relative_transform(
                        scene, src_pose, anchor_shape, shapes[in_t]
                    )
                if fallback_rel is None:
                    fallback_rel = dock_rel_by_partner.get(in_t)

            for out_t in react.output_types:
                rel = None
                if 0 <= out_t < len(shapes):
                    for candidate_pose in (dest_pose, src_pose):
                        if candidate_pose is not None:
                            rel = geometry.extract_root_relative_transform(
                                scene, candidate_pose, anchor_shape, shapes[out_t]
                            )
                            if rel is not None:
                                break
                if rel is None:
                    rel = fallback_rel or ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0, 0.0))
                out_positions.append(rel[0])
                out_quats.append(rel[1])

        new_react = dc_replace(
            react,
            output_rel_pos_nm=tuple(out_positions),
            output_rel_quat_wxyz=tuple(out_quats),
            split_member_groups=tuple(split_groups) if split_groups else react.split_member_groups,
            output_sub_rel_pos_nm=tuple(out_sub_positions) if out_sub_positions else react.output_sub_rel_pos_nm,
            output_sub_rel_quat_wxyz=tuple(out_sub_quats) if out_sub_quats else react.output_sub_rel_quat_wxyz,
        )
        new_nodes[nid] = dc_replace(node, react=new_react)

    return dc_replace(brain, nodes=new_nodes)


def build_sim_config(context) -> Tuple[SimConfig, dict]:
    """Snapshot evaluated puppet geometry, compile all brains, and return ``(SimConfig, meta)``.

    Caller is responsible for calling ``geometry.release_frozen_datablocks(meta["frozen_datablocks"])``
    if the returned config is only used for preview/diagnostics (not baked into scene objects).
    """
    from . import brain_tree, props

    scene = context.scene
    s = props.settings(scene)
    geometry.backfill_pose_uids(scene)

    cast_items = list(s.cast)
    if not cast_items:
        raise ValueError("Simulation cast is empty.")

    cast_index_map: Dict[int, int] = {int(item.uid): idx for idx, item in enumerate(cast_items)}
    n_cast = len(cast_items)

    # Step 1: Compile all brains first to discover the complete ordered pose_uids per cast.
    pose_maps: List[Dict[str, int]] = []
    for item in cast_items:
        if getattr(item, "is_derived_product", False):
            pose_maps.append({})
        else:
            p_list = geometry.poses_for_puppet(scene, item.puppet_id)
            pose_maps.append({p.uid: i for i, p in enumerate(p_list) if p.uid})

    compiled_brains: List[Optional[BrainSpec]] = [None] * n_cast
    raw_docks: Dict[str, object] = {}

    for idx, item in enumerate(cast_items):
        if getattr(item, "is_derived_product", False) or item.brain is None:
            compiled_brains[idx] = None
            continue
        compiled_brains[idx] = brain_tree.compile_brain_tree(
            scene, item, cast_index_map, pose_maps[idx], raw_docks
        )

    # Step 2: Snapshot frozen evaluated geometry ONCE per non-derived puppet, then derive splits.
    shapes: List[Optional[geometry.PuppetShape]] = [None] * n_cast
    all_frozen_datablocks: List[object] = []

    try:
        # First pass: non-derived puppets.
        for idx, item in enumerate(cast_items):
            if getattr(item, "is_derived_product", False):
                continue
            ordered_uids = [uid for uid, _p_i in sorted(pose_maps[idx].items(), key=lambda kv: kv[1])]
            shape = geometry.build_puppet_shape(
                context,
                item.puppet_id,
                pose_uids=ordered_uids if ordered_uids else None,
                display_name=item.name,
            )
            shapes[idx] = shape
            all_frozen_datablocks.extend(shape.frozen_datablocks)

        # Second pass: derived React(Split) products.
        for idx, item in enumerate(cast_items):
            if not getattr(item, "is_derived_product", False):
                continue
            src_idx = cast_index_map.get(int(item.source_cast_uid))
            if src_idx is None or shapes[src_idx] is None:
                raise ValueError(
                    f"Derived product '{item.name}' references missing source cast UID {item.source_cast_uid}."
                )
            member_indices = _parse_int_list(item.source_member_indices_json)
            shapes[idx] = geometry.build_split_product_shape(
                shapes[src_idx], member_indices, item.name
            )

        # Step 3: Turn compiled dock requests (plain dicts or DockSpecs) into authoritative DockSpecs.
        docks: Dict[str, DockSpec] = {}
        for dock_id, req in raw_docks.items():
            if isinstance(req, DockSpec):
                pose = geometry.find_pose_by_uid(scene, req.pose_uid)
                a_t, p_t = req.anchor_type, req.partner_type
                if 0 <= a_t < n_cast and 0 <= p_t < n_cast:
                    p_pose_idx = pose_maps[p_t].get(req.pose_uid, -1)
                    docks[dock_id] = geometry.extract_dock_spec(
                        scene,
                        pose,
                        a_t,
                        p_t,
                        shapes[a_t],
                        shapes[p_t],
                        partner_slot=req.partner_slot,
                        capture_offset_nm=req.capture_offset_nm,
                        capture_rotation_deg=req.capture_rotation_deg,
                        two_fold_symmetry=req.two_fold_symmetry,
                        ref_contact_ns=req.ref_contact_ns,
                        partner_pose_index=p_pose_idx,
                    )
                else:
                    docks[dock_id] = req
            elif isinstance(req, dict):
                pose_uid = str(req.get("pose_uid", ""))
                a_t = int(req.get("anchor_type", 0))
                p_t = int(req.get("partner_type", 0))
                if not (0 <= a_t < n_cast and 0 <= p_t < n_cast):
                    continue
                pose = geometry.find_pose_by_uid(scene, pose_uid)
                p_pose_idx = pose_maps[p_t].get(pose_uid, -1)
                docks[dock_id] = geometry.extract_dock_spec(
                    scene,
                    pose,
                    a_t,
                    p_t,
                    shapes[a_t],
                    shapes[p_t],
                    partner_slot=str(req.get("partner_slot", "")),
                    capture_offset_nm=req.get("capture_offset_nm"),
                    capture_rotation_deg=req.get("capture_rotation_deg"),
                    two_fold_symmetry=req.get("two_fold_symmetry"),
                    ref_contact_ns=float(req.get("ref_contact_ns", 1.0)),
                    partner_pose_index=p_pose_idx,
                )

        # Step 4: Hydrate complex_partners, partner poses, pair baselines & React offsets.
        hydrated_brains: List[Optional[BrainSpec]] = [
            _enrich_brain_nodes(scene, idx, compiled_brains[idx], shapes, docks)
            for idx in range(n_cast)
        ]

        # Step 5: Compute pre-allocated max_instances per cast type for React Split/Swap outputs.
        # Sum across repeated outputs & converging reactions via fixed-point iteration until stable.
        base_inst = [
            0 if getattr(item, "is_derived_product", False) else max(0, int(item.count))
            for item in cast_items
        ]
        max_inst = list(base_inst)
        max_fanout = 1
        for brain in hydrated_brains:
            if brain is None:
                continue
            for node in brain.nodes.values():
                if node.kind == NODE_REACT and node.react is not None:
                    max_fanout = max(max_fanout, len(node.react.output_types))
        pool_cap = max(256, sum(base_inst) * max_fanout * 4)

        max_iters = max(n_cast + 2, 10)
        for _ in range(max_iters):
            extra = [0] * n_cast
            for brain in hydrated_brains:
                if brain is None:
                    continue
                for node in brain.nodes.values():
                    if node.kind != NODE_REACT or node.react is None:
                        continue
                    react = node.react
                    in_counts: Dict[int, int] = {}
                    for t in react.input_types:
                        if 0 <= t < n_cast:
                            in_counts[t] = in_counts.get(t, 0) + 1
                    if not in_counts:
                        potential = 0
                    else:
                        potential = min(max_inst[t] // cnt for t, cnt in in_counts.items())
                    if potential <= 0:
                        continue
                    for out_t in react.output_types:
                        if 0 <= out_t < n_cast:
                            extra[out_t] += potential
            changed = False
            for t in range(n_cast):
                new_val = min(pool_cap, max(max_inst[t], base_inst[t] + extra[t]))
                if new_val != max_inst[t]:
                    max_inst[t] = new_val
                    changed = True
            if not changed:
                break

        # Step 6: Assemble CastSpecs and SimConfig.
        cast_specs: List[CastSpec] = []
        shape_warnings: List[str] = []
        for idx, item in enumerate(cast_items):
            shape = shapes[idx]
            shape_warnings.extend(getattr(shape, "warnings", ()))
            is_derived = bool(getattr(item, "is_derived_product", False))
            src_type = cast_index_map.get(int(item.source_cast_uid), -1) if is_derived else -1
            cast_specs.append(
                CastSpec(
                    name=item.name,
                    puppet_id=shape.puppet_id,
                    count=0 if is_derived else int(item.count),
                    max_instances=int(max_inst[idx]),
                    pose_uids=tuple(shape.pose_uids),
                    beads_per_pose=tuple(shape.beads_per_pose),
                    bead_radius_nm=float(shape.bead_radius_nm),
                    hydro_radius_nm=float(shape.hydro_radius_nm),
                    mobility=float(item.mobility),
                    tumbling=float(item.tumbling),
                    brain=hydrated_brains[idx],
                    is_derived_product=is_derived,
                    source_type=src_type,
                    source_member_indices=tuple(shape.source_member_indices),
                    cast_uid=int(item.uid),
                    bead_member_index=shape.bead_member_index,
                    member_local_beads=shape.member_local_beads,
                    member_pose_loc_nm=tuple(shape.member_pose_loc_nm),
                    member_pose_quat_wxyz=tuple(shape.member_pose_quat_wxyz),
                )
            )

        box_loc, box_rot, box_size_nm = _box_world_rigid(scene)
        box_spec = BoxSpec(size_nm=box_size_nm, wall_mode=s.wall_mode or WALL_BOUNCE)

        config = SimConfig(
            cast=tuple(cast_specs),
            box=box_spec,
            docks=docks,
            frames=int(s.frames),
            ns_per_frame=float(s.ns_per_frame),
            seed=int(s.seed),
            skip_idle_wait=bool(s.skip_idle_wait),
        )
        meta = {
            "shapes": shapes,
            "cast_items": cast_items,
            "cast_uids": [int(c.uid) for c in cast_items],
            "frozen_datablocks": all_frozen_datablocks,
            "box_loc": box_loc,
            "box_rot": box_rot,
            "box_size_nm": box_size_nm,
            "frame_start": int(s.frame_start),
            "warnings": shape_warnings,
        }
        return config, meta
    except Exception:
        geometry.release_frozen_datablocks(all_frozen_datablocks)
        raise


# ---------------------------------------------------------------------------
# Blender 5.0+ Slotted Action bulk keyframing helpers
# ---------------------------------------------------------------------------

def _interp_enum_value(fcurve, name: str, fallback: int) -> int:
    try:
        if len(fcurve.keyframe_points) > 0:
            items = fcurve.keyframe_points[0].bl_rna.properties["interpolation"].enum_items
            item = items.get(name)
            if item is not None:
                return int(item.value)
    except Exception:
        pass
    return fallback


def _ensure_fcurve(action, obj, data_path: str, index: int = -1):
    """Ensure a Blender 5.0+ slotted F-Curve for ``obj`` on ``action``."""
    if obj.animation_data is None:
        obj.animation_data_create()
    if obj.animation_data.action != action:
        obj.animation_data.action = action

    if index >= 0:
        return action.fcurve_ensure_for_datablock(obj, data_path, index=index)
    return action.fcurve_ensure_for_datablock(obj, data_path)


def _write_fcurve_bulk(
    action,
    obj,
    data_path: str,
    frames: np.ndarray,
    values: np.ndarray,
    index: int = -1,
    interpolation: str = "LINEAR",
    constant_indices: Optional[Sequence[int]] = None,
) -> None:
    """Bulk-write ``(frames, values)`` into a slotted Action F-Curve using ``foreach_set``."""
    n = len(frames)
    if n == 0:
        return
    fc = _ensure_fcurve(action, obj, data_path, index=index)
    if len(fc.keyframe_points) > 0:
        fc.keyframe_points.clear()
    fc.keyframe_points.add(n)

    co = np.empty(n * 2, dtype=np.float64)
    co[0::2] = frames
    co[1::2] = values
    fc.keyframe_points.foreach_set("co", co)

    fallback = 0 if interpolation == "CONSTANT" else (1 if interpolation == "LINEAR" else 2)
    interp_code = _interp_enum_value(fc, interpolation, fallback)
    interp_list = [interp_code] * n
    if constant_indices:
        const_code = _interp_enum_value(fc, "CONSTANT", 0)
        for ci in constant_indices:
            if 0 <= int(ci) < n:
                interp_list[int(ci)] = const_code
    fc.keyframe_points.foreach_set("interpolation", interp_list)
    fc.update()


def _hemisphere_continuous(quats: np.ndarray) -> np.ndarray:
    """Flip consecutive quaternion signs so ``dot(q[i], q[i-1]) >= 0`` across all frames."""
    out = np.array(quats, dtype=np.float64, copy=True)
    if len(out) <= 1:
        return out
    for i in range(1, len(out)):
        if float(np.dot(out[i], out[i - 1])) < 0.0:
            out[i] = -out[i]
    return out


def _quat_mul_batch(q_left: Quaternion, quats_wxyz: np.ndarray) -> np.ndarray:
    """Left-multiply ``(F, 4)`` wxyz quaternions by constant ``q_left`` (pure NumPy)."""
    w1, x1, y1, z1 = float(q_left.w), float(q_left.x), float(q_left.y), float(q_left.z)
    w2 = quats_wxyz[:, 0]
    x2 = quats_wxyz[:, 1]
    y2 = quats_wxyz[:, 2]
    z2 = quats_wxyz[:, 3]
    out = np.empty_like(quats_wxyz, dtype=np.float64)
    out[:, 0] = w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2
    out[:, 1] = w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2
    out[:, 2] = w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2
    out[:, 3] = w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2
    norms = np.linalg.norm(out, axis=1, keepdims=True)
    norms = np.where(norms > 1e-12, norms, 1.0)
    return out / norms


def _slerp_transform(
    tf_a: Tuple[Tuple[float, float, float], Tuple[float, float, float, float], Tuple[float, float, float]],
    tf_b: Tuple[Tuple[float, float, float], Tuple[float, float, float, float], Tuple[float, float, float]],
    u: float,
) -> Tuple[Tuple[float, float, float], Tuple[float, float, float, float], Tuple[float, float, float]]:
    if u <= 0.0:
        return tf_a
    if u >= 1.0:
        return tf_b
    la, qa, sa = tf_a
    lb, qb, sb = tf_b
    loc = (
        la[0] + (lb[0] - la[0]) * u,
        la[1] + (lb[1] - la[1]) * u,
        la[2] + (lb[2] - la[2]) * u,
    )
    q = Quaternion(qa).slerp(Quaternion(qb), u).normalized()
    quat = (float(q.w), float(q.x), float(q.y), float(q.z))
    scale = (
        sa[0] + (sb[0] - sa[0]) * u,
        sa[1] + (sb[1] - sa[1]) * u,
        sa[2] + (sb[2] - sa[2]) * u,
    )
    return loc, quat, scale


def _sparse_pose_key_indices(
    pose_idx_col: np.ndarray,
    blend_from_col: np.ndarray,
    blend_u_col: np.ndarray,
) -> List[int]:
    """Return frame indices where articulated member pose holds/blends need keyframes."""
    n_frames = len(pose_idx_col)
    if n_frames == 0:
        return []
    keys = [0]
    for f in range(1, n_frames):
        blending_now = int(blend_from_col[f]) >= 0 and 0.0 < float(blend_u_col[f]) < 1.0
        blending_prev = int(blend_from_col[f - 1]) >= 0 and 0.0 < float(blend_u_col[f - 1]) < 1.0
        pose_changed = int(pose_idx_col[f]) != int(pose_idx_col[f - 1])
        if blending_now or blending_prev or pose_changed:
            if keys[-1] != f - 1:
                keys.append(f - 1)
            keys.append(f)
    if keys[-1] != n_frames - 1:
        keys.append(n_frames - 1)
    return keys


def _member_has_motion(shape: geometry.PuppetShape, member_idx: int) -> bool:
    """True if ``member_idx`` varies across poses in ``shape``."""
    if len(shape.pose_member_transforms) <= 1:
        return False
    ref_l, ref_q, ref_s = shape.pose_member_transforms[0][member_idx]
    for p_idx in range(1, len(shape.pose_member_transforms)):
        l, q, s = shape.pose_member_transforms[p_idx][member_idx]
        if any(abs(a - b) > 1e-5 for a, b in zip(ref_l, l)):
            return True
        if any(abs(a - b) > 1e-5 for a, b in zip(ref_s, s)):
            return True
        dot = abs(ref_q[0] * q[0] + ref_q[1] * q[1] + ref_q[2] * q[2] + ref_q[3] * q[3])
        if dot < 1.0 - 1e-6:
            return True
    return False


def _is_identity_matrix(mat: Matrix, tol: float = 1e-5) -> bool:
    ident = Matrix.Identity(4)
    for r in range(4):
        for c in range(4):
            if abs(mat[r][c] - ident[r][c]) > tol:
                return False
    return True


def _apply_object_material_slots(obj, slots: Sequence[Tuple[int, object]]) -> None:
    for slot_idx, mat in slots:
        orig_mat = geometry.resolve_original_material(mat)
        if hasattr(obj.data, "materials"):
            while len(obj.data.materials) <= slot_idx:
                obj.data.materials.append(None)
        if 0 <= slot_idx < len(obj.material_slots):
            obj.material_slots[slot_idx].link = "OBJECT"
            obj.material_slots[slot_idx].material = orig_mat


def _tag_sim_object(obj, cast_uid: int, inst_idx: int, scene_name: str) -> None:
    obj[SIM_TAG] = True
    obj[GENERATED_TAG] = True
    obj[CAST_UID_TAG] = int(cast_uid)
    obj[INSTANCE_IDX_TAG] = int(inst_idx)
    obj[SCENE_NAME_TAG] = str(scene_name)


def _can_shape_key_member(member: geometry.MemberSnapshot) -> bool:
    """True when every pose of ``member`` has matching Mesh piece counts and vertex counts."""
    if not member.deforms_across_poses or len(member.pose_pieces) < 2:
        return False
    p0 = member.pose_pieces[0]
    if not p0:
        return False
    for p_list in member.pose_pieces[1:]:
        if len(p_list) != len(p0):
            return False
    for k, piece0 in enumerate(p0):
        if piece0.is_pointcloud or not isinstance(piece0.data, bpy.types.Mesh):
            return False
        n_verts = len(piece0.data.vertices)
        if n_verts == 0:
            return False
        for p_list in member.pose_pieces[1:]:
            pk = p_list[k]
            if pk.is_pointcloud or not isinstance(pk.data, bpy.types.Mesh):
                return False
            if len(pk.data.vertices) != n_verts:
                return False
    return True


def _instance_visited_poses(
    pose_col: np.ndarray,
    bfrom_col: np.ndarray,
    bu_col: np.ndarray,
    n_poses: int,
) -> set:
    """Set of pose indices visited (or blended from) by one simulated instance."""
    visited = set()
    if len(pose_col) == 0 or n_poses <= 0:
        return visited
    for p in np.unique(pose_col):
        visited.add(int(np.clip(int(p), 0, n_poses - 1)))
    active_blend = (bfrom_col >= 0) & (bu_col < 1.0 - 1e-9)
    if np.any(active_blend):
        for p in np.unique(bfrom_col[active_blend]):
            pi = int(p)
            if 0 <= pi < n_poses:
                visited.add(pi)
    return visited


def _populate_piece_shape_keys(
    piece_obj,
    pose_pieces_for_slot: Sequence[geometry.FrozenPiece],
) -> object:
    """Attach Basis + per-pose Relative Shape Keys onto ``piece_obj``'s private mesh."""
    piece0 = pose_pieces_for_slot[0]
    mesh0 = piece_obj.data
    n_verts = len(mesh0.vertices)
    inv0 = piece0.local_in_member.inverted()

    piece_obj.shape_key_add(name="Basis", from_mix=False)
    sk_data = mesh0.shape_keys
    sk_data.use_relative = True
    sk_data[geometry.FROZEN_TAG] = True

    buf = np.empty(n_verts * 3, dtype=np.float32)
    for p_idx in range(1, len(pose_pieces_for_slot)):
        piece_p = pose_pieces_for_slot[p_idx]
        kb = piece_obj.shape_key_add(name=f"PB_Pose_{p_idx}", from_mix=False)
        piece_p.data.vertices.foreach_get("co", buf)
        if not _is_identity_matrix(inv0 @ piece_p.local_in_member):
            delta_m = np.array(inv0 @ piece_p.local_in_member, dtype=np.float64)
            pts = buf.reshape(-1, 3).astype(np.float64)
            pts_t = pts @ delta_m[:3, :3].T + delta_m[:3, 3]
            kb.data.foreach_set("co", pts_t.astype(np.float32).ravel())
        else:
            kb.data.foreach_set("co", buf)
        kb.value = 0.0
    return sk_data


def _spawn_instance_hierarchy(
    collection,
    shape: geometry.PuppetShape,
    root_name: str,
    cast_uid: int,
    inst_idx: int,
    scene_name: str = "",
    inst_pose_set: Optional[set] = None,
    initial_pose_idx: int = 0,
    extra_frozen_dbs: Optional[List[object]] = None,
    color_bindings=None,
) -> Tuple[object, List[object], List[object], List[Tuple[object, str]], List[tuple]]:
    """Create unscaled root Empty + articulated member children sharing frozen datablocks.

    For members with per-pose deformation (e.g. spline-bent DNA/RNA poses), instances
    that visit multiple poses receive either:
    - per-instance Shape Keys (smooth morphing for matching-topology meshes), or
    - per-pose child swap objects (for variable-topology styles such as Surface or Spheres).
    Instances that hold a single pose share that pose's frozen datablock with zero overhead.

    Returns ``(root_obj, member_anim_objs, visibility_objs, child_renames, deform_bindings)``.
    ``visibility_objs`` excludes empty-member pivots (from user-hidden members) and
    swap-variant children (whose pose+active visibility is keyed separately).
    """
    root = bpy.data.objects.new(root_name, None)
    root.empty_display_type = "PLAIN_AXES"
    root.empty_display_size = 0.05
    root.rotation_mode = "QUATERNION"
    root.scale = (1.0, 1.0, 1.0)
    _tag_sim_object(root, cast_uid, inst_idx, scene_name)
    collection.objects.link(root)

    member_anim_objs: List[object] = []
    visibility_objs: List[object] = [root]
    child_renames: List[Tuple[object, str]] = []
    deform_bindings: List[tuple] = []

    def setup_piece(obj, piece):
        _apply_object_material_slots(obj, piece.object_material_slots)
        if color_bindings is not None:
            color_bindings.append((obj, piece.source_name))

    n_poses = len(shape.pose_member_transforms)
    init_p = int(np.clip(initial_pose_idx, 0, max(0, n_poses - 1)))

    for m_idx, member in enumerate(shape.members):
        loc0, quat0, scale0 = shape.pose_member_transforms[init_p][m_idx]

        # Decide whether this instance needs dynamic per-pose geometry deformation.
        deforms_here = (
            member.deforms_across_poses
            and len(member.pose_pieces) > 1
            and (inst_pose_set is None or len(inst_pose_set) > 1)
        )

        # Single-pose optimization for deforming members: share that pose's frozen pieces.
        if member.deforms_across_poses and not deforms_here and member.pose_pieces:
            p_only = next(iter(inst_pose_set)) if inst_pose_set else init_p
            p_only = int(np.clip(p_only, 0, len(member.pose_pieces) - 1))
            active_pieces = member.pose_pieces[p_only]
        else:
            active_pieces = member.pieces

        if deforms_here and _can_shape_key_member(member):
            p0_pieces = member.pose_pieces[0]
            single_direct = (
                len(p0_pieces) == 1
                and _is_identity_matrix(p0_pieces[0].local_in_member)
            )
            if single_direct:
                piece0 = p0_pieces[0]
                inst_mesh = piece0.data.copy()
                inst_mesh.name = f".PB_SimSK_{uuid.uuid4().hex[:6]}"
                inst_mesh[geometry.FROZEN_TAG] = True
                if extra_frozen_dbs is not None:
                    extra_frozen_dbs.append(inst_mesh)
                suffix = f"_m{m_idx}"
                m_obj = bpy.data.objects.new(f"{root_name}{suffix}", inst_mesh)
                m_obj.parent = root
                m_obj.rotation_mode = "QUATERNION"
                m_obj.location = loc0
                m_obj.rotation_quaternion = quat0
                m_obj.scale = scale0
                _tag_sim_object(m_obj, cast_uid, inst_idx, scene_name)
                setup_piece(m_obj, piece0)
                collection.objects.link(m_obj)
                sk_data = _populate_piece_shape_keys(
                    m_obj, [pl[0] for pl in member.pose_pieces]
                )
                deform_bindings.append((m_idx, "SHAPE_KEY", sk_data, len(member.pose_pieces), m_obj))
                member_anim_objs.append(m_obj)
                visibility_objs.append(m_obj)
                child_renames.append((m_obj, suffix))
            else:
                suffix = f"_m{m_idx}"
                pivot = bpy.data.objects.new(f"{root_name}{suffix}", None)
                pivot.empty_display_type = "PLAIN_AXES"
                pivot.empty_display_size = 0.02
                pivot.parent = root
                pivot.rotation_mode = "QUATERNION"
                pivot.location = loc0
                pivot.rotation_quaternion = quat0
                pivot.scale = scale0
                _tag_sim_object(pivot, cast_uid, inst_idx, scene_name)
                collection.objects.link(pivot)
                member_anim_objs.append(pivot)
                visibility_objs.append(pivot)
                child_renames.append((pivot, suffix))

                for k, piece0 in enumerate(p0_pieces):
                    inst_mesh = piece0.data.copy()
                    inst_mesh.name = f".PB_SimSK_{uuid.uuid4().hex[:6]}"
                    inst_mesh[geometry.FROZEN_TAG] = True
                    if extra_frozen_dbs is not None:
                        extra_frozen_dbs.append(inst_mesh)
                    p_suffix = f"_m{m_idx}_p{k}"
                    p_obj = bpy.data.objects.new(f"{root_name}{p_suffix}", inst_mesh)
                    p_obj.parent = pivot
                    p_obj.matrix_basis = piece0.local_in_member.copy()
                    _tag_sim_object(p_obj, cast_uid, inst_idx, scene_name)
                    setup_piece(p_obj, piece0)
                    if getattr(piece0, "hide_render", False):
                        p_obj.hide_render = True
                        p_obj["pb_sim_authored_hide_render"] = True
                    collection.objects.link(p_obj)
                    sk_data = _populate_piece_shape_keys(
                        p_obj, [pl[k] for pl in member.pose_pieces]
                    )
                    deform_bindings.append((m_idx, "SHAPE_KEY", sk_data, len(member.pose_pieces), p_obj))
                    visibility_objs.append(p_obj)
                    child_renames.append((p_obj, p_suffix))
            continue

        if deforms_here:
            # Variable-topology / PointCloud fallback: one child variant per pose.
            suffix = f"_m{m_idx}"
            pivot = bpy.data.objects.new(f"{root_name}{suffix}", None)
            pivot.empty_display_type = "PLAIN_AXES"
            pivot.empty_display_size = 0.02
            pivot.parent = root
            pivot.rotation_mode = "QUATERNION"
            pivot.location = loc0
            pivot.rotation_quaternion = quat0
            pivot.scale = scale0
            _tag_sim_object(pivot, cast_uid, inst_idx, scene_name)
            collection.objects.link(pivot)
            member_anim_objs.append(pivot)
            visibility_objs.append(pivot)
            child_renames.append((pivot, suffix))

            variant_objs_by_pose: List[List[object]] = []
            for p_idx, p_list in enumerate(member.pose_pieces):
                v_objs: List[object] = []
                for k, piece in enumerate(p_list):
                    p_suffix = f"_m{m_idx}_s{p_idx}_p{k}"
                    p_obj = bpy.data.objects.new(f"{root_name}{p_suffix}", piece.data)
                    p_obj.parent = pivot
                    p_obj.matrix_basis = piece.local_in_member.copy()
                    _tag_sim_object(p_obj, cast_uid, inst_idx, scene_name)
                    setup_piece(p_obj, piece)
                    if getattr(piece, "hide_render", False):
                        p_obj.hide_render = True
                        p_obj["pb_sim_authored_hide_render"] = True
                    collection.objects.link(p_obj)
                    v_objs.append(p_obj)
                    child_renames.append((p_obj, p_suffix))
                variant_objs_by_pose.append(v_objs)
            deform_bindings.append((m_idx, "SWAP_OBJECTS", variant_objs_by_pose))
            continue

        has_pieces = len(active_pieces) > 0
        single_direct = (
            len(active_pieces) == 1
            and _is_identity_matrix(active_pieces[0].local_in_member)
        )
        if single_direct:
            piece = active_pieces[0]
            suffix = f"_m{m_idx}"
            m_obj = bpy.data.objects.new(f"{root_name}{suffix}", piece.data)
            m_obj.parent = root
            m_obj.rotation_mode = "QUATERNION"
            m_obj.location = loc0
            m_obj.rotation_quaternion = quat0
            m_obj.scale = scale0
            _tag_sim_object(m_obj, cast_uid, inst_idx, scene_name)
            setup_piece(m_obj, piece)
            collection.objects.link(m_obj)
            member_anim_objs.append(m_obj)
            visibility_objs.append(m_obj)
            child_renames.append((m_obj, suffix))
        else:
            suffix = f"_m{m_idx}"
            pivot = bpy.data.objects.new(f"{root_name}{suffix}", None)
            pivot.empty_display_type = "PLAIN_AXES"
            pivot.empty_display_size = 0.02
            pivot.parent = root
            pivot.rotation_mode = "QUATERNION"
            pivot.location = loc0
            pivot.rotation_quaternion = quat0
            pivot.scale = scale0
            _tag_sim_object(pivot, cast_uid, inst_idx, scene_name)
            if not has_pieces:
                pivot.hide_viewport = True
                pivot.hide_render = True
            collection.objects.link(pivot)
            member_anim_objs.append(pivot)
            if has_pieces:
                visibility_objs.append(pivot)
            child_renames.append((pivot, suffix))

            for p_idx, piece in enumerate(active_pieces):
                p_suffix = f"_m{m_idx}_p{p_idx}"
                p_obj = bpy.data.objects.new(f"{root_name}{p_suffix}", piece.data)
                p_obj.parent = pivot
                p_obj.matrix_basis = piece.local_in_member.copy()
                _tag_sim_object(p_obj, cast_uid, inst_idx, scene_name)
                setup_piece(p_obj, piece)
                if getattr(piece, "hide_render", False):
                    p_obj.hide_render = True
                    p_obj["pb_sim_authored_hide_render"] = True
                collection.objects.link(p_obj)
                visibility_objs.append(p_obj)
                child_renames.append((p_obj, p_suffix))

    return root, member_anim_objs, visibility_objs, child_renames, deform_bindings


def _write_visibility_keys(
    action,
    objects: Sequence[object],
    active_col: np.ndarray,
    frame_start: int,
) -> None:
    """Write CONSTANT-interpolated ``hide_viewport`` and ``hide_render`` keys on each object."""
    n_frames = len(active_col)
    if n_frames == 0:
        return
    if bool(np.all(active_col)):
        return

    # Find initial frame + every frame where active flips.
    key_indices = [0]
    for f in range(1, n_frames):
        if bool(active_col[f]) != bool(active_col[f - 1]):
            key_indices.append(f)

    frames_arr = np.array([frame_start + i for i in key_indices], dtype=np.float64)
    hidden_vals = np.array([0.0 if bool(active_col[i]) else 1.0 for i in key_indices], dtype=np.float64)

    for obj in objects:
        _write_fcurve_bulk(action, obj, "hide_viewport", frames_arr, hidden_vals, interpolation="CONSTANT")
        initial_hide = bool(hidden_vals[0] > 0.5)
        obj.hide_viewport = initial_hide
        if obj.get("pb_sim_authored_hide_render"):
            obj.hide_render = True
        else:
            _write_fcurve_bulk(action, obj, "hide_render", frames_arr, hidden_vals, interpolation="CONSTANT")
            obj.hide_render = initial_hide


# ---------------------------------------------------------------------------
# Originals hide / restore & ownership-safe managed cleanup
# ---------------------------------------------------------------------------

def _collect_cast_template_objects(context) -> List[object]:
    """Return every template object (controllers + members + ligands) belonging to cast puppets."""
    from . import props

    scene = context.scene
    s = props.settings(scene)
    objs = []
    seen = set()

    def _add(o):
        if o is not None and o.name not in seen and o.name in scene.objects:
            seen.add(o.name)
            objs.append(o)

    for item in s.cast:
        if getattr(item, "is_derived_product", False):
            continue
        ctrl = geometry.find_puppet_controller(scene, item.puppet_id)
        _add(ctrl)
        members, _o2m, owners = geometry.resolve_puppet_drawables(context, item.puppet_id)
        for m in members:
            _add(m)
            if m.get("pb_is_nucleic_acid", False):
                try:
                    from ..dna_builder import bender
                    _add(bender.get_bend_curve(m))
                    for bn in bender.get_bend_nodes(m):
                        _add(bn)
                except Exception:
                    pass
        for o in owners:
            _add(o)
    return objs


def _resolve_record_view_layer(scene, rec: dict, fallback_view_layer=None):
    vl_name = rec.get("view_layer", "") if isinstance(rec, dict) else ""
    if vl_name:
        vl = scene.view_layers.get(vl_name)
        if vl is not None:
            return vl
    if fallback_view_layer is not None:
        return fallback_view_layer
    ctx_vl = getattr(bpy.context, "view_layer", None)
    ctx_scene = getattr(bpy.context, "scene", None)
    if ctx_vl is not None and ctx_scene == scene:
        return ctx_vl
    return scene.view_layers[0] if len(scene.view_layers) > 0 else None


def _restore_single_original_record(scene, rec: dict, fallback_view_layer=None) -> None:
    name = rec.get("name", "")
    obj = bpy.data.objects.get(name) if name else None
    if obj is None:
        return
    vl = _resolve_record_view_layer(scene, rec, fallback_view_layer=fallback_view_layer)
    obj.hide_viewport = bool(rec.get("hide_viewport", False))
    obj.hide_render = bool(rec.get("hide_render", False))
    if vl is not None and obj.name in vl.objects:
        obj.hide_set(bool(rec.get("hide_get", False)), view_layer=vl)


def _hide_originals(context) -> None:
    from . import props

    scene = context.scene
    s = props.settings(scene)
    if not s.hide_originals:
        return

    # Load previously recorded baseline visibility so rebakes preserve original states.
    records: Dict[str, dict] = {}
    if s.hidden_originals_json:
        try:
            for rec in json.loads(s.hidden_originals_json):
                if isinstance(rec, dict) and rec.get("name"):
                    records[str(rec["name"])] = rec
        except (ValueError, TypeError, KeyError):
            records = {}

    view_layer = context.view_layer
    current_objs = _collect_cast_template_objects(context)
    current_names = {o.name for o in current_objs}

    # Restore templates belonging to cast members that were removed since the last bake.
    for old_name in list(records.keys()):
        if old_name not in current_names:
            _restore_single_original_record(scene, records.pop(old_name), fallback_view_layer=view_layer)

    for obj in current_objs:
        in_vl = view_layer is not None and obj.name in view_layer.objects
        if obj.name not in records:
            records[obj.name] = {
                "name": obj.name,
                "view_layer": view_layer.name if view_layer is not None else "",
                "hide_viewport": bool(obj.hide_viewport),
                "hide_render": bool(obj.hide_render),
                "hide_get": bool(obj.hide_get(view_layer=view_layer)) if in_vl else False,
            }
        obj.hide_render = True
        if in_vl:
            obj.hide_set(True, view_layer=view_layer)

    s.hidden_originals_json = json.dumps(list(records.values()))


def restore_hidden_originals(scene, view_layer=None) -> None:
    """Restore original template visibility previously hidden by ``simulate()``."""
    from . import props

    s = props.settings(scene)
    if not s.hidden_originals_json:
        return
    try:
        records = json.loads(s.hidden_originals_json)
    except (ValueError, TypeError):
        s.hidden_originals_json = ""
        return

    for rec in records:
        if isinstance(rec, dict):
            _restore_single_original_record(scene, rec, fallback_view_layer=view_layer)

    s.hidden_originals_json = ""


def _is_owned_sim_collection(scene, coll) -> bool:
    if coll is None:
        return False
    tagged = bool(coll.get(GENERATED_TAG) or coll.get(SIM_TAG) or coll.get(PREVIEW_TAG))
    if not tagged:
        return False
    owner_scene = coll.get(SCENE_NAME_TAG, "")
    return (not owner_scene) or (owner_scene == scene.name)


def _is_owned_sim_object(scene, obj, *, preview_only: bool = False) -> bool:
    if obj is None:
        return False
    if preview_only:
        tagged = bool(obj.get(PREVIEW_TAG))
    else:
        tagged = bool(obj.get(GENERATED_TAG) or obj.get(SIM_TAG) or obj.get(PREVIEW_TAG))
    if not tagged:
        return False
    owner_scene = obj.get(SCENE_NAME_TAG, "")
    return (not owner_scene) or (owner_scene == scene.name)


def _unlink_object_from_scene_tree(coll, obj) -> None:
    """Unlink ``obj`` from ``coll`` and any nested child collections inside ``coll``."""
    if obj.name in coll.objects:
        try:
            coll.objects.unlink(obj)
        except RuntimeError:
            pass
    for ch in list(coll.children):
        _unlink_object_from_scene_tree(ch, obj)


def _find_layer_collection(layer_coll, target_coll):
    if layer_coll is None or target_coll is None:
        return None
    if layer_coll.collection == target_coll:
        return layer_coll
    for child in layer_coll.children:
        found = _find_layer_collection(child, target_coll)
        if found is not None:
            return found
    return None


def _snapshot_collection_visibility(scene, root_coll) -> Tuple[Dict[str, bool], bool, Dict[Tuple[str, int], bool], Dict[int, bool]]:
    """Capture master & per-cast-uid viewport/render visibility across view layers."""
    master_vp: Dict[str, bool] = {}
    master_render = bool(root_coll.hide_render) if root_coll is not None else False
    type_vp: Dict[Tuple[str, int], bool] = {}
    type_render: Dict[int, bool] = {}
    if root_coll is None:
        return master_vp, master_render, type_vp, type_render

    for vl in scene.view_layers:
        lc = _find_layer_collection(vl.layer_collection, root_coll)
        if lc is not None:
            master_vp[vl.name] = bool(lc.hide_viewport)

    for ch in root_coll.children:
        if CAST_UID_TAG not in ch:
            continue
        c_uid = int(ch[CAST_UID_TAG])
        type_render[c_uid] = bool(ch.hide_render)
        for vl in scene.view_layers:
            lc = _find_layer_collection(vl.layer_collection, ch)
            if lc is not None:
                type_vp[(vl.name, c_uid)] = bool(lc.hide_viewport)

    return master_vp, master_render, type_vp, type_render


def _apply_collection_visibility(
    scene,
    root_coll,
    type_colls_by_uid: Dict[int, object],
    master_vp: Dict[str, bool],
    master_render: bool,
    type_vp: Dict[Tuple[str, int], bool],
    type_render: Dict[int, bool],
) -> None:
    """Restore preserved master & per-cast-uid viewport/render visibility after rebake."""
    if root_coll is None:
        return
    root_coll.hide_render = bool(master_render)
    for vl in scene.view_layers:
        if vl.name in master_vp:
            lc = _find_layer_collection(vl.layer_collection, root_coll)
            if lc is not None:
                lc.hide_viewport = bool(master_vp[vl.name])

    for c_uid, ch in type_colls_by_uid.items():
        if c_uid in type_render:
            ch.hide_render = bool(type_render[c_uid])
        for vl in scene.view_layers:
            key = (vl.name, c_uid)
            if key in type_vp:
                lc = _find_layer_collection(vl.layer_collection, ch)
                if lc is not None:
                    lc.hide_viewport = bool(type_vp[key])


def _purge_unused_managed_datablocks(
    keep_actions: Optional[set] = None,
    keep_datablocks: Optional[set] = None,
) -> None:
    keep_actions = keep_actions or set()
    keep_datablocks = keep_datablocks or set()

    # Remove unused frozen meshes and pointclouds BEFORE actions so any action
    # referenced by a per-instance Shape Key datablock drops to 0 users cleanly.
    for mesh in list(bpy.data.meshes):
        if mesh.get(geometry.FROZEN_TAG) and mesh.name not in keep_datablocks and mesh.users == 0:
            try:
                if mesh.shape_keys is not None and mesh.shape_keys.animation_data is not None:
                    mesh.shape_keys.animation_data_clear()
                bpy.data.meshes.remove(mesh)
            except RuntimeError:
                pass

    if hasattr(bpy.data, "pointclouds"):
        for pc in list(bpy.data.pointclouds):
            if pc.get(geometry.FROZEN_TAG) and pc.name not in keep_datablocks and pc.users == 0:
                try:
                    bpy.data.pointclouds.remove(pc)
                except RuntimeError:
                    pass

    for mat in list(bpy.data.materials):
        if mat.get(colors.MATERIAL_TAG) and mat.users == 0:
            bpy.data.materials.remove(mat)

    for act in list(bpy.data.actions):
        if act.get(ACTION_TAG) and act.name not in keep_actions and act.users == 0:
            try:
                bpy.data.actions.remove(act)
            except RuntimeError:
                pass


def _remove_collection_tree(
    scene,
    coll,
    keep_actions: Optional[set] = None,
    keep_datablocks: Optional[set] = None,
) -> None:
    """Ownership-safe recursive cleanup of ``coll`` and its owned child collections.

    - Foreign (non-sim-tagged) objects or objects linked into other scenes/collections
      are ONLY unlinked from our collection — NEVER globally deleted!
    - Foreign child collections are unlinked without deleting them or their contents.
    - Only exclusively owned simulation-generated objects and collections are removed.
    """
    if coll is None:
        return

    # 1. Discover owned child collections (post-order: children before parents).
    owned_colls: List[object] = []
    visited_names: set = set()

    def _walk(c) -> None:
        if c is None or c.name in visited_names:
            return
        visited_names.add(c.name)
        for ch in list(c.children):
            if _is_owned_sim_collection(scene, ch):
                _walk(ch)
            else:
                # Foreign child collection placed inside sim collection: unlink only!
                try:
                    c.children.unlink(ch)
                except RuntimeError:
                    pass
        owned_colls.append(c)

    _walk(coll)
    owned_coll_names = {c.name for c in owned_colls}

    # 2. Unlink every object from our owned collections; mark exclusively-owned generated
    #    objects for deletion only when not linked anywhere else or in another scene.
    removable_objs: List[object] = []
    removable_seen: set = set()

    for c in owned_colls:
        # If this collection is also linked into another scene, leave its contents intact
        # and only unlink the collection tree from THIS scene below.
        shared_in_other_scene = any(
            sc != scene and c.name in {ch.name for ch in sc.collection.children_recursive}
            for sc in bpy.data.scenes
        )
        if shared_in_other_scene:
            continue
        for obj in list(c.objects):
            is_ours = _is_owned_sim_object(scene, obj)
            in_foreign_coll = any(uc.name not in owned_coll_names for uc in obj.users_collection)
            in_other_scene = any(sc != scene and obj.name in sc.objects for sc in bpy.data.scenes)
            try:
                c.objects.unlink(obj)
            except RuntimeError:
                pass
            if is_ours and not in_foreign_coll and not in_other_scene and obj.name not in removable_seen:
                removable_seen.add(obj.name)
                removable_objs.append(obj)

    # 3. Remove exclusively owned generated objects now that they are unlinked.
    for obj in removable_objs:
        try:
            if len(obj.users_collection) == 0:
                bpy.data.objects.remove(obj, do_unlink=True)
        except (ReferenceError, RuntimeError):
            pass

    # 4a. Unlink all owned child collections while all collection references are live.
    for parent_c in owned_colls:
        for ch in list(parent_c.children):
            if ch.name in owned_coll_names:
                try:
                    parent_c.children.unlink(ch)
                except RuntimeError:
                    pass
    if coll.name in scene.collection.children:
        try:
            scene.collection.children.unlink(coll)
        except RuntimeError:
            pass

    # 4b. Remove unreferenced owned collections bottom-up.
    for c in owned_colls:
        try:
            if c.users == 0:
                bpy.data.collections.remove(c)
        except (ReferenceError, RuntimeError):
            pass

    _purge_unused_managed_datablocks(keep_actions=keep_actions, keep_datablocks=keep_datablocks)


def clear_preview(scene) -> None:
    """Remove only the lightweight Frame-1 placement preview collection."""
    from . import props

    s = props.settings(scene)
    coll = s.preview_collection
    s.preview_collection = None
    if coll is not None:
        _remove_collection_tree(scene, coll)
    for obj in list(scene.objects):
        if _is_owned_sim_object(scene, obj, preview_only=True):
            in_other_scene = any(sc != scene and obj.name in sc.objects for sc in bpy.data.scenes)
            _unlink_object_from_scene_tree(scene.collection, obj)
            if not in_other_scene and len(obj.users_collection) == 0:
                try:
                    bpy.data.objects.remove(obj, do_unlink=True)
                except (ReferenceError, RuntimeError):
                    pass


def clear(scene) -> None:
    """Remove managed simulation copies, actions, and frozen datablocks; restore originals."""
    from . import props

    s = props.settings(scene)
    clear_preview(scene)
    cache.invalidate_memory_cache(scene.name)

    coll = s.output_collection
    s.output_collection = None
    if coll is not None:
        _remove_collection_tree(scene, coll)

    # Ownership-safe orphan sweep for any generated sim objects left in this scene.
    for obj in list(scene.objects):
        if not _is_owned_sim_object(scene, obj):
            continue
        in_other_scene = any(sc != scene and obj.name in sc.objects for sc in bpy.data.scenes)
        # Only unlink from scene's collections; never delete if linked in another scene or foreign collection.
        foreign_colls = [
            uc for uc in obj.users_collection
            if not _is_owned_sim_collection(scene, uc) and uc != scene.collection
        ]
        if in_other_scene or foreign_colls:
            for uc in list(obj.users_collection):
                if _is_owned_sim_collection(scene, uc) or uc == scene.collection:
                    try:
                        uc.objects.unlink(obj)
                    except RuntimeError:
                        pass
            continue
        _unlink_object_from_scene_tree(scene.collection, obj)
        if len(obj.users_collection) == 0:
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except (ReferenceError, RuntimeError):
                pass

    _purge_unused_managed_datablocks()

    restore_hidden_originals(scene)
    s.signature = ""
    s.summary = ""
    s.event_log_json = ""
    s.funnel_json = ""
    s.node_timeline_json = ""
    s.warnings_json = ""
    s.active_event_index = 0
    _LAST_PLACEMENT_SIG.pop(scene.name, None)


# ---------------------------------------------------------------------------
# Scene lighting & Illustration outline refit
# ---------------------------------------------------------------------------

def _refit_lighting_to_box(context, box_loc: Vector, box_size_nm: Tuple[float, float, float]) -> None:
    """If ProteinBlender scene lighting is active, re-fit rig and Illustration outline to the box."""
    scene = context.scene
    saved = scene.get("pb_lighting_settings")
    rig = scene.get("pb_scene_lighting")
    if not saved and rig is None:
        return
    try:
        from ..core import illustration_outline, lighting

        half_ext = Vector(box_size_nm) * (0.5 * geometry.BU_PER_NM)
        radius = max(float(half_ext.length), 0.1)
        preset = saved.get("preset", "STUDIO") if saved else "STUDIO"
        brightness = float(saved.get("brightness", 1.0)) if saved else 1.0
        alignment = saved.get("alignment", "AUTO") if saved else "AUTO"
        outlines = bool(saved.get("outlines", True)) if saved else True
        outline_width = int(saved.get("outline_width", 1)) if saved else 1

        if rig is not None:
            rot = lighting.view_rotation(context, alignment)
            specs, _ambient = lighting.rig_layout(
                box_loc, radius, rot, preset=preset, brightness=brightness
            )
            for spec in specs:
                role = spec["role"]
                obj = next(
                    (o for o in rig.objects if o.get(lighting.TAG) == role and o.type == "LIGHT"),
                    None,
                )
                if obj is not None:
                    obj.location = spec["location"]
                    obj.rotation_euler = spec["rotation"]
                    obj.data.energy = spec["energy"]
                    obj.data.size = spec["size"]
            rig["center"] = list(box_loc)
            rig["radius"] = radius

        if preset == "ILLUSTRATION" and outlines:
            illustration_outline.configure(scene, True, outline_width, radius)
    except Exception as exc:
        logger.warning("Could not re-fit PB lighting to Simulation Box: %s", exc)


# ---------------------------------------------------------------------------
# Event log, funnel, and Follow Agent timeline serialization
# ---------------------------------------------------------------------------

def _format_event_text(ev: EventRecord, abs_frame: int, agent_name: str, partner_name: str) -> str:
    if ev.reason:
        return f"Frame {abs_frame}: {ev.reason}"
    if ev.kind == "BIND":
        return f"Frame {abs_frame}: {agent_name} bound {partner_name}"
    if ev.kind == "RELEASE":
        return f"Frame {abs_frame}: {agent_name} released {partner_name}"
    if ev.kind == "REACT":
        return f"Frame {abs_frame}: {agent_name} reacted ({len(ev.consumed_agents)} -> {len(ev.created_agents)})"
    if ev.kind == "NEAR_MISS":
        return (
            f"Frame {abs_frame}: {partner_name or agent_name} missed — "
            f"offset {ev.offset_nm:.2f} nm (limit {ev.limit_offset_nm:.2f}), "
            f"rot {ev.rotation_deg:.0f} deg (limit {ev.limit_rotation_deg:.0f})"
        )
    if ev.kind == "SETTLE_BLOCKED":
        return f"Frame {abs_frame}: {agent_name} settle blocked by clash with {partner_name}"
    if ev.kind == "CHANCE_FAIL":
        return f"Frame {abs_frame}: {agent_name} failed chance roll"
    if ev.kind == "POSE":
        return f"Frame {abs_frame}: {agent_name} entered pose {ev.pose_index}"
    return f"Frame {abs_frame}: {agent_name} {ev.kind}"


def _build_node_timeline(
    result: SimResult,
    instance_names: Sequence[str],
    cast_uids: Sequence[int],
    frame_start: int,
) -> Dict[str, dict]:
    """Run-length encode per-instance active node_ids in absolute scene frames."""
    timeline: Dict[str, dict] = {}
    n_frames = len(result.node_ids)
    n_inst = len(instance_names)
    for inst_idx in range(n_inst):
        c_type = int(result.agent_types[inst_idx])
        c_uid = int(cast_uids[c_type]) if 0 <= c_type < len(cast_uids) else 0
        runs = []
        last_nid = None
        for f in range(n_frames):
            row = result.node_ids[f]
            nid = row[inst_idx] if inst_idx < len(row) else ""
            if nid != last_nid:
                runs.append([int(frame_start + f), nid])
                last_nid = nid
        timeline[instance_names[inst_idx]] = {
            "cast_uid": c_uid,
            "instance_idx": int(inst_idx),
            "runs": runs,
        }
    return timeline


def _build_event_log(
    result: SimResult,
    instance_names: Sequence[str],
    cast_uids: Sequence[int],
    frame_start: int,
) -> List[dict]:
    records = []
    for ev in result.events:
        abs_frame = int(frame_start + ev.frame)
        a_name = instance_names[ev.agent] if 0 <= ev.agent < len(instance_names) else f"Agent #{ev.agent}"
        p_name = instance_names[ev.partner] if 0 <= ev.partner < len(instance_names) else ""
        c_type = int(result.agent_types[ev.agent]) if 0 <= ev.agent < len(result.agent_types) else -1
        c_uid = int(cast_uids[c_type]) if 0 <= c_type < len(cast_uids) else 0
        records.append({
            "frame": abs_frame,
            "sim_frame": int(ev.frame),
            "substep_t": float(ev.substep_t),
            "kind": ev.kind,
            "agent": int(ev.agent),
            "agent_name": a_name,
            "cast_uid": c_uid,
            "node_id": ev.node_id,
            "partner": int(ev.partner),
            "partner_name": p_name,
            "pose_index": int(ev.pose_index),
            "offset_nm": float(ev.offset_nm),
            "rotation_deg": float(ev.rotation_deg),
            "limit_offset_nm": float(ev.limit_offset_nm),
            "limit_rotation_deg": float(ev.limit_rotation_deg),
            "reason": ev.reason,
            "created_agents": list(ev.created_agents),
            "consumed_agents": list(ev.consumed_agents),
            "text": _format_event_text(ev, abs_frame, a_name, p_name),
        })
    return records


# ---------------------------------------------------------------------------
# Main simulate() entry point (atomic rebake)
# ---------------------------------------------------------------------------

def simulate(context, *, bake_keyframes: bool = False) -> SimResult:
    """Build config, run offline NumPy simulation, and store a compressed cache.

    By default zero Blender Actions or keyframes are created, keeping the Dope
    Sheet clean and ``.blend`` files compact; a ``frame_change_pre`` handler
    evaluates the cached trajectory on integer frames and subframes alike. Pass
    ``bake_keyframes=True`` (or click Bake Keyframes afterwards) to emit native
    Blender 5.0+ slotted Actions from the same cache.
    """
    from . import engine, props

    scene = context.scene
    s = props.settings(scene)

    # Never block Simulate on a stale placement preview failure; run fresh placement below.
    problems = readiness_problems(scene, include_placement_preview=False)
    if problems:
        raise ValueError("Cannot simulate:\n- " + "\n- ".join(problems))

    config, meta = build_sim_config(context)
    shapes: List[geometry.PuppetShape] = meta["shapes"]
    cast_uids: List[int] = meta["cast_uids"]
    box_loc: Vector = meta["box_loc"]
    box_rot: Quaternion = meta["box_rot"]
    box_size_nm: Tuple[float, float, float] = meta["box_size_nm"]
    frame_start: int = meta["frame_start"]

    # Run deterministic offline engine BEFORE mutating any scene collections or state.
    try:
        result: SimResult = engine.Simulation(config).run()
    except Exception:
        geometry.release_frozen_datablocks(meta["frozen_datablocks"])
        raise

    # Snapshot previous per-type eye visibility so rebakes preserve DP1 outliner toggles.
    old_coll = s.output_collection
    prev_master_vp, prev_master_render, prev_type_vp, prev_type_render = (
        _snapshot_collection_visibility(scene, old_coll)
    )

    stage_tok = uuid.uuid4().hex[:6]

    # Phase 1: Stage new collections, hierarchies, trajectory cache, AND ALL metadata
    # BEFORE touching old_coll, s.output_collection, originals, timeline, or lighting!
    new_coll = bpy.data.collections.new(f"__pb_stage_{stage_tok}_{COLLECTION_NAME}")
    new_coll[SIM_TAG] = True
    new_coll[GENERATED_TAG] = True
    new_coll[SCENE_NAME_TAG] = scene.name
    scene.collection.children.link(new_coll)

    type_colls: Dict[int, object] = {}
    type_colls_by_uid: Dict[int, object] = {}
    staged_type_coll_names: List[Tuple[object, str]] = []
    staged_roots: List[Tuple[object, str, List[Tuple[object, str]]]] = []
    committed = False

    try:
        n_frames, n_inst, _ = result.position_nm.shape
        rot_mat_np = np.array(box_rot.to_matrix(), dtype=np.float64)
        box_loc_np = np.array(box_loc, dtype=np.float64)
        box_half_arr = np.asarray(box_size_nm, dtype=np.float64) * 0.5
        is_wrap_box = config.box.wall_mode == WALL_WRAP

        # Create ONE child collection per cast type (for DP1 PB Outliner per-type eyes).
        for t_idx, spec in enumerate(config.cast):
            shape = shapes[t_idx]
            c_uid = cast_uids[t_idx]

            t_coll = bpy.data.collections.new(f"__pb_stage_{stage_tok}_{shape.name}")
            t_coll[SIM_TAG] = True
            t_coll[GENERATED_TAG] = True
            t_coll[CAST_UID_TAG] = int(c_uid)
            t_coll[CAST_NAME_TAG] = str(shape.name)
            t_coll[SCENE_NAME_TAG] = scene.name
            new_coll.children.link(t_coll)
            type_colls[t_idx] = t_coll
            type_colls_by_uid[int(c_uid)] = t_coll
            staged_type_coll_names.append((t_coll, str(shape.name)))

        cache_builder = cache.CacheBuilder(frame_start, n_frames, n_inst)
        copy_counters: Dict[int, int] = {}
        clean_instance_names: List[str] = []
        color_bake = colors.ColorBake(scene, frame_start, n_frames)

        for inst_idx in range(n_inst):
            t_idx = int(result.agent_types[inst_idx])
            spec = config.cast[t_idx]
            shape = shapes[t_idx]
            c_uid = cast_uids[t_idx]
            t_coll = type_colls[t_idx]

            copy_num = copy_counters.get(t_idx, 0) + 1
            copy_counters[t_idx] = copy_num
            clean_root_name = f"{shape.name}_{copy_num:02d}"
            stage_root_name = f"__pb_stage_{stage_tok}_{clean_root_name}"

            pose_col = result.pose_index[:, inst_idx]
            bfrom_col = result.pose_blend_from[:, inst_idx]
            bu_col = result.pose_blend_u[:, inst_idx]
            n_poses = len(shape.pose_member_transforms)
            inst_pose_set = _instance_visited_poses(pose_col, bfrom_col, bu_col, n_poses)
            init_pose = int(np.clip(int(pose_col[0]), 0, max(0, n_poses - 1))) if n_frames > 0 else 0

            color_tracks = color_bake.tracks(result.color_changes.get(inst_idx, ()))
            color_bindings = []
            root, member_anim_objs, vis_objs, child_renames, deform_bindings = _spawn_instance_hierarchy(
                t_coll,
                shape,
                stage_root_name,
                c_uid,
                inst_idx,
                scene_name=scene.name,
                inst_pose_set=inst_pose_set,
                initial_pose_idx=init_pose,
                extra_frozen_dbs=meta["frozen_datablocks"],
                color_bindings=color_bindings if color_tracks else None,
            )
            clean_instance_names.append(clean_root_name)
            staged_roots.append((root, clean_root_name, child_renames))

            # 1. Root world-space trajectory (rigid box_loc + box_rot ONLY -- never scaled!).
            pos_local_nm = result.position_nm[:, inst_idx, :]
            pos_local_bu = pos_local_nm * geometry.BU_PER_NM
            pos_world_bu = pos_local_bu @ rot_mat_np.T + box_loc_np
            quat_world = _hemisphere_continuous(
                _quat_mul_batch(box_rot, result.rotation_wxyz[:, inst_idx, :])
            )

            # Detect periodic boundary crossings in WALL_WRAP mode so subframe evaluation
            # and motion blur never streak across the box interior.
            crossing_indices: Optional[List[int]] = None
            if is_wrap_box and n_frames > 1:
                deltas = np.abs(np.diff(pos_local_nm, axis=0))
                crossed = np.any(deltas > box_half_arr[None, :], axis=1)
                if np.any(crossed):
                    crossing_indices = [int(i) for i in np.nonzero(crossed)[0]]

            active_col = result.active[:, inst_idx]
            inst_entry = cache_builder.add_instance(
                inst_idx=inst_idx,
                root_obj=root,
                cast_uid=c_uid,
                type_name=spec.name,
                pos_world_bu=pos_world_bu,
                quat_world=quat_world,
                active_col=active_col,
                vis_objs=vis_objs,
                wrap_crossings=crossing_indices,
            )

            for piece_obj, source_name in color_bindings:
                if source_name in color_tracks:
                    c_frames, c_values, c_holds, c_retain = color_bake.prepare(
                        piece_obj, source_name, color_tracks[source_name]
                    )
                    cache_builder.add_color(
                        inst_entry, piece_obj, c_retain, c_frames, c_holds, c_values
                    )

            # Set initial transform & visibility on frame 0 so frame 0 matches immediately.
            root.location = tuple(float(v) for v in pos_world_bu[0])
            root.rotation_quaternion = tuple(float(v) for v in quat_world[0])
            if n_frames > 0 and not bool(np.all(active_col)):
                initial_hide = not bool(active_col[0])
                for v_obj in vis_objs:
                    cache._set_visibility(v_obj, initial_hide)

            # 2. Sparse articulated member tracks (pose holds & blend endpoints).
            key_indices = _sparse_pose_key_indices(pose_col, bfrom_col, bu_col)

            if key_indices and n_poses > 1:
                for m_idx, m_obj in enumerate(member_anim_objs):
                    if not _member_has_motion(shape, m_idx):
                        continue
                    locs = np.empty((len(key_indices), 3), dtype=np.float64)
                    quats = np.empty((len(key_indices), 4), dtype=np.float64)
                    scales = np.empty((len(key_indices), 3), dtype=np.float64)
                    for k_i, f_i in enumerate(key_indices):
                        p_to = int(np.clip(pose_col[f_i], 0, n_poses - 1))
                        p_from = int(bfrom_col[f_i])
                        u = float(bu_col[f_i])
                        tf_to = shape.pose_member_transforms[p_to][m_idx]
                        if 0 <= p_from < n_poses and p_from != p_to and 0.0 <= u < 1.0:
                            tf_from = shape.pose_member_transforms[p_from][m_idx]
                            l_v, q_v, s_v = _slerp_transform(tf_from, tf_to, u)
                        else:
                            l_v, q_v, s_v = tf_to
                        locs[k_i] = l_v
                        quats[k_i] = q_v
                        scales[k_i] = s_v

                    quats = _hemisphere_continuous(quats)
                    has_scale = bool(np.max(np.abs(scales - 1.0)) > 1e-4)
                    cache_builder.add_member(
                        inst_entry, m_obj, key_indices, locs, quats,
                        scales if has_scale else None,
                    )

                # 2b. Per-pose geometry deformation tracks (DNA/RNA spline-bend morphs).
                for binding in deform_bindings:
                    mode = binding[1]
                    if mode == "SHAPE_KEY":
                        sk_data = binding[2]
                        sk_n_poses = binding[3]
                        sk_obj = binding[4]
                        for p_k in range(1, sk_n_poses):
                            weights = np.zeros(len(key_indices), dtype=np.float64)
                            for k_i, f_i in enumerate(key_indices):
                                p_to = int(np.clip(pose_col[f_i], 0, sk_n_poses - 1))
                                p_from = int(bfrom_col[f_i])
                                u = float(bu_col[f_i])
                                if 0 <= p_from < sk_n_poses and p_from != p_to and 0.0 <= u < 1.0:
                                    w = (1.0 - u if p_from == p_k else 0.0) + (u if p_to == p_k else 0.0)
                                else:
                                    w = 1.0 if p_to == p_k else 0.0
                                weights[k_i] = w
                            kb_name = f"PB_Pose_{p_k}"
                            cache_builder.add_shape_key(
                                inst_entry, sk_obj, kb_name, key_indices, weights
                            )
                            kb = sk_data.key_blocks.get(kb_name)
                            if kb is not None:
                                kb.value = float(weights[0])
                    elif mode == "SWAP_OBJECTS":
                        variant_objs_by_pose = binding[2]
                        eff_pose = np.empty(n_frames, dtype=np.int32)
                        for fi in range(n_frames):
                            p_to = int(np.clip(pose_col[fi], 0, len(variant_objs_by_pose) - 1))
                            p_from = int(bfrom_col[fi])
                            u = float(bu_col[fi])
                            if 0 <= p_from < len(variant_objs_by_pose) and p_from != p_to and u < 0.5:
                                eff_pose[fi] = p_from
                            else:
                                eff_pose[fi] = p_to
                        for p_k, v_objs in enumerate(variant_objs_by_pose):
                            if not v_objs:
                                continue
                            shown_col = active_col & (eff_pose == p_k)
                            cache_builder.add_swap_vis(inst_entry, v_objs, shown_col)
                            if n_frames > 0:
                                initial_hide = not bool(shown_col[0])
                                for v_obj in v_objs:
                                    cache._set_visibility(v_obj, initial_hide)

        # Stage ALL metadata BEFORE swapping output_collection or deleting old_coll!
        all_warnings = list(meta.get("warnings", ())) + list(result.warnings)
        event_log = _build_event_log(result, clean_instance_names, cast_uids, frame_start)
        node_timeline = _build_node_timeline(result, clean_instance_names, cast_uids, frame_start)

        n_initial_active = int(np.sum(result.active[0])) if n_frames > 0 else 0
        ever_active = np.any(result.active, axis=0) if n_frames > 0 else np.zeros(n_inst, dtype=bool)
        n_created_products = int(np.sum(ever_active & (~result.active[0]))) if n_frames > 0 else 0

        n_binds = sum(1 for e in result.events if e.kind == "BIND")
        n_reacts = sum(1 for e in result.events if e.kind == "REACT")
        n_releases = sum(1 for e in result.events if e.kind == "RELEASE")
        n_misses = sum(1 for e in result.events if e.kind == "NEAR_MISS")

        parts = [f"{n_initial_active} copies"]
        if n_created_products:
            parts.append(f"+{n_created_products} created")
        parts.append(f"{n_frames} frames")
        if n_binds:
            parts.append(f"{n_binds} bound")
        if n_reacts:
            parts.append(f"{n_reacts} reacted")
        if n_releases:
            parts.append(f"{n_releases} released")
        if n_misses and not n_binds:
            parts.append(f"{n_misses} near misses")
        if result.skipped_frames > 0:
            parts.append(f"skipped {result.skipped_frames} idle frames")
        staged_summary = " • ".join(parts)

        staged_event_log_json = json.dumps(event_log, separators=(",", ":"))
        staged_funnel_json = json.dumps(result.funnel, separators=(",", ":"))
        staged_node_timeline_json = json.dumps(node_timeline, separators=(",", ":"))
        staged_warnings_json = json.dumps(all_warnings, separators=(",", ":"))
        staged_signature = compute_signature(scene)

        # Phase 2: Atomic commit! Stage all scene telemetry before dropping old_coll so
        # any pre-swap failure keeps the previous successful simulation 100% intact.
        keep_db_names = {db.name for db in meta["frozen_datablocks"] if db is not None}

        if s.hide_originals:
            _hide_originals(context)
        else:
            restore_hidden_originals(scene, view_layer=context.view_layer)

        s.summary = staged_summary
        s.event_log_json = staged_event_log_json
        s.funnel_json = staged_funnel_json
        s.node_timeline_json = staged_node_timeline_json
        s.warnings_json = staged_warnings_json
        s.active_event_index = 0
        s.placement_ok = True
        _LAST_PLACEMENT_SIG[scene.name] = _placement_inputs_sig(scene)

        clear_preview(scene)
        cache.invalidate_memory_cache(scene.name)
        s.output_collection = new_coll
        committed = True
        if old_coll is not None and old_coll != new_coll:
            _remove_collection_tree(
                scene,
                old_coll,
                keep_actions=set(),
                keep_datablocks=keep_db_names,
            )

        # Rename staged collections and roots to clean stable names now that
        # old_coll's objects/collections/actions have been released!
        new_coll.name = COLLECTION_NAME
        for t_coll, clean_cname in staged_type_coll_names:
            t_coll.name = clean_cname

        actual_instance_names: List[str] = []
        name_mismatch = False
        for root, clean_rname, child_renames in staged_roots:
            root.name = clean_rname
            final_rname = root.name
            actual_instance_names.append(final_rname)
            if final_rname != clean_rname:
                name_mismatch = True
            for ch_obj, suffix in child_renames:
                ch_obj.name = f"{final_rname}{suffix}"

        # Finalize & attach compressed trajectory cache using final object names.
        decoded_cache = cache_builder.finalize()
        cache.store_cache(scene, new_coll, decoded_cache)

        # If an unrelated scene object held one of our clean names, refresh JSON with actual names.
        if name_mismatch:
            event_log = _build_event_log(result, actual_instance_names, cast_uids, frame_start)
            node_timeline = _build_node_timeline(result, actual_instance_names, cast_uids, frame_start)
            s.event_log_json = json.dumps(event_log, separators=(",", ":"))
            s.node_timeline_json = json.dumps(node_timeline, separators=(",", ":"))

        # Reconcile preserved per-type & master DP1 visibility states across view layers.
        context.view_layer.update()
        _apply_collection_visibility(
            scene,
            new_coll,
            type_colls_by_uid,
            prev_master_vp,
            prev_master_render,
            prev_type_vp,
            prev_type_render,
        )

        # Re-fit scene lighting / Illustration outline scale to Simulation Box if active.
        _refit_lighting_to_box(context, box_loc, box_size_nm)

        # Update scene timeline bounds & finalize signature.
        scene.frame_start = frame_start
        scene.frame_end = frame_start + max(1, n_frames - 1)
        final_sig = compute_signature(scene)
        s.signature = final_sig if final_sig != "__ERROR__" else staged_signature

        if bake_keyframes:
            cache.bake_keyframes(scene)
        else:
            cache.apply_frame(scene, float(frame_start))

        context.view_layer.update()
        scene.frame_set(frame_start)
        return result
    except Exception:
        if not committed:
            # Roll back ONLY the failed staged collection & frozen datablocks
            # so the previous successful simulation remains 100% intact!
            _remove_collection_tree(scene, new_coll)
            geometry.release_frozen_datablocks(meta["frozen_datablocks"])
        raise


# ---------------------------------------------------------------------------
# Lightweight Frame-1 placement preview
# ---------------------------------------------------------------------------

def preview_placement(context) -> Tuple[bool, str]:
    """Preview Frame-1 initial box packing without baking full trajectories."""
    from . import engine, props

    scene = context.scene
    s = props.settings(scene)
    clear_preview(scene)
    cache.invalidate_memory_cache(scene.name)

    config, meta = build_sim_config(context)
    shapes: List[geometry.PuppetShape] = meta["shapes"]
    box_loc: Vector = meta["box_loc"]
    box_rot: Quaternion = meta["box_rot"]

    try:
        res = engine.preview_initial_placement(config)
        if isinstance(res, dict):
            positions = np.asarray(res.get("positions", []), dtype=np.float64)
            rotations = np.asarray(res.get("rotations", []), dtype=np.float64)
            ok = bool(res.get("ok", False))
            message = str(res.get("message", ""))
            molarity_map = res.get("molarity_mM_by_uid") or res.get("molarity_mM_by_type", {})
            fill_frac = float(res.get("fill_fraction", 0.0))
        else:
            positions, rotations, ok, message, _vol, molarity_map, fill_frac = res

        total_agents = sum(c.count for c in config.cast if not c.is_derived_product)
        if isinstance(molarity_map, dict):
            total_mM = sum(float(v) for v in molarity_map.values())
        elif isinstance(molarity_map, (list, tuple, np.ndarray)):
            total_mM = float(sum(float(v) for v in molarity_map))
        else:
            total_mM = 0.0

        fill_pct = fill_frac * 100.0
        if ok:
            summary = f"{total_agents} agents, {total_mM:.2g} mM, {fill_pct:.0f}% full"
        else:
            summary = message or f"Box too small for {total_agents} agents ({fill_pct:.0f}% full)"

        s.placement_ok = bool(ok)
        s.placement_summary = summary
        _LAST_PLACEMENT_SIG[scene.name] = _placement_inputs_sig(scene)

        if ok and len(positions) > 0:
            prev_coll = bpy.data.collections.new(PREVIEW_COLLECTION_NAME)
            prev_coll[PREVIEW_TAG] = True
            prev_coll[GENERATED_TAG] = True
            prev_coll[SCENE_NAME_TAG] = scene.name
            scene.collection.children.link(prev_coll)
            s.preview_collection = prev_coll

            rot_mat = box_rot.to_matrix()
            # Map each initial placed slot back to its cast type.
            type_list = []
            for t_idx, spec in enumerate(config.cast):
                if not spec.is_derived_product:
                    type_list.extend([t_idx] * spec.count)

            for idx in range(min(len(positions), len(type_list))):
                t_idx = type_list[idx]
                shape = shapes[t_idx]
                world_pos = box_loc + (rot_mat @ (Vector(positions[idx]) * geometry.BU_PER_NM))
                world_q = (box_rot @ Quaternion(rotations[idx])).normalized()

                empty = bpy.data.objects.new(f"PB_Prev_{shape.name}_{idx + 1:02d}", None)
                empty.empty_display_type = "SPHERE"
                empty.empty_display_size = max(0.05, shape.hydro_radius_nm * geometry.BU_PER_NM)
                empty.location = world_pos
                empty.rotation_mode = "QUATERNION"
                empty.rotation_quaternion = world_q
                empty[PREVIEW_TAG] = True
                empty[GENERATED_TAG] = True
                empty[SCENE_NAME_TAG] = scene.name
                prev_coll.objects.link(empty)

        return bool(ok), summary
    finally:
        # Preview uses lightweight sphere Empties, so always free temporary frozen datablocks.
        geometry.release_frozen_datablocks(meta["frozen_datablocks"])


# ---------------------------------------------------------------------------
# Lightweight frame_change_post handler (Follow Agent highlight ONLY)
# ---------------------------------------------------------------------------

def resolve_follow_agent_root_name(scene, obj_name: str) -> str:
    """Resolve a Follow Agent object name (including child pivots/pieces) to its instance root."""
    if not obj_name:
        return ""
    obj = bpy.data.objects.get(obj_name)
    if obj is None:
        return obj_name
    cur = obj
    seen = set()
    while cur.parent is not None and cur.name not in seen:
        seen.add(cur.name)
        if CAST_UID_TAG in cur.parent or cur.parent.get(SIM_TAG):
            cur = cur.parent
        else:
            break
    if CAST_UID_TAG in cur and INSTANCE_IDX_TAG in cur:
        # Also verify against node_timeline_json by (cast_uid, instance_idx) in case renamed.
        from . import props
        s = props.settings(scene)
        if s is not None and s.node_timeline_json:
            try:
                tl = json.loads(s.node_timeline_json)
                if isinstance(tl, dict):
                    if cur.name in tl:
                        return cur.name
                    want_uid = int(cur[CAST_UID_TAG])
                    want_idx = int(cur[INSTANCE_IDX_TAG])
                    for k, entry in tl.items():
                        if (
                            isinstance(entry, dict)
                            and int(entry.get("cast_uid", -1)) == want_uid
                            and int(entry.get("instance_idx", -2)) == want_idx
                        ):
                            return str(k)
            except (ValueError, TypeError):
                pass
        return cur.name
    return obj_name


def _is_render_job_running() -> bool:
    try:
        return bool(bpy.app.is_job_running("RENDER"))
    except Exception:
        return False


@persistent
def _on_frame_change_pre(scene, depsgraph=None):
    """Apply cached simulation state before depsgraph evaluation (viewport + render)."""
    if scene is None:
        return
    try:
        from ..core.pose_thumbnail import is_thumbnail_rendering
        if is_thumbnail_rendering():
            return
    except Exception:
        pass
    try:
        cache.apply_frame(scene)
    except Exception:
        logger.exception("Failed to apply cached agent simulation frame")


@persistent
def _on_load_post(_dummy=None):
    """Drop stale in-memory trajectory caches when opening a new .blend file."""
    cache.invalidate_memory_cache()


@persistent
def _on_frame_change_post(scene, depsgraph=None):
    """Update Brain Editor active-node highlight when ``follow_agent_name`` is set."""
    if scene is None or _is_render_job_running():
        return
    try:
        from . import brain_tree, props

        s = props.settings(scene)
        if not s.follow_agent_name:
            # Clear stale highlight if any brain tree still has one active.
            key_follow = getattr(brain_tree, "KEY_FOLLOW", "pb_follow_node_id")
            if any(c.brain is not None and c.brain.get(key_follow, "") for c in s.cast):
                brain_tree.highlight_followed_node(scene, scene.frame_current)
            return
        resolved = resolve_follow_agent_root_name(scene, s.follow_agent_name)
        if resolved and resolved != s.follow_agent_name:
            s.follow_agent_name = resolved
        brain_tree.highlight_followed_node(scene, scene.frame_current)
    except Exception:
        pass


def register() -> None:
    for handler_list, fn in (
        (bpy.app.handlers.frame_change_pre, _on_frame_change_pre),
        (bpy.app.handlers.frame_change_post, _on_frame_change_post),
        (bpy.app.handlers.load_post, _on_load_post),
    ):
        if fn not in handler_list:
            handler_list.append(fn)


def unregister() -> None:
    cache.invalidate_memory_cache()
    for handler_list, fn, name in (
        (bpy.app.handlers.frame_change_pre, _on_frame_change_pre, "_on_frame_change_pre"),
        (bpy.app.handlers.frame_change_post, _on_frame_change_post, "_on_frame_change_post"),
        (bpy.app.handlers.load_post, _on_load_post, "_on_load_post"),
    ):
        for h in list(handler_list):
            if h == fn or (getattr(h, "__name__", "") == name
                           and getattr(h, "__module__", "") == __name__):
                try:
                    handler_list.remove(h)
                except ValueError:
                    pass
