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
from typing import Dict, List, Optional, Sequence, Tuple

import bpy
from bpy.app.handlers import persistent
import numpy as np
from mathutils import Matrix, Quaternion, Vector

from . import geometry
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
    WALL_BOUNCE,
)

logger = logging.getLogger(__name__)

SIM_TAG = "pb_agent_sim_managed"
PREVIEW_TAG = "pb_agent_sim_preview"
ACTION_TAG = "pb_agent_sim_action"

COLLECTION_NAME = "PB Simulation"
PREVIEW_COLLECTION_NAME = "PB Simulation Preview"


# ---------------------------------------------------------------------------
# Readiness checks & stale-bake signature (strictly read-only, safe in draw())
# ---------------------------------------------------------------------------

def readiness_problems(scene) -> List[str]:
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
            try:
                errs = brain_tree.validate_brain_tree(scene, item)
                for err in errs:
                    problems.append(f"{item.name}: {err}")
            except Exception as exc:
                problems.append(f"{item.name}: brain validation error ({exc})")

            # Extra check for dangling pose UIDs directly on nodes.
            for node in getattr(item.brain, "nodes", ()):
                p_uid = getattr(node, "pose_uid", "") or ""
                if p_uid and p_uid not in pose_uids:
                    msg = f"{item.name}: node '{node.label or node.name}' references a missing pose."
                    if msg not in problems:
                        problems.append(msg)

    # Flexible linker guard.
    for warn in geometry.detect_cast_linkers(scene, s.cast):
        problems.append(warn)

    # Box overflow check from last placement preview (if flagged impossible).
    if not s.placement_ok and s.placement_summary:
        problems.append(f"Box placement failed: {s.placement_summary}")

    return problems


def _serialize_brain_for_sig(tree) -> object:
    if tree is None:
        return None
    nodes_data = []
    for node in sorted(tree.nodes, key=lambda n: n.name):
        entry = [
            node.bl_idname,
            node.name,
            getattr(node, "node_id", ""),
            getattr(node, "pose_uid", ""),
            bool(getattr(node, "start_here", False)),
            int(getattr(node, "blend_frames", 0)),
            getattr(node, "wait_mode", ""),
            round(float(getattr(node, "wait_frames", 0.0)), 4),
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
            getattr(node, "target_node_id", ""),
            node.parent.name if node.parent is not None else "",
            int(getattr(node, "sequence_total_frames", 0)),
        ]
        nodes_data.append(entry)
    links_data = sorted(
        (lk.from_node.name, lk.from_socket.name, lk.to_node.name, lk.to_socket.name)
        for lk in tree.links
        if lk.is_valid
    )
    return {"name": tree.name, "nodes": nodes_data, "links": links_data}


def compute_signature(scene) -> str:
    """Compute a deterministic SHA1 signature over cast, box, run settings, brains, and poses."""
    from . import props

    s = props.settings(scene)
    box = s.box
    if box is not None and box.name in scene.objects:
        box_data = {
            "name": box.name,
            "loc": [round(float(v), 5) for v in box.location],
            "rot": [round(float(v), 5) for v in box.matrix_world.to_quaternion()],
            "scale": [round(float(v), 5) for v in box.scale],
            "size_nm": [round(float(v), 4) for v in s.box_size_nm],
            "wall_mode": s.wall_mode,
        }
    else:
        box_data = {
            "size_nm": [round(float(v), 4) for v in s.box_size_nm],
            "wall_mode": s.wall_mode,
        }

    cast_puppets = set()
    cast_data = []
    for c in s.cast:
        if c.puppet_id:
            cast_puppets.add(c.puppet_id)
        cast_data.append({
            "uid": int(c.uid),
            "name": c.name,
            "puppet_id": c.puppet_id,
            "count": int(c.count),
            "mobility": round(float(c.mobility), 4),
            "tumbling": round(float(c.tumbling), 4),
            "is_derived": bool(c.is_derived_product),
            "source_cast_uid": int(c.source_cast_uid),
            "source_members": c.source_member_indices_json,
            "brain": _serialize_brain_for_sig(c.brain),
        })

    poses_data = []
    for pose in getattr(scene, "pose_library", ()):
        pids = [p for p in (pose.puppet_ids or "").split(",") if p]
        if not (cast_puppets.intersection(pids)):
            continue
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
    """Populate ``NodeSpec.complex_partners`` and ``ReactSpec`` relative product transforms."""
    if brain is None:
        return None

    anchor_shape = shapes[cast_idx]
    new_nodes = dict(brain.nodes)

    # First pass: hydrate complex_partners on every NODE_POSE node.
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
        for other_idx, other_shape in enumerate(shapes):
            if other_idx == cast_idx or other_shape.is_derived_product:
                continue
            if other_shape.puppet_id in pose_pids:
                rel = geometry.extract_root_relative_transform(
                    scene, pose, anchor_shape, other_shape
                )
                if rel is not None:
                    partners.append((other_idx, rel[0], rel[1]))
        if partners:
            new_nodes[nid] = dc_replace(node, complex_partners=tuple(partners))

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

    # Second pass: hydrate ReactSpec output_rel_pos_nm / output_rel_quat_wxyz / split_member_groups.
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
        split_groups = []

        if react.mode == REACT_SPLIT:
            in_type = react.input_types[0] if react.input_types else -1
            sub_rel = None
            if 0 <= in_type < len(shapes):
                for candidate_pose in (dest_pose, src_pose):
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
                )

        # Step 4: Hydrate complex_partners and React product relative transforms on brains.
        hydrated_brains: List[Optional[BrainSpec]] = [
            _enrich_brain_nodes(scene, idx, compiled_brains[idx], shapes, docks)
            for idx in range(n_cast)
        ]

        # Step 5: Compute pre-allocated max_instances per cast type for React Split/Swap outputs.
        max_inst = [
            0 if getattr(item, "is_derived_product", False) else max(0, int(item.count))
            for item in cast_items
        ]
        # Two passes handle chained reactions cleanly.
        for _ in range(2):
            extra = [0] * n_cast
            for brain in hydrated_brains:
                if brain is None:
                    continue
                for node in brain.nodes.values():
                    if node.kind != NODE_REACT or node.react is None:
                        continue
                    react = node.react
                    if react.input_types:
                        potential = min(max_inst[t] for t in react.input_types if 0 <= t < n_cast)
                    else:
                        potential = 0
                    for out_t in react.output_types:
                        if 0 <= out_t < n_cast:
                            extra[out_t] = max(extra[out_t], potential)
            for t in range(n_cast):
                base = 0 if getattr(cast_items[t], "is_derived_product", False) else max(0, int(cast_items[t].count))
                max_inst[t] = max(max_inst[t], base + extra[t])

        # Step 6: Assemble CastSpecs and SimConfig.
        cast_specs: List[CastSpec] = []
        for idx, item in enumerate(cast_items):
            shape = shapes[idx]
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

    if hasattr(action, "fcurve_ensure_for_datablock"):
        if index >= 0:
            return action.fcurve_ensure_for_datablock(obj, data_path, index=index)
        return action.fcurve_ensure_for_datablock(obj, data_path)

    # Legacy fallback (Blender < 4.4).
    idx_arg = index if index >= 0 else 0
    fc = action.fcurves.find(data_path, index=idx_arg)
    if fc is None:
        fc = action.fcurves.new(data_path=data_path, index=idx_arg)
    return fc


def _write_fcurve_bulk(
    action,
    obj,
    data_path: str,
    frames: np.ndarray,
    values: np.ndarray,
    index: int = -1,
    interpolation: str = "LINEAR",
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
    fc.keyframe_points.foreach_set("interpolation", [interp_code] * n)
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
        if 0 <= slot_idx < len(obj.material_slots):
            obj.material_slots[slot_idx].link = "OBJECT"
            obj.material_slots[slot_idx].material = mat


def _spawn_instance_hierarchy(
    collection,
    shape: geometry.PuppetShape,
    root_name: str,
    cast_uid: int,
    inst_idx: int,
) -> Tuple[object, List[object], List[object]]:
    """Create unscaled root Empty + articulated member children sharing frozen datablocks.

    Returns ``(root_obj, member_anim_objs, all_instance_objs)``.
    """
    root = bpy.data.objects.new(root_name, None)
    root.empty_display_type = "PLAIN_AXES"
    root.empty_display_size = 0.05
    root.rotation_mode = "QUATERNION"
    root.scale = (1.0, 1.0, 1.0)
    root[SIM_TAG] = True
    root["pb_sim_cast_uid"] = int(cast_uid)
    root["pb_sim_instance_idx"] = int(inst_idx)
    collection.objects.link(root)

    member_anim_objs: List[object] = []
    all_objs: List[object] = [root]

    for m_idx, member in enumerate(shape.members):
        loc0, quat0, scale0 = shape.pose_member_transforms[0][m_idx]
        single_direct = (
            len(member.pieces) == 1
            and _is_identity_matrix(member.pieces[0].local_in_member)
        )
        if single_direct:
            piece = member.pieces[0]
            m_obj = bpy.data.objects.new(f"{root_name}_m{m_idx}", piece.data)
            m_obj.parent = root
            m_obj.rotation_mode = "QUATERNION"
            m_obj.location = loc0
            m_obj.rotation_quaternion = quat0
            m_obj.scale = scale0
            m_obj[SIM_TAG] = True
            _apply_object_material_slots(m_obj, piece.object_material_slots)
            collection.objects.link(m_obj)
            member_anim_objs.append(m_obj)
            all_objs.append(m_obj)
        else:
            pivot = bpy.data.objects.new(f"{root_name}_m{m_idx}", None)
            pivot.empty_display_type = "PLAIN_AXES"
            pivot.empty_display_size = 0.02
            pivot.parent = root
            pivot.rotation_mode = "QUATERNION"
            pivot.location = loc0
            pivot.rotation_quaternion = quat0
            pivot.scale = scale0
            pivot[SIM_TAG] = True
            collection.objects.link(pivot)
            member_anim_objs.append(pivot)
            all_objs.append(pivot)

            for p_idx, piece in enumerate(member.pieces):
                p_obj = bpy.data.objects.new(f"{root_name}_m{m_idx}_p{p_idx}", piece.data)
                p_obj.parent = pivot
                p_obj.matrix_basis = piece.local_in_member.copy()
                p_obj[SIM_TAG] = True
                _apply_object_material_slots(p_obj, piece.object_material_slots)
                collection.objects.link(p_obj)
                all_objs.append(p_obj)

    return root, member_anim_objs, all_objs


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
        _write_fcurve_bulk(action, obj, "hide_render", frames_arr, hidden_vals, interpolation="CONSTANT")
        # Set initial viewport/render visibility to frame 0 state.
        initial_hide = bool(hidden_vals[0] > 0.5)
        obj.hide_viewport = initial_hide
        obj.hide_render = initial_hide


# ---------------------------------------------------------------------------
# Originals hide / restore & managed cleanup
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
        for o in owners:
            _add(o)
    return objs


def _hide_originals(context) -> None:
    from . import props

    scene = context.scene
    s = props.settings(scene)
    if not s.hide_originals:
        return

    # Preserve previously recorded baseline visibility if originals are already hidden.
    records = {}
    if s.hidden_originals_json:
        try:
            for rec in json.loads(s.hidden_originals_json):
                records[rec["name"]] = rec
        except (ValueError, TypeError, KeyError):
            records = {}

    view_layer = context.view_layer
    for obj in _collect_cast_template_objects(context):
        in_vl = obj.name in view_layer.objects
        if obj.name not in records:
            records[obj.name] = {
                "name": obj.name,
                "hide_viewport": bool(obj.hide_viewport),
                "hide_render": bool(obj.hide_render),
                "hide_get": bool(obj.hide_get(view_layer=view_layer)) if in_vl else False,
            }
        obj.hide_render = True
        if in_vl:
            obj.hide_set(True, view_layer=view_layer)

    s.hidden_originals_json = json.dumps(list(records.values()))


def restore_hidden_originals(scene) -> None:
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

    view_layer = scene.view_layers[0] if len(scene.view_layers) > 0 else None
    for rec in records:
        name = rec.get("name", "")
        obj = bpy.data.objects.get(name)
        if obj is None:
            continue
        obj.hide_viewport = bool(rec.get("hide_viewport", False))
        obj.hide_render = bool(rec.get("hide_render", False))
        if view_layer is not None and obj.name in view_layer.objects:
            obj.hide_set(bool(rec.get("hide_get", False)), view_layer=view_layer)

    s.hidden_originals_json = ""


def _remove_collection_tree(scene, coll, keep_actions: Optional[set] = None) -> None:
    """Delete ``coll`` and all objects inside it, then purge unused managed actions/frozen data."""
    if coll is None:
        return
    keep_actions = keep_actions or set()
    objs = list(coll.objects)
    for obj in objs:
        bpy.data.objects.remove(obj, do_unlink=True)
    if coll.name in scene.collection.children:
        scene.collection.children.unlink(coll)
    try:
        bpy.data.collections.remove(coll)
    except RuntimeError:
        pass

    # Clean up unreferenced managed actions.
    for act in list(bpy.data.actions):
        if act.get(ACTION_TAG) and act.name not in keep_actions and act.users == 0:
            try:
                bpy.data.actions.remove(act)
            except RuntimeError:
                pass

    # Clean up unreferenced frozen datablocks.
    for mesh in list(bpy.data.meshes):
        if mesh.get(geometry.FROZEN_TAG) and mesh.users == 0:
            try:
                bpy.data.meshes.remove(mesh)
            except RuntimeError:
                pass
    if hasattr(bpy.data, "pointclouds"):
        for pc in list(bpy.data.pointclouds):
            if pc.get(geometry.FROZEN_TAG) and pc.users == 0:
                try:
                    bpy.data.pointclouds.remove(pc)
                except RuntimeError:
                    pass


def clear_preview(scene) -> None:
    """Remove only the lightweight Frame-1 placement preview collection."""
    from . import props

    s = props.settings(scene)
    coll = s.preview_collection
    s.preview_collection = None
    if coll is not None:
        _remove_collection_tree(scene, coll)
    for obj in list(scene.objects):
        if obj.get(PREVIEW_TAG):
            bpy.data.objects.remove(obj, do_unlink=True)


def clear(scene) -> None:
    """Remove managed simulation copies, actions, and frozen datablocks; restore originals."""
    from . import props

    s = props.settings(scene)
    clear_preview(scene)

    coll = s.output_collection
    s.output_collection = None
    if coll is not None:
        _remove_collection_tree(scene, coll)

    # Catch any orphaned managed objects left in the scene.
    for obj in list(scene.objects):
        if obj.get(SIM_TAG):
            bpy.data.objects.remove(obj, do_unlink=True)

    # Final pass on unused managed actions & frozen datablocks.
    for act in list(bpy.data.actions):
        if act.get(ACTION_TAG) and act.users == 0:
            try:
                bpy.data.actions.remove(act)
            except RuntimeError:
                pass
    for mesh in list(bpy.data.meshes):
        if mesh.get(geometry.FROZEN_TAG) and mesh.users == 0:
            try:
                bpy.data.meshes.remove(mesh)
            except RuntimeError:
                pass
    if hasattr(bpy.data, "pointclouds"):
        for pc in list(bpy.data.pointclouds):
            if pc.get(geometry.FROZEN_TAG) and pc.users == 0:
                try:
                    bpy.data.pointclouds.remove(pc)
                except RuntimeError:
                    pass

    restore_hidden_originals(scene)
    s.signature = ""
    s.summary = ""
    s.event_log_json = ""
    s.funnel_json = ""
    s.node_timeline_json = ""
    s.warnings_json = ""
    s.active_event_index = 0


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
        timeline[instance_names[inst_idx]] = {"cast_uid": c_uid, "runs": runs}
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

def simulate(context) -> SimResult:
    """Build config, run offline NumPy simulation, and atomically bake slotted Actions."""
    from . import engine, props

    scene = context.scene
    s = props.settings(scene)

    problems = readiness_problems(scene)
    if problems:
        raise ValueError("Cannot simulate:\n- " + "\n- ".join(problems))

    config, meta = build_sim_config(context)
    shapes: List[geometry.PuppetShape] = meta["shapes"]
    cast_uids: List[int] = meta["cast_uids"]
    box_loc: Vector = meta["box_loc"]
    box_rot: Quaternion = meta["box_rot"]
    box_size_nm: Tuple[float, float, float] = meta["box_size_nm"]
    frame_start: int = meta["frame_start"]

    # Run deterministic offline engine BEFORE mutating existing baked scene collections.
    try:
        result: SimResult = engine.Simulation(config).run()
    except Exception:
        geometry.release_frozen_datablocks(meta["frozen_datablocks"])
        raise

    # Create brand-new collection & slotted Actions; swap atomically only after success.
    new_coll = bpy.data.collections.new(COLLECTION_NAME)
    new_coll[SIM_TAG] = True
    scene.collection.children.link(new_coll)

    created_actions: List[object] = []
    try:
        n_frames, n_inst, _ = result.position_nm.shape
        frames_arr = np.arange(frame_start, frame_start + n_frames, dtype=np.float64)
        rot_mat_np = np.array(box_rot.to_matrix(), dtype=np.float64)
        box_loc_np = np.array(box_loc, dtype=np.float64)

        # One slotted Action per cast type (each object gets its own ActionSlot).
        actions_by_type: Dict[int, object] = {}
        for t_idx, spec in enumerate(config.cast):
            act = bpy.data.actions.new(name=f"PB_Sim_{spec.name}")
            act[ACTION_TAG] = True
            act[SIM_TAG] = True
            actions_by_type[t_idx] = act
            created_actions.append(act)

        copy_counters: Dict[int, int] = {}
        instance_names: List[str] = []

        for inst_idx in range(n_inst):
            t_idx = int(result.agent_types[inst_idx])
            shape = shapes[t_idx]
            c_uid = cast_uids[t_idx]
            action = actions_by_type[t_idx]

            copy_num = copy_counters.get(t_idx, 0) + 1
            copy_counters[t_idx] = copy_num
            root_name = f"{shape.name}_{copy_num:02d}"

            root, member_anim_objs, all_objs = _spawn_instance_hierarchy(
                new_coll, shape, root_name, c_uid, inst_idx
            )
            instance_names.append(root.name)

            # 1. Root world-space trajectory (rigid box_loc + box_rot ONLY — never scaled!).
            pos_local_bu = result.position_nm[:, inst_idx, :] * geometry.BU_PER_NM
            pos_world_bu = pos_local_bu @ rot_mat_np.T + box_loc_np
            quat_world = _hemisphere_continuous(
                _quat_mul_batch(box_rot, result.rotation_wxyz[:, inst_idx, :])
            )

            for axis in range(3):
                _write_fcurve_bulk(action, root, "location", frames_arr, pos_world_bu[:, axis], index=axis)
            for comp in range(4):
                _write_fcurve_bulk(
                    action, root, "rotation_quaternion", frames_arr, quat_world[:, comp], index=comp
                )

            # Set initial transform on frame 0 so frame 0 matches immediately.
            root.location = tuple(float(v) for v in pos_world_bu[0])
            root.rotation_quaternion = tuple(float(v) for v in quat_world[0])

            # 2. Sparse articulated member keyframes (pose holds & blend endpoints).
            pose_col = result.pose_index[:, inst_idx]
            bfrom_col = result.pose_blend_from[:, inst_idx]
            bu_col = result.pose_blend_u[:, inst_idx]
            key_indices = _sparse_pose_key_indices(pose_col, bfrom_col, bu_col)
            n_poses = len(shape.pose_member_transforms)

            if key_indices and n_poses > 1:
                sparse_frames = np.array([frame_start + fi for fi in key_indices], dtype=np.float64)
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
                    for axis in range(3):
                        _write_fcurve_bulk(action, m_obj, "location", sparse_frames, locs[:, axis], index=axis)
                    for comp in range(4):
                        _write_fcurve_bulk(
                            action, m_obj, "rotation_quaternion", sparse_frames, quats[:, comp], index=comp
                        )
                    if np.max(np.abs(scales - 1.0)) > 1e-4:
                        for axis in range(3):
                            _write_fcurve_bulk(action, m_obj, "scale", sparse_frames, scales[:, axis], index=axis)

            # 3. React Split/Swap visibility keys (CONSTANT interpolation on every object's slot).
            _write_visibility_keys(action, all_objs, result.active[:, inst_idx], frame_start)

        # Atomic swap: remove old collection & preview only now that the new bake succeeded!
        clear_preview(scene)
        old_coll = s.output_collection
        s.output_collection = new_coll
        if old_coll is not None and old_coll != new_coll:
            _remove_collection_tree(scene, old_coll, keep_actions={a.name for a in created_actions})

        # Hide originals if requested.
        if s.hide_originals:
            _hide_originals(context)
        else:
            restore_hidden_originals(scene)

        # Re-fit scene lighting / Illustration outline scale to Simulation Box if active.
        _refit_lighting_to_box(context, box_loc, box_size_nm)

        # Update scene timeline bounds & bake telemetry.
        scene.frame_start = frame_start
        scene.frame_end = frame_start + max(1, n_frames - 1)

        event_log = _build_event_log(result, instance_names, cast_uids, frame_start)
        node_timeline = _build_node_timeline(result, instance_names, cast_uids, frame_start)

        n_binds = sum(1 for e in result.events if e.kind == "BIND")
        n_reacts = sum(1 for e in result.events if e.kind == "REACT")
        n_releases = sum(1 for e in result.events if e.kind == "RELEASE")
        n_misses = sum(1 for e in result.events if e.kind == "NEAR_MISS")

        parts = [f"{n_inst} copies", f"{n_frames} frames"]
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
        s.summary = " • ".join(parts)

        s.event_log_json = json.dumps(event_log, separators=(",", ":"))
        s.funnel_json = json.dumps(result.funnel, separators=(",", ":"))
        s.node_timeline_json = json.dumps(node_timeline, separators=(",", ":"))
        s.warnings_json = json.dumps(list(result.warnings), separators=(",", ":"))
        s.active_event_index = 0
        s.signature = compute_signature(scene)

        context.view_layer.update()
        scene.frame_set(frame_start)
        return result
    except Exception:
        # Roll back partial collection & actions cleanly so old bake stays intact.
        _remove_collection_tree(scene, new_coll)
        for act in created_actions:
            try:
                if act.users == 0:
                    bpy.data.actions.remove(act)
            except (ReferenceError, RuntimeError):
                pass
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
            molarity_map = res.get("molarity_mM_by_type", {})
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

        if ok and len(positions) > 0:
            prev_coll = bpy.data.collections.new(PREVIEW_COLLECTION_NAME)
            prev_coll[PREVIEW_TAG] = True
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
                prev_coll.objects.link(empty)

        return bool(ok), summary
    finally:
        # Preview uses lightweight sphere Empties, so always free temporary frozen datablocks.
        geometry.release_frozen_datablocks(meta["frozen_datablocks"])


# ---------------------------------------------------------------------------
# Lightweight frame_change_post handler (Follow Agent highlight ONLY)
# ---------------------------------------------------------------------------

@persistent
def _on_frame_change_post(scene, depsgraph=None):
    """Update Brain Editor active-node highlight when ``follow_agent_name`` is set."""
    if scene is None:
        return
    try:
        from . import brain_tree, props

        s = props.settings(scene)
        if not s.follow_agent_name:
            return
        brain_tree.highlight_followed_node(scene, scene.frame_current)
    except Exception:
        pass


def register() -> None:
    handlers = bpy.app.handlers.frame_change_post
    if _on_frame_change_post not in handlers:
        handlers.append(_on_frame_change_post)


def unregister() -> None:
    handlers = bpy.app.handlers.frame_change_post
    for h in list(handlers):
        if h == _on_frame_change_post or getattr(h, "__name__", "") == "_on_frame_change_post":
            try:
                handlers.remove(h)
            except ValueError:
                pass
