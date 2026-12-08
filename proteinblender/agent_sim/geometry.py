"""Evaluated geometry snapshotting, multi-bead collision extraction, and dock geometry.

Shared across ``bake.py`` (slotted-Action baking), ``docking.py`` (3D Dock Edit Mode
live clash / acceptance checks), and ``operators.py``.

Coordinate conventions (matching ProteinBlender / MolecularNodes):
- 1 Angstrom = 0.01 Blender units (BU)
- 1 nanometer (nm) = 10 Angstroms = 0.1 BU  (``NM_PER_BU = 10.0``, ``BU_PER_NM = 0.1``)
- Agent root frame: origin at the evaluated centroid of the agent's start pose,
  orientation aligned with the puppet controller's rotation (unscaled).
"""

from contextlib import contextmanager
from dataclasses import dataclass, field
import json
import logging
import math
import uuid
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import bpy
import numpy as np
from mathutils import Euler, Matrix, Quaternion, Vector

from .spec import DockSpec

logger = logging.getLogger(__name__)

NM_PER_BU = 10.0
BU_PER_NM = 0.1

FROZEN_TAG = "pb_agent_sim_frozen"
SMALL_PROTEIN_SPAN_NM = 3.2

_HELPER_RIG_KEYS = (
    "pb_bend_rig",
    "pb_bend_curve",
    "pb_bend_node",
    "pb_symmetry_bend_curve",
    "pb_dna_bend_curve",
    "pb_pivot_helper",
)


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class FrozenPiece:
    """One frozen evaluated Mesh or PointCloud datablock belonging to a puppet member."""

    data: object  # bpy.types.Mesh or bpy.types.PointCloud
    local_in_member: Matrix  # 4x4 BU transform relative to member object
    object_material_slots: List[Tuple[int, object]] = field(default_factory=list)
    is_pointcloud: bool = False
    source_name: str = ""
    hide_render: bool = False


@dataclass
class MemberSnapshot:
    """One articulated member of a puppet (chain, split domain, ligand, morphset, or DNA/RNA)."""

    member_index: int
    object_name: str
    slot_id: str
    pieces: List[FrozenPiece]
    local_points_bu: np.ndarray        # (K, 3) float64 in member frame (BU)
    local_radii_bu: np.ndarray         # (K,) float64 in member frame (BU)
    beads_in_member_nm: np.ndarray     # (M_m, 3) float64 in member frame (nm)
    snapshot_rel_to_ctrl: Matrix       # 4x4 BU transform of member relative to controller
    raw_index: int = 0                 # index in get_puppet_member_objects for #index slot fallback
    # Optional per-pose deformed geometry & beads (e.g. DNA/RNA spline-bent poses).
    # Empty for rigid members.
    pose_pieces: List[List[FrozenPiece]] = field(default_factory=list)
    pose_beads_in_member_nm: List[np.ndarray] = field(default_factory=list)
    deforms_across_poses: bool = False


@dataclass
class PuppetShape:
    """Complete evaluated shape, frozen drawables, and per-pose kinematics for one cast type."""

    puppet_id: str
    name: str
    controller_name: str
    root_to_ctrl: Matrix  # 4x4 BU transform placing controller (with scale) in centered agent root
    members: List[MemberSnapshot]
    pose_uids: List[str]
    # pose_member_transforms[pose_idx][member_idx] = (loc_bu, quat_wxyz, scale_xyz)
    # in the agent's centered root frame.
    pose_member_transforms: List[List[Tuple[Tuple[float, float, float],
                                            Tuple[float, float, float, float],
                                            Tuple[float, float, float]]]]
    beads_per_pose: List[np.ndarray]   # list of (M, 3) float64 in centered root frame (nm)
    bead_radius_nm: float
    hydro_radius_nm: float
    is_derived_product: bool = False
    source_member_indices: Tuple[int, ...] = ()
    # For derived split products: rigid BU transform from parent substrate root to product root.
    offset_from_source_root_bu: Matrix = field(default_factory=lambda: Matrix.Identity(4))
    frozen_datablocks: List[object] = field(default_factory=list)
    # Pure rigid (unscaled) root -> controller transform matching anchor-relative pose capture.
    root_to_ctrl_rigid: Matrix = field(default_factory=lambda: Matrix.Identity(4))
    # Articulated rigid-member bead data so engine steric sweeps follow exact quaternion slerp arcs.
    bead_member_index: Optional[np.ndarray] = None
    member_local_beads: Optional[np.ndarray] = None
    member_pose_loc_nm: List[np.ndarray] = field(default_factory=list)
    member_pose_quat_wxyz: List[np.ndarray] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Material, Transform, Shear & Quaternion Helpers
# ---------------------------------------------------------------------------

def resolve_original_material(mat):
    """Resolve an evaluated or original Material to a persistent ``bpy.data.materials`` ID.

    Evaluated depsgraph IDs lose their references after save/reopen; always
    resolve via ``.original`` with a ``bpy.data.materials.get(name)`` fallback.
    """
    if mat is None:
        return None
    orig = getattr(mat, "original", mat)
    if orig is not None and not getattr(orig, "is_evaluated", False):
        name = getattr(orig, "name", "")
        if name:
            by_name = bpy.data.materials.get(name)
            if by_name is not None and by_name == orig:
                return by_name
        return orig
    name = getattr(orig, "name", "") or getattr(mat, "name", "")
    if name:
        by_name = bpy.data.materials.get(name)
        if by_name is not None:
            return by_name
    return orig


def _sanitize_frozen_materials(data) -> None:
    """Replace any evaluated material pointers on a frozen Mesh/PointCloud with original IDs."""
    mats = getattr(data, "materials", None)
    if mats is None:
        return
    for idx in range(len(mats)):
        m = mats[idx]
        if m is not None:
            orig = resolve_original_material(m)
            if orig is not None and orig != m:
                mats[idx] = orig


def _has_shear(mat: Matrix) -> bool:
    """True when ``mat``'s 3x3 linear part has non-orthogonal columns."""
    lin = np.array(mat.to_3x3(), dtype=np.float64)
    norms = np.linalg.norm(lin, axis=0)
    if (norms < 1e-8).any():
        return False
    unit = lin / norms[None, :]
    gram = unit.T @ unit - np.eye(3)
    return float(np.max(np.abs(gram))) > 1e-4


def _rigid_matrix(mat: Matrix) -> Matrix:
    """Extract unscaled rigid (translation + unit rotation) 4x4 matrix from ``mat``."""
    loc = mat.to_translation()
    rot = mat.to_quaternion().normalized()
    return Matrix.Translation(loc) @ rot.to_matrix().to_4x4()


def _trs_matrix(
    loc: Tuple[float, float, float],
    quat_wxyz: Tuple[float, float, float, float],
    scale: Tuple[float, float, float],
) -> Matrix:
    """Reconstruct 4x4 matrix from ``(loc, quat_wxyz, scale)`` without shear."""
    mat = Matrix.Translation(Vector(loc)) @ Quaternion(quat_wxyz).normalized().to_matrix().to_4x4()
    s_mat = Matrix.Identity(4)
    s_mat[0][0] = float(scale[0])
    s_mat[1][1] = float(scale[1])
    s_mat[2][2] = float(scale[2])
    return mat @ s_mat


def _bake_transform_into_datablock(data, mat: Matrix, frozen_datablocks: List[object]):
    """Clone ``data`` (Mesh or PointCloud) and bake affine ``mat`` into its coordinates."""
    baked = data.copy()
    prefix = ".PB_SimPC_" if (hasattr(bpy.types, "PointCloud") and isinstance(baked, bpy.types.PointCloud)) else ".PB_SimMesh_"
    baked.name = f"{prefix}Shear_{uuid.uuid4().hex[:6]}"
    baked[FROZEN_TAG] = True
    _sanitize_frozen_materials(baked)
    frozen_datablocks.append(baked)

    if isinstance(baked, bpy.types.Mesh):
        baked.transform(mat)
        if mat.determinant() < 0.0:
            baked.flip_normals()
    elif hasattr(bpy.types, "PointCloud") and isinstance(baked, bpy.types.PointCloud):
        n_pts = len(baked.points)
        if n_pts > 0 and "position" in baked.attributes:
            mat_np = np.array(mat, dtype=np.float64)
            linear = mat_np[:3, :3]
            pos_buf = np.empty(n_pts * 3, dtype=np.float32)
            baked.attributes["position"].data.foreach_get("vector", pos_buf)
            p3 = pos_buf.reshape(-1, 3).astype(np.float64)
            p3_t = p3 @ linear.T + mat_np[:3, 3]
            baked.attributes["position"].data.foreach_set("vector", p3_t.astype(np.float32).ravel())
            if "radius" in baked.attributes:
                scale_est = float(np.linalg.norm(linear, axis=1).mean())
                r_buf = np.empty(n_pts, dtype=np.float32)
                baked.attributes["radius"].data.foreach_get("value", r_buf)
                baked.attributes["radius"].data.foreach_set("value", (r_buf * scale_est).astype(np.float32))
    return baked


def _quat_mul_tuple(
    q1: Tuple[float, float, float, float],
    q2: Tuple[float, float, float, float],
) -> Tuple[float, float, float, float]:
    w1, x1, y1, z1 = q1
    w2, x2, y2, z2 = q2
    w = w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2
    x = w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2
    y = w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2
    z = w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2
    n = math.sqrt(w * w + x * x + y * y + z * z)
    if n < 1e-12:
        return (1.0, 0.0, 0.0, 0.0)
    return (w / n, x / n, y / n, z / n)


def _quat_conj_tuple(q: Tuple[float, float, float, float]) -> Tuple[float, float, float, float]:
    return (float(q[0]), -float(q[1]), -float(q[2]), -float(q[3]))


# ---------------------------------------------------------------------------
# Puppet & Pose lookup helpers
# ---------------------------------------------------------------------------

def _is_helper_rig_object(obj) -> bool:
    for key in _HELPER_RIG_KEYS:
        if obj.get(key):
            return True
    return False


def find_puppet_item(scene, puppet_id: str):
    """Return the PUPPET outliner item matching ``puppet_id``, or None."""
    if not puppet_id:
        return None
    for item in getattr(scene, "outliner_items", ()):
        if item.item_type == "PUPPET" and item.item_id == puppet_id:
            return item
    return None


def find_puppet_controller(scene, puppet_id: str):
    """Return the puppet's controller Empty object, or None."""
    item = find_puppet_item(scene, puppet_id)
    if item is None or not item.controller_object_name:
        return None
    return bpy.data.objects.get(item.controller_object_name)


def backfill_pose_uids(scene) -> int:
    """Ensure every ScenePose has a non-empty uid."""
    try:
        from ..panels import pose_library_panel
        fn = getattr(pose_library_panel, "backfill_pose_uids", None)
        if fn is not None:
            return int(fn(scene))
    except Exception:
        pass
    added = 0
    for pose in getattr(scene, "pose_library", ()):
        if not pose.uid:
            pose.uid = uuid.uuid4().hex
            added += 1
    return added


def find_pose_by_uid(scene, uid: str):
    """Return the ScenePose with matching ``uid``, or None."""
    if not uid:
        return None
    try:
        from ..panels import pose_library_panel
        fn = getattr(pose_library_panel, "find_pose_by_uid", None)
        if fn is not None:
            return fn(scene, uid)
    except Exception:
        pass
    for pose in getattr(scene, "pose_library", ()):
        if pose.uid == uid:
            return pose
    return None


def poses_for_puppet(scene, puppet_id: str) -> List:
    """Return all ScenePoses in ``scene.pose_library`` that include ``puppet_id``."""
    if not puppet_id:
        return []
    result = []
    for pose in getattr(scene, "pose_library", ()):
        pids = [p for p in (pose.puppet_ids or "").split(",") if p]
        if puppet_id in pids:
            result.append(pose)
    return result


def _pose_object_rows(scene) -> Dict[str, str]:
    """Return ``{object_name: outliner item_id}`` matching ``pose_library_panel._object_rows``."""
    if scene is None:
        return {}
    try:
        from ..panels import pose_library_panel
        fn = getattr(pose_library_panel, "_object_rows", None)
        if fn is not None:
            return dict(fn(scene))
    except Exception:
        pass
    rows: Dict[str, str] = {}
    for it in getattr(scene, "outliner_items", ()):
        if not it.object_name or "_ref_" in it.item_id or it.item_type == "PUPPET":
            continue
        if it.object_name not in rows or it.item_type == "DOMAIN":
            rows[it.object_name] = it.item_id
    return rows


def member_slot_id(
    obj,
    puppet_item=None,
    scene=None,
    index: Optional[int] = None,
    rows: Optional[Dict[str, str]] = None,
) -> str:
    """Derive a stable member slot identifier matching ``pose_library_panel.member_slot_id``.

    Produces ``"<puppet_id>:<outliner_item_id>"`` (or ``"<puppet_id>:#<index>"`` when
    no outliner row exists), identical to what pose capture stores on ``PuppetTransform.slot_id``.
    """
    if obj is None:
        return ""
    puppet_id = puppet_item.item_id if puppet_item is not None else ""
    if rows is None and scene is not None:
        rows = _pose_object_rows(scene)
    if puppet_id:
        try:
            from ..panels import pose_library_panel
            fn = getattr(pose_library_panel, "member_slot_id", None)
            if fn is not None:
                return str(fn(puppet_id, obj.name, 0 if index is None else int(index), rows))
        except Exception:
            pass
        item_id = (rows or {}).get(obj.name)
        if item_id:
            return f"{puppet_id}:{item_id}"
        return f"{puppet_id}:#{0 if index is None else int(index)}"

    # Fallback when called without puppet_item context.
    if rows and obj.name in rows:
        return rows[obj.name]
    for key in ("pb_slot_id", "domain_id", "pb_morphset", "pb_hetero_id"):
        val = obj.get(key)
        if isinstance(val, str) and val:
            return val
    return obj.name


def _resolve_morphset_display_objects(scene, root_obj) -> List:
    """Return active display objects for a Morphset root (matching pose_thumbnail.py)."""
    from ..core import morphsets

    resolved = []
    seen = set()
    for morph in morphsets.morphs(scene, root=root_obj):
        uid = morph.get(morphsets.MORPH)
        out_by_slot = {}
        if uid:
            for out_obj in morphsets.outputs(scene, uid):
                slot = morphsets.output_slot(out_obj, uid)
                if slot is not None:
                    out_by_slot[slot] = out_obj
        recs = morphsets.records(morph)
        if recs:
            for slot_idx, rec in enumerate(recs):
                disp = out_by_slot.get(slot_idx) or rec.get("object")
                if disp is not None and disp.name not in seen:
                    seen.add(disp.name)
                    resolved.append(disp)
        else:
            for out_obj in out_by_slot.values():
                if out_obj is not None and out_obj.name not in seen:
                    seen.add(out_obj.name)
                    resolved.append(out_obj)
    return resolved


def _sim_hidden_originals_map(scene) -> Dict[str, dict]:
    """Return ``{object_name: record}`` for templates currently hidden BY the simulation."""
    if scene is None:
        return {}
    s = getattr(scene, "pb_agent_sim", None)
    raw = getattr(s, "hidden_originals_json", "") if s is not None else ""
    if not raw:
        return {}
    try:
        records = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    out: Dict[str, dict] = {}
    if isinstance(records, list):
        for rec in records:
            if isinstance(rec, dict) and rec.get("name"):
                out[str(rec["name"])] = rec
    return out


@contextmanager
def temporary_unhide(context, objects: Iterable, *, sim_hidden_only: bool = True):
    """Temporarily restore simulation-hidden objects for depsgraph evaluation.

    When ``sim_hidden_only=True`` (the default), ONLY objects recorded in
    ``scene.pb_agent_sim.hidden_originals_json`` (i.e., hidden BY a previous
    simulation bake) are temporarily restored to their pre-simulation authored
    visibility. User-hidden chains, ligands, and inactive morph alternatives
    stay hidden so they never leak into baked copies.
    """
    scene = context.scene
    active_vl = context.view_layer
    sim_hidden = _sim_hidden_originals_map(scene) if sim_hidden_only else {}

    saved = []
    seen = set()
    touched_vls = set()

    for obj in objects:
        if obj is None or obj.name in seen:
            continue
        seen.add(obj.name)

        if sim_hidden_only:
            rec = sim_hidden.get(obj.name)
            if rec is None:
                # Never unhide objects that were hidden by the user!
                continue
            target_vl_name = rec.get("view_layer", "")
            vl = scene.view_layers.get(target_vl_name) if target_vl_name else active_vl
            if vl is None:
                vl = active_vl
            # Also handle the active view layer if different.
            vls_to_touch = [vl]
            if active_vl is not None and active_vl != vl:
                vls_to_touch.append(active_vl)

            cur_hide_vp = bool(obj.hide_viewport)
            orig_hide_get = bool(rec.get("hide_get", False))

            # _hide_originals only mutates view-layer hide_set (and hide_render), NEVER
            # obj.hide_viewport. Never unhide an object whose hide_viewport is True!
            if cur_hide_vp:
                continue

            vl_states = []
            for v in vls_to_touch:
                if v is None:
                    continue
                in_vl = obj.name in v.objects
                cur_hg = bool(obj.hide_get(view_layer=v)) if in_vl else False
                vl_states.append((v, in_vl, cur_hg))
                if in_vl and cur_hg != orig_hide_get:
                    obj.hide_set(orig_hide_get, view_layer=v)
                    touched_vls.add(v.name)

            saved.append((obj, cur_hide_vp, vl_states))
        else:
            in_vl = active_vl is not None and obj.name in active_vl.objects
            was_hide_vp = bool(obj.hide_viewport)
            was_hide_get = bool(obj.hide_get(view_layer=active_vl)) if in_vl else False
            saved.append((obj, was_hide_vp, [(active_vl, in_vl, was_hide_get)]))
            if was_hide_vp:
                obj.hide_viewport = False
            if in_vl and was_hide_get:
                obj.hide_set(False, view_layer=active_vl)
                touched_vls.add(active_vl.name)

    try:
        if active_vl is not None:
            active_vl.update()
        yield
    finally:
        for obj, prev_hide_vp, vl_states in saved:
            try:
                obj.hide_viewport = prev_hide_vp
                for v, in_vl, prev_hg in vl_states:
                    if v is not None and in_vl and obj.name in v.objects:
                        obj.hide_set(prev_hg, view_layer=v)
            except ReferenceError:
                pass
        try:
            if active_vl is not None:
                active_vl.update()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Evaluated Geometry Snapshotting (Illustration material unwrapping OFF)
# ---------------------------------------------------------------------------

def resolve_puppet_drawables(
    context,
    puppet_id: str,
) -> Tuple[List, Dict[str, int], List]:
    """Resolve articulated member objects and all drawable owner objects for ``puppet_id``.

    Modeled on ``core/pose_thumbnail.py::resolve_pose_members``:
    - Resolves chains, split domains, domain copies, and Morphset display objects.
    - Collects attached ``hetero_groups`` ligands riding on each member.
    - Excludes helper rig objects (bend curves, pivot helpers).

    Returns ``(member_objects, owner_to_member_idx, all_owner_objects)``.
    """
    from ..core import evaluated_bounds as ev_bounds
    from ..core import hetero_groups, morphsets
    from ..utils.chain_utils import get_puppet_member_objects
    from ..utils.scene_manager import ProteinBlenderScene

    scene = context.scene
    scene_obj_names = set(scene.objects.keys())
    puppet_item = find_puppet_item(scene, puppet_id)
    if puppet_item is None:
        return [], {}, []

    scene_manager = ProteinBlenderScene.get_instance()
    raw_members = get_puppet_member_objects(scene, scene_manager, puppet_item)

    member_objects: List = []
    owner_to_member_idx: Dict[str, int] = {}
    all_owner_objects: List = []
    seen_owners = set()

    def _register_owner(owner_obj, m_idx: int) -> None:
        if owner_obj is None or owner_obj.name in seen_owners:
            return
        if owner_obj.name not in scene_obj_names:
            return
        if _is_helper_rig_object(owner_obj):
            return
        if owner_obj.type not in ev_bounds.DRAWN_TYPES:
            return
        seen_owners.add(owner_obj.name)
        owner_to_member_idx[owner_obj.name] = m_idx
        all_owner_objects.append(owner_obj)

    for obj in raw_members:
        if obj is None or obj.name not in scene_obj_names or _is_helper_rig_object(obj):
            continue
        m_idx = len(member_objects)
        member_objects.append(obj)
        if obj.get(morphsets.TAG):
            for disp in _resolve_morphset_display_objects(scene, obj):
                _register_owner(disp, m_idx)
                for lig in hetero_groups.ligands_on(disp):
                    _register_owner(lig, m_idx)
        else:
            _register_owner(obj, m_idx)
            for lig in hetero_groups.ligands_on(obj):
                _register_owner(lig, m_idx)

    return member_objects, owner_to_member_idx, all_owner_objects


def _extract_mesh_points(mesh) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    count = len(mesh.vertices)
    if not count:
        return None
    pts = np.empty(count * 3, dtype=np.float64)
    mesh.vertices.foreach_get("co", pts)
    return pts.reshape(-1, 3), np.zeros(count, dtype=np.float64)


def snapshot_evaluated_members(
    context,
    member_objects: Sequence,
    owner_to_member_idx: Dict[str, int],
    all_owner_objects: Sequence,
) -> Tuple[List[List[FrozenPiece]], List[np.ndarray], List[np.ndarray], List[object]]:
    """Freeze evaluated Mesh and PointCloud datablocks in one depsgraph pass.

    Preserves:
    - ``MESH`` AND ``POINTCLOUD`` (Style Spheres) datablocks via ``obj.data.copy()``.
    - Attached ``hetero_groups`` ligands.
    - Both DATA-linked material slots AND OBJECT-linked material slots.
    - Illustration shaders/bypasses untouched (material unwrapping is OFF!).
    - Split-domain pivots (evaluated coordinates already include ``-Pivot``!).

    Returns ``(pieces_per_member, pts_per_member_bu, radii_per_member_bu, frozen_datablocks)``.
    """
    from ..core import evaluated_bounds as ev_bounds

    n_members = len(member_objects)
    pieces_per_member: List[List[FrozenPiece]] = [[] for _ in range(n_members)]
    pts_chunks: List[List[np.ndarray]] = [[] for _ in range(n_members)]
    rad_chunks: List[List[np.ndarray]] = [[] for _ in range(n_members)]
    frozen_datablocks: List[object] = []

    if not all_owner_objects:
        empty_p = [np.zeros((0, 3), dtype=np.float64) for _ in range(n_members)]
        empty_r = [np.zeros((0,), dtype=np.float64) for _ in range(n_members)]
        return pieces_per_member, empty_p, empty_r, frozen_datablocks

    owners = set(owner_to_member_idx.keys())
    geom_cache: Dict[Tuple[str, int], Tuple[Optional[object], Optional[Tuple[np.ndarray, np.ndarray]], bool]] = {}
    view_layer = context.view_layer

    with temporary_unhide(context, list(member_objects) + list(all_owner_objects), sim_hidden_only=True):
        dg = context.evaluated_depsgraph_get()
        member_inv_world = [m.matrix_world.inverted() for m in member_objects]

        for instance in dg.object_instances:
            obj = instance.object
            if not instance.show_self or obj.type not in ev_bounds.DRAWN_TYPES:
                continue
            owner = instance.parent.original if instance.is_instance else obj.original
            if owner.name not in owners:
                continue
            # Double-check owner authored visibility in the active view layer.
            try:
                if view_layer is not None and not owner.visible_get(view_layer=view_layer):
                    continue
            except RuntimeError:
                continue

            m_idx = owner_to_member_idx[owner.name]
            key = (obj.type, obj.data.as_pointer())
            if key not in geom_cache:
                frozen = None
                local_pts = None
                is_pc = False
                if obj.type == "POINTCLOUD":
                    if len(obj.data.points) > 0:
                        local_pts = ev_bounds._local_points(obj)
                        frozen = obj.data.copy()
                        frozen.name = f".PB_SimPC_{uuid.uuid4().hex[:6]}"
                        frozen[FROZEN_TAG] = True
                        _sanitize_frozen_materials(frozen)
                        frozen_datablocks.append(frozen)
                        is_pc = True
                elif obj.type == "MESH":
                    if len(obj.data.vertices) > 0:
                        local_pts = ev_bounds._local_points(obj)
                        frozen = obj.data.copy()
                        frozen.name = f".PB_SimMesh_{uuid.uuid4().hex[:6]}"
                        frozen[FROZEN_TAG] = True
                        _sanitize_frozen_materials(frozen)
                        frozen_datablocks.append(frozen)
                else:
                    try:
                        conv = bpy.data.meshes.new_from_object(
                            obj, preserve_all_data_layers=True, depsgraph=dg
                        )
                    except RuntimeError:
                        conv = None
                    if conv is not None:
                        if len(conv.vertices) > 0:
                            conv.name = f".PB_SimConv_{uuid.uuid4().hex[:6]}"
                            conv[FROZEN_TAG] = True
                            _sanitize_frozen_materials(conv)
                            frozen_datablocks.append(conv)
                            local_pts = _extract_mesh_points(conv)
                            frozen = conv
                        else:
                            bpy.data.meshes.remove(conv)
                geom_cache[key] = (frozen, local_pts, is_pc)

            frozen, local_pts, is_pc = geom_cache[key]
            if frozen is None or local_pts is None:
                continue

            pts, radii = local_pts
            local_in_member = member_inv_world[m_idx] @ instance.matrix_world.copy()
            mat_np = np.array(local_in_member, dtype=np.float64)
            linear = mat_np[:3, :3]
            pts_in_member = pts @ linear.T + mat_np[:3, 3]
            finite = np.isfinite(pts_in_member).all(axis=1)
            if not finite.any():
                continue

            scale_est = float(np.linalg.norm(linear, axis=1).mean())
            pts_chunks[m_idx].append(pts_in_member[finite])
            rad_chunks[m_idx].append(radii[finite] * scale_est)

            # Preserve OBJECT-linked material slots using persistent original material IDs
            # (never evaluated depsgraph IDs, which vanish on save/reopen!).
            obj_slots = []
            for slot_idx, slot in enumerate(obj.material_slots):
                if slot.link == "OBJECT":
                    orig_mat = resolve_original_material(slot.material)
                    obj_slots.append((slot_idx, orig_mat))

            piece_data = frozen
            piece_local = local_in_member
            if _has_shear(local_in_member):
                # Assigning a sheared matrix to an object decomposes and drops shear;
                # bake the affine transform into a private copy so visuals match physics.
                piece_data = _bake_transform_into_datablock(frozen, local_in_member, frozen_datablocks)
                piece_local = Matrix.Identity(4)

            if obj_slots and hasattr(piece_data, "materials"):
                max_slot = max(idx for idx, _m in obj_slots)
                while len(piece_data.materials) <= max_slot:
                    piece_data.materials.append(None)

            pieces_per_member[m_idx].append(
                FrozenPiece(
                    data=piece_data,
                    local_in_member=piece_local,
                    object_material_slots=obj_slots,
                    is_pointcloud=is_pc,
                    source_name=owner.name,
                    hide_render=bool(getattr(owner, "hide_render", False)),
                )
            )

    pts_out: List[np.ndarray] = []
    rad_out: List[np.ndarray] = []
    for m_idx in range(n_members):
        if pts_chunks[m_idx]:
            pts_out.append(np.concatenate(pts_chunks[m_idx], axis=0))
            rad_out.append(np.concatenate(rad_chunks[m_idx], axis=0))
        else:
            pts_out.append(np.zeros((0, 3), dtype=np.float64))
            rad_out.append(np.zeros((0,), dtype=np.float64))

    return pieces_per_member, pts_out, rad_out, frozen_datablocks


def release_frozen_datablocks(datablocks: Sequence[object]) -> None:
    """Safely remove any unused frozen Mesh/PointCloud datablocks."""
    for db in datablocks:
        if db is None:
            continue
        try:
            if db.users > 0:
                continue
            if isinstance(db, bpy.types.Mesh):
                if db.shape_keys is not None and db.shape_keys.animation_data is not None:
                    db.shape_keys.animation_data_clear()
                bpy.data.meshes.remove(db)
            elif hasattr(bpy.types, "PointCloud") and isinstance(db, bpy.types.PointCloud):
                bpy.data.pointclouds.remove(db)
        except (ReferenceError, RuntimeError):
            pass


# ---------------------------------------------------------------------------
# Multi-bead collision extraction (pure NumPy, deterministic)
# ---------------------------------------------------------------------------

def _subsample_points(pts: np.ndarray, max_points: int = 3000) -> np.ndarray:
    n = len(pts)
    if n <= max_points:
        return pts
    step = max(1, n // max_points)
    return pts[::step][:max_points]


def _fps_lloyd_kmeans(pts: np.ndarray, k: int, iters: int = 8) -> np.ndarray:
    """Deterministic farthest-point sampling + Lloyd k-means returning ``(k, 3)``."""
    pts = np.asarray(pts, dtype=np.float64)
    n = len(pts)
    if n == 0:
        return np.zeros((0, 3), dtype=np.float64)
    k = max(1, min(int(k), n))
    if k == 1:
        return pts.mean(axis=0, keepdims=True)

    sample = _subsample_points(pts, max_points=3000)
    m = len(sample)
    k = min(k, m)

    # Seed 0: point farthest from sample centroid (deterministic).
    centroid = sample.mean(axis=0)
    d0 = np.sum((sample - centroid) ** 2, axis=1)
    seeds = [int(np.argmax(d0))]
    min_d2 = np.sum((sample - sample[seeds[0]]) ** 2, axis=1)

    for _ in range(1, k):
        nxt = int(np.argmax(min_d2))
        seeds.append(nxt)
        d2 = np.sum((sample - sample[nxt]) ** 2, axis=1)
        min_d2 = np.minimum(min_d2, d2)

    centers = sample[seeds].copy()

    for _ in range(iters):
        # Vectorized squared distances: (m, k)
        diff = sample[:, None, :] - centers[None, :, :]
        d2 = np.einsum("mki,mki->mk", diff, diff)
        labels = np.argmin(d2, axis=1)
        changed = False
        for ci in range(k):
            mask = labels == ci
            if np.any(mask):
                new_c = sample[mask].mean(axis=0)
                if np.linalg.norm(new_c - centers[ci]) > 1e-6:
                    centers[ci] = new_c
                    changed = True
        if not changed:
            break

    return centers


def compute_hydro_radius_nm(
    pts_nm: np.ndarray,
    radii_nm: Optional[np.ndarray] = None,
) -> float:
    """Estimate hydrodynamic radius (nm) from evaluated coordinates and optional sphere radii."""
    if pts_nm is None or len(pts_nm) == 0:
        return 1.5
    pts = np.asarray(pts_nm, dtype=np.float64)
    center = pts.mean(axis=0)
    rg = float(np.sqrt(np.mean(np.sum((pts - center) ** 2, axis=1))))
    # Uniform solid sphere conversion: R = sqrt(5/3) * R_g.
    r_eff = math.sqrt(5.0 / 3.0) * rg
    if radii_nm is not None and len(radii_nm) == len(pts):
        r_eff += float(np.mean(radii_nm))
    return max(0.45, r_eff)


def cluster_points_to_beads(
    pts_nm: np.ndarray,
    radii_nm: Optional[np.ndarray] = None,
    target_k: Optional[int] = None,
    bead_radius_nm: Optional[float] = None,
    inset_small: bool = True,
) -> Tuple[np.ndarray, float, float]:
    """Compute collision beads ``(beads_nm, bead_radius_nm, hydro_radius_nm)`` from evaluated points.

    Small proteins (< 3.2 nm span) are slightly inset toward their centroid so the
    spherical collision envelope does not artificially bloat past the true surface.
    """
    pts = np.asarray(pts_nm, dtype=np.float64).reshape(-1, 3)
    if len(pts) == 0:
        return np.zeros((1, 3), dtype=np.float64), 0.5, 1.5

    hydro = compute_hydro_radius_nm(pts, radii_nm)
    if radii_nm is not None and len(radii_nm) == len(pts):
        r_col = np.asarray(radii_nm, dtype=np.float64).reshape(-1, 1)
        span_vec = (pts + r_col).max(axis=0) - (pts - r_col).min(axis=0)
    else:
        span_vec = pts.max(axis=0) - pts.min(axis=0)
    span_nm = float(np.linalg.norm(span_vec))

    if bead_radius_nm is None:
        if span_nm < SMALL_PROTEIN_SPAN_NM:
            bead_radius_nm = max(0.24, min(0.45, span_nm * 0.14))
        else:
            bead_radius_nm = max(0.35, min(0.62, span_nm / 17.0))

    if target_k is None:
        raw_k = int(round(max(span_nm, 0.5) / max(bead_radius_nm * 0.95, 0.2)))
        target_k = int(np.clip(raw_k, 6, 28))
    target_k = max(1, min(int(target_k), len(pts)))

    centers = _fps_lloyd_kmeans(pts, target_k)

    # Inset slightly for small proteins (< 3.2 nm) so bead hulls stay tight.
    if inset_small and span_nm < SMALL_PROTEIN_SPAN_NM and len(centers) > 1:
        centroid = pts.mean(axis=0)
        vecs = centers - centroid
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        inset = np.minimum(0.18 * bead_radius_nm, 0.15 * norms)
        safe_norms = np.where(norms > 1e-8, norms, 1.0)
        centers = centers - (vecs / safe_norms) * inset

    return centers.astype(np.float64), float(bead_radius_nm), float(hydro)


# ---------------------------------------------------------------------------
# Pose transforms & PuppetShape construction
# ---------------------------------------------------------------------------

def _pose_transform_matrix(t) -> Matrix:
    """Reconstruct 4x4 matrix from a PuppetTransform's location/rotation_euler/scale."""
    mat = Matrix.Translation(Vector(t.location))
    mat = mat @ Euler(t.rotation_euler).to_matrix().to_4x4()
    s_mat = Matrix.Identity(4)
    s_mat[0][0] = float(t.scale[0])
    s_mat[1][1] = float(t.scale[1])
    s_mat[2][2] = float(t.scale[2])
    return mat @ s_mat


def _rigid_decompose(mat: Matrix) -> Tuple[Tuple[float, float, float],
                                           Tuple[float, float, float, float],
                                           Tuple[float, float, float]]:
    loc, quat, scale = mat.decompose()
    quat = quat.normalized()
    return (
        (float(loc.x), float(loc.y), float(loc.z)),
        (float(quat.w), float(quat.x), float(quat.y), float(quat.z)),
        (float(scale.x), float(scale.y), float(scale.z)),
    )


def _match_member_transform(
    pose,
    puppet_id: str,
    obj_name: str,
    slot_id: str,
    index: Optional[int] = None,
    scene=None,
    by_id: Optional[Dict[str, object]] = None,
):
    """Find the non-controller PuppetTransform matching a puppet member.

    Matches in priority order:
    1. Exact ``slot_id`` (``puppet_id:item_id`` or ``puppet_id:#index``) matching
       ``pose_library_panel.member_slot_id``.
    2. Index fallback slot ``puppet_id:#index``.
    3. Bare item_id match (legacy custom slot without ``puppet_id:`` prefix).
    4. Outliner-resolved live object match (survives object renames when slot_id points
       to the outliner row whose current ``object_name`` equals ``obj_name``).
    5. Legacy ``object_name`` match.
    """
    if pose is None:
        return None
    bare_slot = slot_id.split(":", 1)[1] if ":" in slot_id else slot_id
    idx_slot = f"{puppet_id}:#{int(index)}" if (puppet_id and index is not None) else ""

    by_exact_slot = None
    by_idx_slot = None
    by_bare_slot = None
    by_resolved_obj = None
    by_name = None

    for t in pose.transforms:
        if t.puppet_id != puppet_id or getattr(t, "is_controller", False):
            continue
        t_slot = getattr(t, "slot_id", "") or ""
        if slot_id and t_slot and t_slot == slot_id:
            by_exact_slot = t
            break
        if idx_slot and t_slot and t_slot == idx_slot and by_idx_slot is None:
            by_idx_slot = t
        if bare_slot and t_slot and t_slot == bare_slot and by_bare_slot is None:
            by_bare_slot = t
        if t.object_name == obj_name and by_name is None:
            by_name = t
        if by_resolved_obj is None and scene is not None and t_slot and ":" in t_slot:
            t_item = t_slot.split(":", 1)[1]
            if t_item and t_item != "controller" and not t_item.startswith("#"):
                row = (by_id or {}).get(t_item)
                if row is not None and getattr(row, "object_name", "") == obj_name:
                    by_resolved_obj = t

    for cand in (by_exact_slot, by_idx_slot, by_bare_slot, by_resolved_obj, by_name):
        if cand is not None:
            return cand
    return None


def _build_articulated_bead_data(
    members: Sequence[MemberSnapshot],
    pose_member_transforms: Sequence[Sequence[Tuple[Tuple[float, float, float],
                                                    Tuple[float, float, float, float],
                                                    Tuple[float, float, float]]]],
) -> Tuple[Optional[np.ndarray], Optional[np.ndarray], List[np.ndarray], List[np.ndarray]]:
    """Build articulated rigid-member bead data matching Blender's baked member F-curves.

    Returns ``(bead_member_index, member_local_beads, member_pose_loc_nm, member_pose_quat_wxyz)``.
    If any bead-bearing member changes scale across poses, returns ``(None, None, [], [])``
    so the engine falls back cleanly to per-pose ``beads_per_pose``.
    """
    n_members = len(members)
    n_poses = len(pose_member_transforms)
    if n_members == 0 or n_poses == 0:
        return None, None, [], []

    # Verify scale constancy across poses for every member that owns beads.
    scale0_by_member: List[np.ndarray] = []
    for m_idx, m in enumerate(members):
        s0 = np.array(pose_member_transforms[0][m_idx][2], dtype=np.float64)
        scale0_by_member.append(s0)
        if len(m.beads_in_member_nm) == 0:
            continue
        for p_idx in range(1, n_poses):
            sp = np.array(pose_member_transforms[p_idx][m_idx][2], dtype=np.float64)
            if float(np.max(np.abs(sp - s0))) > 1e-4:
                return None, None, [], []

    bead_m_chunks: List[np.ndarray] = []
    local_bead_chunks: List[np.ndarray] = []
    for m_idx, m in enumerate(members):
        n_b = len(m.beads_in_member_nm)
        if n_b == 0:
            continue
        bead_m_chunks.append(np.full(n_b, m_idx, dtype=np.int32))
        # Fold constant member scale s0 into local bead coords so R(q) @ b_loc + t_loc
        # matches Blender's T(t_loc) @ R(q) @ S(s0) @ b_raw identically at every blend u.
        local_bead_chunks.append(
            np.asarray(m.beads_in_member_nm, dtype=np.float64) * scale0_by_member[m_idx][None, :]
        )

    if not bead_m_chunks:
        return None, None, [], []

    bead_member_index = np.concatenate(bead_m_chunks, axis=0).astype(np.int32)
    member_local_beads = np.concatenate(local_bead_chunks, axis=0).astype(np.float64)

    member_pose_loc_nm: List[np.ndarray] = []
    member_pose_quat_wxyz: List[np.ndarray] = []
    for p_idx in range(n_poses):
        locs = np.empty((n_members, 3), dtype=np.float64)
        quats = np.empty((n_members, 4), dtype=np.float64)
        for m_idx in range(n_members):
            loc_bu, quat_wxyz, _sc = pose_member_transforms[p_idx][m_idx]
            locs[m_idx] = (
                float(loc_bu[0]) * NM_PER_BU,
                float(loc_bu[1]) * NM_PER_BU,
                float(loc_bu[2]) * NM_PER_BU,
            )
            q_arr = np.array(quat_wxyz, dtype=np.float64)
            qn = float(np.linalg.norm(q_arr))
            quats[m_idx] = q_arr / qn if qn > 1e-12 else np.array([1.0, 0.0, 0.0, 0.0])
        member_pose_loc_nm.append(locs)
        member_pose_quat_wxyz.append(quats)

    return bead_member_index, member_local_beads, member_pose_loc_nm, member_pose_quat_wxyz


def _matrices_close(a: Matrix, b: Matrix, tol: float = 1e-4) -> bool:
    for r in range(4):
        for c in range(4):
            if abs(a[r][c] - b[r][c]) > tol:
                return False
    return True


def _transform_points_bu_to_nm(pts_bu: np.ndarray, mat_bu: Matrix) -> np.ndarray:
    if len(pts_bu) == 0:
        return np.zeros((0, 3), dtype=np.float64)
    m = np.array(mat_bu, dtype=np.float64)
    return (pts_bu @ m[:3, :3].T + m[:3, 3]) * NM_PER_BU


def _transform_points_nm(pts_nm: np.ndarray, mat_bu: Matrix) -> np.ndarray:
    """Transform nm points using a BU 4x4 matrix (translation scaled by NM_PER_BU)."""
    if len(pts_nm) == 0:
        return np.zeros((0, 3), dtype=np.float64)
    m = np.array(mat_bu, dtype=np.float64)
    return pts_nm @ m[:3, :3].T + m[:3, 3] * NM_PER_BU


def _parse_pose_dna_bend_states(pose) -> Dict[str, dict]:
    raw = getattr(pose, "dna_bend_states", "") if pose is not None else ""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _dna_member_molecule_ids(member_objs: Sequence) -> Dict[int, str]:
    """Map member index -> molecule_id for DNA/RNA builder strands in ``member_objs``."""
    from ..utils.scene_manager import ProteinBlenderScene

    by_obj_name = {}
    for mid, mol in ProteinBlenderScene.get_instance().molecules.items():
        try:
            obj = mol.object
        except ReferenceError:
            continue
        if obj is not None and obj.get("pb_is_nucleic_acid", False):
            by_obj_name[obj.name] = mid

    found: Dict[int, str] = {}
    for idx, obj in enumerate(member_objs):
        if obj is not None and obj.get("pb_is_nucleic_acid", False):
            mid = by_obj_name.get(obj.name)
            if mid:
                found[idx] = mid
    return found


def _compute_tracked_pose_beads(
    pts_per_pose_bu: Sequence[np.ndarray],
    rad_per_pose_bu: Sequence[np.ndarray],
    beads_0_nm: np.ndarray,
    bead_radius_nm: float,
    inset_small: bool,
) -> List[np.ndarray]:
    """Compute per-pose local beads (nm) with exact 1-to-1 correspondence across bends.

    When all poses share the same evaluated vertex/point count (e.g. Ball & Stick,
    Cartoon, Sticks, Spheres), each Pose-0 Voronoi vertex cluster is tracked by
    index across every pose so linear bead interpolation matches Shape Keys 1:1.
    When vertex counts differ (e.g. Style Surface marching cubes), each pose is
    re-clustered to the same ``k_m`` and matched to Pose 0 via linear assignment.
    """
    k_m = len(beads_0_nm)
    n_poses = len(pts_per_pose_bu)
    if k_m == 0 or n_poses == 0:
        return [np.zeros((0, 3), dtype=np.float64) for _ in range(n_poses)]

    pts0_nm = np.asarray(pts_per_pose_bu[0], dtype=np.float64) * NM_PER_BU
    n0 = len(pts0_nm)
    if n0 == 0:
        return [beads_0_nm.copy() for _ in range(n_poses)]

    # Deterministic stride subsample on Pose 0 (shared indices across matching poses).
    max_pts = 4000
    if n0 > max_pts:
        sub_idx = np.linspace(0, n0 - 1, max_pts, dtype=np.int64)
    else:
        sub_idx = np.arange(n0, dtype=np.int64)

    sub0 = pts0_nm[sub_idx]
    d2 = np.sum((sub0[:, None, :] - beads_0_nm[None, :, :]) ** 2, axis=2)
    assign = np.argmin(d2, axis=1)
    nearest_pt_for_bead = np.argmin(d2, axis=0)

    cluster_indices: List[np.ndarray] = []
    for b_idx in range(k_m):
        members_b = sub_idx[assign == b_idx]
        if len(members_b) == 0:
            members_b = np.array([int(sub_idx[nearest_pt_for_bead[b_idx]])], dtype=np.int64)
        cluster_indices.append(members_b)

    beads_0_tracked = np.vstack([pts0_nm[idxs].mean(axis=0) for idxs in cluster_indices]).astype(np.float64)
    out: List[np.ndarray] = [beads_0_tracked]

    for p_idx in range(1, n_poses):
        pts_p_nm = np.asarray(pts_per_pose_bu[p_idx], dtype=np.float64) * NM_PER_BU
        if len(pts_p_nm) == n0:
            beads_p = np.vstack([pts_p_nm[idxs].mean(axis=0) for idxs in cluster_indices]).astype(np.float64)
            out.append(beads_p)
        elif len(pts_p_nm) > 0:
            rad_p_nm = np.asarray(rad_per_pose_bu[p_idx], dtype=np.float64) * NM_PER_BU
            raw_b, _, _ = cluster_points_to_beads(
                pts_p_nm,
                radii_nm=rad_p_nm,
                target_k=k_m,
                bead_radius_nm=bead_radius_nm,
                inset_small=inset_small,
            )
            if len(raw_b) == k_m:
                try:
                    from scipy.optimize import linear_sum_assignment
                    cost = np.linalg.norm(beads_0_tracked[:, None, :] - raw_b[None, :, :], axis=2)
                    _r, col_ind = linear_sum_assignment(cost)
                    raw_b = raw_b[col_ind]
                except Exception:
                    pass
                out.append(raw_b.astype(np.float64))
            else:
                out.append(beads_0_tracked.copy())
        else:
            out.append(beads_0_tracked.copy())
    return out


def build_puppet_shape(
    context,
    puppet_id: str,
    pose_uids: Optional[Sequence[str]] = None,
    display_name: Optional[str] = None,
) -> PuppetShape:
    """Evaluate and freeze ``puppet_id`` (including per-pose DNA/RNA bends),
    then derive consistent per-pose beads & transforms."""
    from ..core import domain_space
    from ..dna_builder import bender

    scene = context.scene
    backfill_pose_uids(scene)

    puppet_item = find_puppet_item(scene, puppet_id)
    if puppet_item is None:
        raise ValueError(f"Puppet '{puppet_id}' was not found in scene outliner.")

    ctrl = find_puppet_controller(scene, puppet_id)
    name = display_name or puppet_item.name or puppet_id

    member_objs, owner_to_member_idx, all_owners = resolve_puppet_drawables(context, puppet_id)
    if not member_objs:
        raise ValueError(f"Puppet '{name}' has no drawable member objects.")

    # Resolve list of poses up front so we can evaluate per-pose DNA/RNA spline bends.
    if pose_uids is None:
        resolved_poses = poses_for_puppet(scene, puppet_id)
        uid_list = [p.uid for p in resolved_poses]
    else:
        uid_list = list(pose_uids)

    if not uid_list:
        # Synthesize a single default pose from the live snapshot state.
        uid_list = [""]

    poses_resolved = [find_pose_by_uid(scene, uid) if uid else None for uid in uid_list]

    # Detect any DNA/RNA builder members with saved bend states across poses.
    dna_mol_by_m_idx = _dna_member_molecule_ids(member_objs)
    dna_states_per_pose: List[Dict[int, dict]] = []
    for pose in poses_resolved:
        p_states = _parse_pose_dna_bend_states(pose)
        per_m: Dict[int, dict] = {}
        for m_idx, mol_id in dna_mol_by_m_idx.items():
            if mol_id in p_states:
                per_m[m_idx] = p_states[mol_id]
        dna_states_per_pose.append(per_m)

    has_dna_bend_data = any(bool(d) for d in dna_states_per_pose)
    live_dna_restore: List[Tuple[object, Optional[dict], Matrix, Matrix, bool]] = []
    if has_dna_bend_data:
        for m_idx in dna_mol_by_m_idx:
            obj = member_objs[m_idx]
            live_state = bender.capture_pose_state(obj)
            had_bend = bool(live_state and live_state.get("has_bend", False))
            live_dna_restore.append((
                obj,
                live_state,
                obj.matrix_basis.copy(),
                obj.matrix_parent_inverse.copy(),
                had_bend,
            ))

    # Track raw member indices matching pose_library_panel.capture_puppet ordering.
    raw_idx_by_name: Dict[str, int] = {}
    try:
        from ..utils.chain_utils import get_puppet_member_objects
        from ..utils.scene_manager import ProteinBlenderScene
        sm = ProteinBlenderScene.get_instance()
        for r_idx, r_obj in enumerate(get_puppet_member_objects(scene, sm, puppet_item)):
            if r_obj is not None and r_obj.name not in raw_idx_by_name:
                raw_idx_by_name[r_obj.name] = r_idx
    except Exception:
        pass

    frozen_dbs: List[object] = []
    dna_deform_pieces: Dict[int, List[List[FrozenPiece]]] = {}
    dna_deform_pts_bu: Dict[int, List[np.ndarray]] = {}
    dna_deform_rad_bu: Dict[int, List[np.ndarray]] = {}
    dna_pivot_deltas: Dict[Tuple[int, int], Vector] = {}  # (p_idx, m_idx) -> current_pivot - saved_pivot

    try:
        # Apply Pose 0's DNA bend shape (if any) before taking the primary snapshot,
        # so Pose 0's frozen mesh, centroid, and beads reflect Pose 0 even when the
        # viewport was left showing a different pose.
        if dna_states_per_pose[0]:
            dna_objs_to_unhide = [member_objs[m_idx] for m_idx in dna_states_per_pose[0]]
            with temporary_unhide(context, dna_objs_to_unhide, sim_hidden_only=True):
                for m_idx, st0 in dna_states_per_pose[0].items():
                    bender.apply_pose_state(member_objs[m_idx], st0, compensate_pivot=False)
                context.view_layer.update()

        pieces_per_member, pts_per_member_bu, rad_per_member_bu, base_dbs = snapshot_evaluated_members(
            context, member_objs, owner_to_member_idx, all_owners
        )
        frozen_dbs.extend(base_dbs)
        snapshot_member_worlds = [obj.matrix_world.copy() for obj in member_objs]

        # Record Pose 0's pivot compensation for any DNA member whose live pivot
        # differs from Pose 0's saved pivot (e.g. Pose 0 captured before Add Bend).
        for m_idx, st0 in dna_states_per_pose[0].items():
            saved_p = st0.get("pivot")
            if saved_p and len(saved_p) == 3:
                cur_p = domain_space.get_pivot(member_objs[m_idx])
                delta = cur_p - Vector(saved_p)
                if delta.length > 1e-6:
                    dna_pivot_deltas[(0, m_idx)] = delta

        # Snapshot subsequent poses for any DNA/RNA member whose spline bend varies.
        if len(uid_list) > 1 and dna_mol_by_m_idx:
            # Check which DNA members actually change bend shape across poses.
            deforming_dna_indices = []
            for m_idx in dna_mol_by_m_idx:
                st0 = dna_states_per_pose[0].get(m_idx)
                for p_idx in range(1, len(uid_list)):
                    stp = dna_states_per_pose[p_idx].get(m_idx)
                    if stp is not None and bender.bend_state_differs(st0, stp):
                        deforming_dna_indices.append(m_idx)
                        break

            # Still compute pivot deltas for non-deforming DNA members whose pivot differed.
            for m_idx in dna_mol_by_m_idx:
                if m_idx in deforming_dna_indices:
                    continue
                cur_p = domain_space.get_pivot(member_objs[m_idx])
                for p_idx in range(1, len(uid_list)):
                    stp = dna_states_per_pose[p_idx].get(m_idx)
                    saved_p = stp.get("pivot") if stp else None
                    if saved_p and len(saved_p) == 3:
                        delta = cur_p - Vector(saved_p)
                        if delta.length > 1e-6:
                            dna_pivot_deltas[(p_idx, m_idx)] = delta

            if deforming_dna_indices:
                # Seed Pose 0 snapshots for each deforming DNA member.
                for m_idx in deforming_dna_indices:
                    dna_deform_pieces[m_idx] = [list(pieces_per_member[m_idx])]
                    dna_deform_pts_bu[m_idx] = [pts_per_member_bu[m_idx].copy()]
                    dna_deform_rad_bu[m_idx] = [rad_per_member_bu[m_idx].copy()]

                # Track previously snapshotted states per member (along with the pivot
                # that was active during that snapshot) so identical bend states across
                # poses reuse the exact same frozen datablocks with accurate pivot deltas.
                snap_history: Dict[int, List[Tuple[Optional[dict], int, Vector]]] = {
                    m_idx: [(
                        dna_states_per_pose[0].get(m_idx),
                        0,
                        domain_space.get_pivot(member_objs[m_idx]).copy(),
                    )]
                    for m_idx in deforming_dna_indices
                }

                for p_idx in range(1, len(uid_list)):
                    need_snap: List[int] = []
                    reused: Dict[int, Tuple[int, Vector]] = {}
                    for m_idx in deforming_dna_indices:
                        stp = dna_states_per_pose[p_idx].get(m_idx)
                        matched_prev = None
                        for prev_st, prev_p, prev_piv in snap_history[m_idx]:
                            if not bender.bend_state_differs(prev_st, stp):
                                matched_prev = (prev_p, prev_piv)
                                break
                        if matched_prev is not None:
                            reused[m_idx] = matched_prev
                        else:
                            need_snap.append(m_idx)

                    for m_idx, (prev_p, prev_piv) in reused.items():
                        dna_deform_pieces[m_idx].append(list(dna_deform_pieces[m_idx][prev_p]))
                        dna_deform_pts_bu[m_idx].append(dna_deform_pts_bu[m_idx][prev_p].copy())
                        dna_deform_rad_bu[m_idx].append(dna_deform_rad_bu[m_idx][prev_p].copy())
                        stp = dna_states_per_pose[p_idx].get(m_idx)
                        saved_p = stp.get("pivot") if stp else None
                        if saved_p and len(saved_p) == 3:
                            delta = prev_piv - Vector(saved_p)
                            if delta.length > 1e-6:
                                dna_pivot_deltas[(p_idx, m_idx)] = delta

                    if need_snap:
                        sub_objs = [member_objs[m_idx] for m_idx in need_snap]
                        with temporary_unhide(context, sub_objs, sim_hidden_only=True):
                            for m_idx in need_snap:
                                stp = dna_states_per_pose[p_idx].get(m_idx)
                                if stp is not None:
                                    bender.apply_pose_state(
                                        member_objs[m_idx], stp, compensate_pivot=False
                                    )
                            context.view_layer.update()

                        sub_o2m = {obj.name: i for i, obj in enumerate(sub_objs)}
                        sub_pieces, sub_pts, sub_rad, sub_dbs = snapshot_evaluated_members(
                            context, sub_objs, sub_o2m, sub_objs
                        )
                        frozen_dbs.extend(sub_dbs)

                        for sub_i, m_idx in enumerate(need_snap):
                            cur_p = domain_space.get_pivot(member_objs[m_idx]).copy()
                            dna_deform_pieces[m_idx].append(sub_pieces[sub_i])
                            dna_deform_pts_bu[m_idx].append(sub_pts[sub_i])
                            dna_deform_rad_bu[m_idx].append(sub_rad[sub_i])
                            snap_history[m_idx].append((
                                dna_states_per_pose[p_idx].get(m_idx),
                                p_idx,
                                cur_p,
                            ))
                            stp = dna_states_per_pose[p_idx].get(m_idx)
                            saved_p = stp.get("pivot") if stp else None
                            if saved_p and len(saved_p) == 3:
                                delta = cur_p - Vector(saved_p)
                                if delta.length > 1e-6:
                                    dna_pivot_deltas[(p_idx, m_idx)] = delta
    finally:
        # Always restore live DNA/RNA bend state & transforms before leaving snapshot phase.
        if live_dna_restore:
            restore_objs = [rec[0] for rec in live_dna_restore]
            with temporary_unhide(context, restore_objs, sim_hidden_only=True):
                for obj, live_state, orig_basis, orig_mpi, had_bend in live_dna_restore:
                    try:
                        if not had_bend and bender.get_bend_curve(obj) is not None:
                            bender.cleanup_bend_curve(obj)
                            bender.restore_origin_to_centre(obj)
                        elif live_state is not None:
                            bender.apply_pose_state(obj, live_state, compensate_pivot=False)
                        obj.matrix_parent_inverse = orig_mpi
                        obj.matrix_basis = orig_basis
                    except Exception as exc:
                        logger.warning("Could not restore live DNA bend on '%s': %s", obj.name, exc)
                try:
                    context.view_layer.update()
                except Exception:
                    pass

    try:
        ctrl_world = ctrl.matrix_world.copy() if ctrl is not None else Matrix.Identity(4)
        ctrl_inv = ctrl_world.inverted()
        ctrl_rot_4x4 = ctrl_world.to_quaternion().normalized().to_matrix().to_4x4()
        ctrl_world_rigid = Matrix.Translation(ctrl_world.to_translation()) @ ctrl_rot_4x4

        # Compute evaluated centroid of the puppet in world space at snapshot time.
        world_pts_list = []
        world_rad_list = []
        snapshot_rels: List[Matrix] = []
        for idx, m_world in enumerate(snapshot_member_worlds):
            rel = ctrl_inv @ m_world
            snapshot_rels.append(rel)
            if len(pts_per_member_bu[idx]) > 0:
                m = np.array(m_world, dtype=np.float64)
                linear = m[:3, :3]
                w_pts = pts_per_member_bu[idx] @ linear.T + m[:3, 3]
                # Scale member-frame PointCloud radii by the member-to-world mean scale factor.
                m_scale = float(np.linalg.norm(linear, axis=1).mean())
                world_pts_list.append(w_pts)
                world_rad_list.append(rad_per_member_bu[idx] * m_scale)

        if not world_pts_list or not any(pieces_per_member):
            raise ValueError(
                f"Puppet '{name}' evaluated to empty geometry "
                f"(all members are hidden or have no drawable vertices/points)."
            )

        all_world_bu = np.concatenate(world_pts_list, axis=0)
        all_rad_bu = np.concatenate(world_rad_list, axis=0)
        centroid_world_bu = Vector(all_world_bu.mean(axis=0))

        # Centered, unscaled root frame aligned with the controller's rotation.
        root_world_0 = Matrix.Translation(centroid_world_bu) @ ctrl_rot_4x4
        root_world_0_inv = root_world_0.inverted()
        root_to_ctrl = root_world_0_inv @ ctrl_world
        root_to_ctrl_rigid = root_world_0_inv @ ctrl_world_rigid

        # Evaluate overall span & bead budget on snapshot pose in centered root frame (nm).
        root_inv_np = np.array(root_world_0_inv, dtype=np.float64)
        all_root_nm = (all_world_bu @ root_inv_np[:3, :3].T + root_inv_np[:3, 3]) * NM_PER_BU
        all_rad_nm = all_rad_bu * NM_PER_BU

        hydro_radius_nm = compute_hydro_radius_nm(all_root_nm, all_rad_nm)
        rad_col = all_rad_nm.reshape(-1, 1)
        span_vec = (all_root_nm + rad_col).max(axis=0) - (all_root_nm - rad_col).min(axis=0)
        span_nm = float(np.linalg.norm(span_vec))
        if span_nm < SMALL_PROTEIN_SPAN_NM:
            bead_radius_nm = max(0.24, min(0.45, span_nm * 0.14))
        else:
            bead_radius_nm = max(0.35, min(0.62, span_nm / 17.0))

        total_target_k = int(np.clip(round(max(span_nm, 0.5) / max(bead_radius_nm * 0.95, 0.2)), 6, 28))

        # Allocate beads per member proportional to evaluated point count so every pose
        # maintains an identical bead count M and exact 1-to-1 bead correspondence!
        member_counts = [len(p) for p in pts_per_member_bu]
        total_pts = max(1, sum(member_counts))
        non_empty_members = [i for i, c in enumerate(member_counts) if c > 0]
        if not non_empty_members:
            raise ValueError(f"Puppet '{name}' has no non-empty evaluated members.")

        budget = max(total_target_k, len(non_empty_members))
        per_member_k = [0] * len(member_objs)
        for i in non_empty_members:
            per_member_k[i] = max(1, int(round(budget * (member_counts[i] / total_pts))))
        # Trim excess gently while keeping at least 1 bead per non-empty member.
        while sum(per_member_k) > max(28, len(non_empty_members)):
            largest = max(non_empty_members, key=lambda idx: per_member_k[idx])
            if per_member_k[largest] <= 1:
                break
            per_member_k[largest] -= 1

        pose_rows = _pose_object_rows(scene)
        by_id_rows = {
            it.item_id: it
            for it in getattr(scene, "outliner_items", ())
            if "_ref_" not in it.item_id
        }

        members: List[MemberSnapshot] = []
        for idx, obj in enumerate(member_objs):
            r_idx = raw_idx_by_name.get(obj.name, idx)
            slot = member_slot_id(
                obj, puppet_item=puppet_item, scene=scene, index=r_idx, rows=pose_rows
            )
            pts_nm = pts_per_member_bu[idx] * NM_PER_BU
            k_m = per_member_k[idx]
            if k_m > 0 and len(pts_nm) > 0:
                beads_m, _, _ = cluster_points_to_beads(
                    pts_nm,
                    radii_nm=rad_per_member_bu[idx] * NM_PER_BU,
                    target_k=k_m,
                    bead_radius_nm=bead_radius_nm,
                    inset_small=(span_nm < SMALL_PROTEIN_SPAN_NM),
                )
            else:
                beads_m = np.zeros((0, 3), dtype=np.float64)

            deforms = idx in dna_deform_pieces and len(dna_deform_pieces[idx]) == len(uid_list)
            p_pieces: List[List[FrozenPiece]] = []
            p_beads: List[np.ndarray] = []
            if deforms:
                p_pieces = dna_deform_pieces[idx]
                p_beads = _compute_tracked_pose_beads(
                    dna_deform_pts_bu[idx],
                    dna_deform_rad_bu[idx],
                    beads_m,
                    bead_radius_nm=bead_radius_nm,
                    inset_small=(span_nm < SMALL_PROTEIN_SPAN_NM),
                )
                if p_beads:
                    beads_m = p_beads[0]

            members.append(
                MemberSnapshot(
                    member_index=idx,
                    object_name=obj.name,
                    slot_id=slot,
                    pieces=pieces_per_member[idx],
                    local_points_bu=pts_per_member_bu[idx],
                    local_radii_bu=rad_per_member_bu[idx],
                    beads_in_member_nm=beads_m,
                    snapshot_rel_to_ctrl=snapshot_rels[idx],
                    raw_index=r_idx,
                    pose_pieces=p_pieces,
                    pose_beads_in_member_nm=p_beads,
                    deforms_across_poses=deforms,
                )
            )

        shape_warnings: List[str] = []
        raw_mats_per_pose: List[List[Matrix]] = []

        for p_idx, pose in enumerate(poses_resolved):
            pose_pids = (
                [p for p in (pose.puppet_ids or "").split(",") if p]
                if pose is not None
                else []
            )
            mats_for_pose: List[Matrix] = []
            for m_idx, m in enumerate(members):
                if pose is not None:
                    t = _match_member_transform(
                        pose,
                        puppet_id,
                        m.object_name,
                        m.slot_id,
                        index=m.raw_index,
                        scene=scene,
                        by_id=by_id_rows,
                    )
                    if t is not None:
                        rel_to_ctrl = _pose_transform_matrix(t)
                        p_delta = dna_pivot_deltas.get((p_idx, m_idx))
                        if p_delta is not None:
                            rel_to_ctrl = rel_to_ctrl @ Matrix.Translation(p_delta)
                    else:
                        rel_to_ctrl = m.snapshot_rel_to_ctrl
                        if puppet_id in pose_pids:
                            msg = (
                                f"Pose '{pose.name}' ({pose.uid}): could not match member "
                                f"'{m.object_name}' (slot '{m.slot_id}') of puppet '{name}'; "
                                f"using live snapshot transform."
                            )
                            logger.warning(msg)
                            shape_warnings.append(msg)
                else:
                    rel_to_ctrl = m.snapshot_rel_to_ctrl
                mats_for_pose.append(root_to_ctrl @ rel_to_ctrl)
            raw_mats_per_pose.append(mats_for_pose)

        # If a member's mat_in_root itself has consistent shear (e.g. non-uniformly
        # scaled controller + rotated member), bake the residual shear into private
        # piece copies and local beads so visuals and physics match identically.
        for m_idx, m in enumerate(members):
            mat0 = raw_mats_per_pose[0][m_idx]
            if not _has_shear(mat0):
                continue
            trs0 = _trs_matrix(*_rigid_decompose(mat0))
            residual = trs0.inverted() @ mat0
            same_residual = True
            for p_idx in range(1, len(raw_mats_per_pose)):
                mp = raw_mats_per_pose[p_idx][m_idx]
                trsp = _trs_matrix(*_rigid_decompose(mp))
                res_p = trsp.inverted() @ mp
                if not _matrices_close(residual, res_p, tol=1e-3):
                    same_residual = False
                    break
            if same_residual:
                res_inv = residual.inverted()
                for p_idx in range(len(raw_mats_per_pose)):
                    raw_mats_per_pose[p_idx][m_idx] = raw_mats_per_pose[p_idx][m_idx] @ res_inv

                baked_cache: Dict[Tuple[int, Tuple[float, ...]], object] = {}

                def _bake_piece_list(p_list: Sequence[FrozenPiece]) -> List[FrozenPiece]:
                    out_pieces: List[FrozenPiece] = []
                    for piece in p_list:
                        comb = residual @ piece.local_in_member
                        ckey = (
                            piece.data.as_pointer(),
                            tuple(round(float(comb[r][c]), 6) for r in range(4) for c in range(4)),
                        )
                        baked_db = baked_cache.get(ckey)
                        if baked_db is None:
                            baked_db = _bake_transform_into_datablock(piece.data, comb, frozen_dbs)
                            if piece.object_material_slots and hasattr(baked_db, "materials"):
                                max_slot = max(idx for idx, _mat in piece.object_material_slots)
                                while len(baked_db.materials) <= max_slot:
                                    baked_db.materials.append(None)
                            baked_cache[ckey] = baked_db
                        out_pieces.append(
                            FrozenPiece(
                                data=baked_db,
                                local_in_member=Matrix.Identity(4),
                                object_material_slots=piece.object_material_slots,
                                is_pointcloud=piece.is_pointcloud,
                                source_name=piece.source_name,
                            )
                        )
                    return out_pieces

                m.pieces = _bake_piece_list(m.pieces)
                if m.deforms_across_poses and m.pose_pieces:
                    m.pose_pieces = [_bake_piece_list(pl) for pl in m.pose_pieces]
                res_np = np.array(residual, dtype=np.float64)
                res_lin = res_np[:3, :3]
                res_scale = float(np.linalg.norm(res_lin, axis=1).mean())
                if len(m.local_points_bu) > 0:
                    m.local_points_bu = m.local_points_bu @ res_lin.T + res_np[:3, 3]
                if len(m.local_radii_bu) > 0:
                    m.local_radii_bu = m.local_radii_bu * res_scale
                if len(m.beads_in_member_nm) > 0:
                    m.beads_in_member_nm = _transform_points_nm(m.beads_in_member_nm, residual)
                if m.deforms_across_poses and m.pose_beads_in_member_nm:
                    m.pose_beads_in_member_nm = [
                        _transform_points_nm(pb, residual) if len(pb) > 0 else pb
                        for pb in m.pose_beads_in_member_nm
                    ]

        pose_member_transforms = []
        beads_per_pose: List[np.ndarray] = []

        for p_idx in range(len(uid_list)):
            member_tf_list = []
            pose_bead_chunks = []
            for m_idx, m in enumerate(members):
                mat_in_root = raw_mats_per_pose[p_idx][m_idx]
                tf = _rigid_decompose(mat_in_root)
                member_tf_list.append(tf)
                local_beads = (
                    m.pose_beads_in_member_nm[p_idx]
                    if (m.deforms_across_poses and p_idx < len(m.pose_beads_in_member_nm))
                    else m.beads_in_member_nm
                )
                if len(local_beads) > 0:
                    # Transform beads using the exact TRS matrix written to Blender F-curves.
                    trs_mat = _trs_matrix(*tf)
                    pose_bead_chunks.append(_transform_points_nm(local_beads, trs_mat))

            pose_member_transforms.append(member_tf_list)
            if not pose_bead_chunks:
                raise ValueError(f"Puppet '{name}' produced no collision beads for pose index {p_idx}.")
            beads_per_pose.append(np.concatenate(pose_bead_chunks, axis=0).astype(np.float64))

        any_deforms = any(m.deforms_across_poses for m in members)
        if any_deforms:
            # Deforming members (e.g. spline-bent DNA/RNA) use per-pose beads directly
            # so engine linear bead blends match Blender Shape Key interpolation 1:1.
            bead_m_idx, m_local_beads, m_pose_loc, m_pose_quat = None, None, [], []
        else:
            bead_m_idx, m_local_beads, m_pose_loc, m_pose_quat = _build_articulated_bead_data(
                members, pose_member_transforms
            )

        return PuppetShape(
            puppet_id=puppet_id,
            name=name,
            controller_name=ctrl.name if ctrl is not None else "",
            root_to_ctrl=root_to_ctrl,
            members=members,
            pose_uids=uid_list,
            pose_member_transforms=pose_member_transforms,
            beads_per_pose=beads_per_pose,
            bead_radius_nm=float(bead_radius_nm),
            hydro_radius_nm=float(hydro_radius_nm),
            frozen_datablocks=frozen_dbs,
            root_to_ctrl_rigid=root_to_ctrl_rigid,
            bead_member_index=bead_m_idx,
            member_local_beads=m_local_beads,
            member_pose_loc_nm=m_pose_loc,
            member_pose_quat_wxyz=m_pose_quat,
            warnings=shape_warnings,
        )
    except Exception:
        release_frozen_datablocks(frozen_dbs)
        raise


def build_split_product_shape(
    parent_shape: PuppetShape,
    member_indices: Sequence[int],
    name: str,
) -> PuppetShape:
    """Derive a virtual product ``PuppetShape`` for ``React(Split)`` from a subset of members.

    Reuses the parent's frozen datablocks directly (zero duplication!) and computes the
    exact ``offset_from_source_root_bu`` so spawning the split products at reaction time
    matches the parent substrate's world coordinates with zero geometry pop.
    """
    valid_indices = tuple(
        int(i) for i in member_indices if 0 <= int(i) < len(parent_shape.members)
    )
    if not valid_indices:
        raise ValueError(f"Split product '{name}' has no valid member indices.")

    sub_members = [parent_shape.members[i] for i in valid_indices]

    # Compute the product's own centered root frame from its subset points in pose 0.
    pts_in_parent_root_bu = []
    rad_in_parent_root_bu = []
    for sub_idx, orig_idx in enumerate(valid_indices):
        loc, quat, scale = parent_shape.pose_member_transforms[0][orig_idx]
        m_mat = _trs_matrix(loc, quat, scale)
        m_snap = sub_members[sub_idx]
        if len(m_snap.local_points_bu) > 0:
            mat_np = np.array(m_mat, dtype=np.float64)
            linear = mat_np[:3, :3]
            pts_in_parent_root_bu.append(m_snap.local_points_bu @ linear.T + mat_np[:3, 3])
            m_scale = float(np.linalg.norm(linear, axis=1).mean())
            rad_in_parent_root_bu.append(m_snap.local_radii_bu * m_scale)

    if not pts_in_parent_root_bu:
        raise ValueError(
            f"Split product '{name}' evaluated to empty geometry "
            f"(selected members are hidden or have no drawable vertices/points)."
        )

    all_pts_bu = np.concatenate(pts_in_parent_root_bu, axis=0)
    all_rad_bu = np.concatenate(rad_in_parent_root_bu, axis=0)
    sub_center_in_parent_bu = Vector(all_pts_bu.mean(axis=0))
    hydro_nm = compute_hydro_radius_nm(all_pts_bu * NM_PER_BU, all_rad_bu * NM_PER_BU)

    # Pure translation offset keeps product orientation identical to parent substrate root.
    offset_mat = Matrix.Translation(sub_center_in_parent_bu)
    inv_offset = offset_mat.inverted()

    pose_member_transforms = []
    beads_per_pose: List[np.ndarray] = []

    for pose_idx in range(len(parent_shape.pose_uids)):
        member_tfs = []
        bead_chunks = []
        for sub_idx, orig_idx in enumerate(valid_indices):
            loc, quat, scale = parent_shape.pose_member_transforms[pose_idx][orig_idx]
            orig_mat = _trs_matrix(loc, quat, scale)

            mat_in_sub_root = inv_offset @ orig_mat
            tf = _rigid_decompose(mat_in_sub_root)
            member_tfs.append(tf)
            m_snap = sub_members[sub_idx]
            local_beads = (
                m_snap.pose_beads_in_member_nm[pose_idx]
                if (m_snap.deforms_across_poses and pose_idx < len(m_snap.pose_beads_in_member_nm))
                else m_snap.beads_in_member_nm
            )
            if len(local_beads) > 0:
                bead_chunks.append(_transform_points_nm(local_beads, _trs_matrix(*tf)))

        pose_member_transforms.append(member_tfs)
        if not bead_chunks:
            raise ValueError(f"Split product '{name}' has no collision beads in pose index {pose_idx}.")
        beads_per_pose.append(np.concatenate(bead_chunks, axis=0).astype(np.float64))

    if any(m.deforms_across_poses for m in sub_members):
        bead_m_idx, m_local_beads, m_pose_loc, m_pose_quat = None, None, [], []
    else:
        bead_m_idx, m_local_beads, m_pose_loc, m_pose_quat = _build_articulated_bead_data(
            sub_members, pose_member_transforms
        )

    return PuppetShape(
        puppet_id=parent_shape.puppet_id,
        name=name,
        controller_name=parent_shape.controller_name,
        root_to_ctrl=inv_offset @ parent_shape.root_to_ctrl,
        members=sub_members,
        pose_uids=list(parent_shape.pose_uids),
        pose_member_transforms=pose_member_transforms,
        beads_per_pose=beads_per_pose,
        bead_radius_nm=float(parent_shape.bead_radius_nm),
        hydro_radius_nm=float(hydro_nm),
        is_derived_product=True,
        source_member_indices=valid_indices,
        offset_from_source_root_bu=offset_mat,
        frozen_datablocks=[],  # owned by parent_shape
        root_to_ctrl_rigid=inv_offset @ parent_shape.root_to_ctrl_rigid,
        bead_member_index=bead_m_idx,
        member_local_beads=m_local_beads,
        member_pose_loc_nm=m_pose_loc,
        member_pose_quat_wxyz=m_pose_quat,
    )


# ---------------------------------------------------------------------------
# Docking Interface & Crystal Baseline Overlap Extraction
# ---------------------------------------------------------------------------

def _controller_world_from_pose(scene, pose, puppet_id: str) -> Optional[Matrix]:
    """Reconstruct a puppet controller's world matrix from ``pose`` (or live scene fallback)."""
    for t in pose.transforms:
        if t.puppet_id == puppet_id and getattr(t, "is_controller", False):
            prot = bpy.data.objects.get(t.protein_object_name) if t.protein_object_name else None
            if prot is not None:
                return prot.matrix_world @ _pose_transform_matrix(t)
    ctrl = find_puppet_controller(scene, puppet_id)
    if ctrl is not None:
        return ctrl.matrix_world.copy()
    return None


def extract_pose_controller_relative(
    scene,
    pose,
    anchor_puppet_id: str,
    partner_puppet_id: str,
) -> Optional[Matrix]:
    """Return 4x4 BU transform of ``partner`` controller in ``anchor`` controller's frame."""
    if pose is not None:
        # 1. Prefer 1.3.0+ anchor-relative partner controller entry.
        for t in pose.transforms:
            if (t.puppet_id == partner_puppet_id
                    and getattr(t, "is_controller", False)
                    and getattr(t, "has_anchor_relative", False)):
                t_anchor = getattr(t, "anchor_puppet_id", "") or ""
                if not t_anchor or t_anchor == anchor_puppet_id:
                    loc = Vector(t.anchor_relative_location)
                    quat = Quaternion(t.anchor_relative_rotation).normalized()
                    return Matrix.Translation(loc) @ quat.to_matrix().to_4x4()

        # 2. Check inverse direction (in case partner was saved as anchor in this pose).
        for t in pose.transforms:
            if (t.puppet_id == anchor_puppet_id
                    and getattr(t, "is_controller", False)
                    and getattr(t, "has_anchor_relative", False)):
                t_anchor = getattr(t, "anchor_puppet_id", "") or ""
                if t_anchor == partner_puppet_id:
                    loc = Vector(t.anchor_relative_location)
                    quat = Quaternion(t.anchor_relative_rotation).normalized()
                    return (Matrix.Translation(loc) @ quat.to_matrix().to_4x4()).inverted()

        # 3. Legacy fallback: reconstruct both controllers relative to their parent proteins
        # using the unscaled rigid controller basis (matching apply_anchor_relative).
        w_a = _controller_world_from_pose(scene, pose, anchor_puppet_id)
        w_b = _controller_world_from_pose(scene, pose, partner_puppet_id)
        if w_a is not None and w_b is not None:
            return _rigid_matrix(w_a).inverted() @ _rigid_matrix(w_b)

    # 4. Live viewport fallback (unscaled rigid controller basis).
    ctrl_a = find_puppet_controller(scene, anchor_puppet_id)
    ctrl_b = find_puppet_controller(scene, partner_puppet_id)
    if ctrl_a is not None and ctrl_b is not None:
        return _rigid_matrix(ctrl_a.matrix_world).inverted() @ _rigid_matrix(ctrl_b.matrix_world)
    return None


def extract_root_relative_transform(
    scene,
    pose,
    anchor_shape: PuppetShape,
    partner_shape: PuppetShape,
) -> Optional[Tuple[Tuple[float, float, float], Tuple[float, float, float, float]]]:
    """Return ``(rel_pos_nm, rel_quat_wxyz)`` of ``partner_shape`` root in ``anchor_shape`` root."""
    rel_ctrl = extract_pose_controller_relative(
        scene, pose, anchor_shape.puppet_id, partner_shape.puppet_id
    )
    if rel_ctrl is None:
        return None
    a_r2c = _rigid_matrix(anchor_shape.root_to_ctrl)
    p_r2c = _rigid_matrix(partner_shape.root_to_ctrl)
    rel_root = a_r2c @ _rigid_matrix(rel_ctrl) @ p_r2c.inverted()
    loc, quat, _ = _rigid_decompose(rel_root)
    rel_pos_nm = (loc[0] * NM_PER_BU, loc[1] * NM_PER_BU, loc[2] * NM_PER_BU)
    if quat[0] < 0.0:
        quat = (-quat[0], -quat[1], -quat[2], -quat[3])
    return rel_pos_nm, quat


def _quat_rotate_points(pts: np.ndarray, q_wxyz: Tuple[float, float, float, float]) -> np.ndarray:
    """Rotate ``(N, 3)`` points by unit quaternion ``(w, x, y, z)``."""
    w, x, y, z = q_wxyz
    r = np.array([
        [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w)],
        [2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w)],
        [2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y)],
    ], dtype=np.float64)
    return pts @ r.T


def _beads_for_pose_uid(shape: PuppetShape, pose_uid: str) -> np.ndarray:
    if pose_uid and pose_uid in shape.pose_uids:
        return shape.beads_per_pose[shape.pose_uids.index(pose_uid)]
    return shape.beads_per_pose[0]


def _compute_interface_patch(
    pts_a: np.ndarray,
    pts_b: np.ndarray,
    rel_pos_nm: Tuple[float, float, float],
    rel_quat_wxyz: Tuple[float, float, float, float],
    rad_a: Optional[np.ndarray] = None,
    rad_b: Optional[np.ndarray] = None,
) -> Tuple[np.ndarray, np.ndarray, Optional[np.ndarray], np.ndarray]:
    """Compute opposing contact midpoint in anchor & partner frames plus interface normal.

    Returns ``(contact_in_a, contact_in_b, interface_normal_in_a, dist_matrix)``.
    """
    pos_arr = np.asarray(rel_pos_nm, dtype=np.float64)
    pts_b_in_a = _quat_rotate_points(pts_b, rel_quat_wxyz) + pos_arr

    if len(pts_a) == 0 or len(pts_b) == 0:
        contact_in_a = 0.5 * pos_arr
        q_inv = _quat_conj_tuple(rel_quat_wxyz)
        contact_in_b = _quat_rotate_points((contact_in_a - pos_arr)[None, :], q_inv)[0]
        return contact_in_a, contact_in_b, None, np.zeros((0, 0), dtype=np.float64)

    diff = pts_a[:, None, :] - pts_b_in_a[None, :, :]
    dist = np.linalg.norm(diff, axis=2)
    eff_dist = dist
    if rad_a is not None and rad_b is not None and len(rad_a) == len(pts_a) and len(rad_b) == len(pts_b):
        eff_dist = dist - rad_a[:, None] - rad_b[None, :]

    d_min = float(eff_dist.min())
    cutoff = d_min + 0.65
    ia, ib = np.where(eff_dist <= cutoff)
    if len(ia) == 0:
        flat_idx = int(np.argmin(eff_dist))
        ia = np.array([flat_idx // eff_dist.shape[1]])
        ib = np.array([flat_idx % eff_dist.shape[1]])
    d_sel = eff_dist[ia, ib]
    weights = np.exp(-((d_sel - d_min) / 0.35) ** 2)
    weights /= max(float(weights.sum()), 1e-12)
    mean_a = (pts_a[ia] * weights[:, None]).sum(axis=0)
    mean_b_in_a = (pts_b_in_a[ib] * weights[:, None]).sum(axis=0)
    contact_in_a = 0.5 * (mean_a + mean_b_in_a)

    vec_a = mean_b_in_a - mean_a
    vn = float(np.linalg.norm(vec_a))
    normal_in_a = (vec_a / vn) if vn > 1e-5 else None

    q_inv = _quat_conj_tuple(rel_quat_wxyz)
    contact_in_b = _quat_rotate_points((contact_in_a - pos_arr)[None, :], q_inv)[0]
    return contact_in_a, contact_in_b, normal_in_a, dist


def compute_two_fold_flip_quat(
    beads_a: np.ndarray,
    beads_b: np.ndarray,
    rel_pos_nm: Tuple[float, float, float],
    rel_quat_wxyz: Tuple[float, float, float, float],
    patch_anchor_nm: Tuple[float, float, float],
    patch_partner_nm: Tuple[float, float, float],
    interface_normal_in_a: Optional[np.ndarray] = None,
    r_sum_nm: float = 1.0,
    baseline_overlap_nm: float = 0.0,
) -> Tuple[float, float, float, float]:
    """Compute the true partner-local 2-fold C2 symmetry flip quaternion ``(w, x, y, z)``.

    Uses partner principal axes (PCA), DNA-duplex / elongated-rod transverse dyad
    candidates, and interface normal — scoring self-symmetry RMSD, anchor steric
    compatibility, patch preservation, and dyad alignment. Never degenerates when
    the contact patch sits near the partner centroid (e.g. EcoRV wrapping DNA).
    """
    pos_arr = np.asarray(rel_pos_nm, dtype=np.float64)
    patch_a = np.asarray(patch_anchor_nm, dtype=np.float64)
    patch_b = np.asarray(patch_partner_nm, dtype=np.float64)
    q_inv = _quat_conj_tuple(rel_quat_wxyz)

    def _canonical_unit(vec: np.ndarray) -> Optional[np.ndarray]:
        n = float(np.linalg.norm(vec))
        if n < 1e-6 or not np.isfinite(n):
            return None
        u = vec / n
        k = int(np.argmax(np.abs(u)))
        if u[k] < 0.0:
            u = -u
        return u

    # Non-degenerate interface normal expressed in partner local frame.
    n_in_b: Optional[np.ndarray] = None
    if interface_normal_in_a is not None and float(np.linalg.norm(interface_normal_in_a)) > 1e-5:
        v = _quat_rotate_points(np.asarray(interface_normal_in_a, dtype=np.float64)[None, :], q_inv)[0]
        n_in_b = _canonical_unit(v)
    if n_in_b is None and float(np.linalg.norm(pos_arr)) > 1e-4:
        v = _quat_rotate_points(pos_arr[None, :], q_inv)[0]
        n_in_b = _canonical_unit(v)
    if n_in_b is None and float(np.linalg.norm(patch_b)) > 1e-4:
        n_in_b = _canonical_unit(-patch_b)

    # Partner principal axes (sorted descending by variance eigenvalue).
    evals = np.array([1.0, 1.0, 1.0], dtype=np.float64)
    evecs = np.eye(3, dtype=np.float64)
    is_elongated = False
    if len(beads_b) >= 3:
        pts_c = beads_b - beads_b.mean(axis=0)
        cov = (pts_c.T @ pts_c) / max(1, len(beads_b))
        ev, ec = np.linalg.eigh(cov)
        order = np.argsort(ev)[::-1]
        evals = np.maximum(0.0, ev[order])
        evecs = ec[:, order]
        is_elongated = bool(evals[0] > 1.8 * max(float(evals[1]), 1e-9))

    e0, e1, e2 = evecs[:, 0], evecs[:, 1], evecs[:, 2]

    raw_candidates: List[np.ndarray] = [e0, e1, e2]
    if n_in_b is not None:
        raw_candidates.append(n_in_b)
        for ek in (e0, e1, e2):
            proj = n_in_b - float(np.dot(n_in_b, ek)) * ek
            if float(np.linalg.norm(proj)) > 1e-3:
                raw_candidates.append(proj)
    if is_elongated:
        # Sample transverse axes perpendicular to major helical axis e0.
        for k in range(12):
            theta = (k * math.pi) / 12.0
            raw_candidates.append(math.cos(theta) * e1 + math.sin(theta) * e2)
    if float(np.linalg.norm(patch_b)) > 0.25:
        raw_candidates.append(-patch_b)

    # Deduplicate canonical unit axes.
    candidates: List[np.ndarray] = []
    for cand in raw_candidates:
        u = _canonical_unit(np.asarray(cand, dtype=np.float64))
        if u is None:
            continue
        if any(abs(float(np.dot(u, prev))) > 0.9995 for prev in candidates):
            continue
        candidates.append(u)

    if not candidates:
        return (0.0, 0.0, 0.0, 1.0)

    # Subsample large point clouds for fast candidate scoring while keeping full bead sets intact.
    eval_a = _subsample_points(beads_a, max_points=120) if len(beads_a) > 120 else beads_a
    eval_b = _subsample_points(beads_b, max_points=120) if len(beads_b) > 120 else beads_b

    best_axis = candidates[0]
    best_score = math.inf

    for u in candidates:
        q_flip = (0.0, float(u[0]), float(u[1]), float(u[2]))
        q_rel_flip = _quat_mul_tuple(rel_quat_wxyz, q_flip)

        # 1. Partner self-symmetry Chamfer RMSD under 180-deg flip about u.
        self_rmsd = 0.0
        if len(eval_b) > 1:
            b_flip = _quat_rotate_points(eval_b, q_flip)
            d_self = np.linalg.norm(eval_b[:, None, :] - b_flip[None, :, :], axis=2)
            self_rmsd = float(np.sqrt(np.mean(np.min(d_self, axis=1) ** 2)))

        # 2. Steric compatibility with anchor under flipped orientation.
        excess_clash = 0.0
        if len(eval_a) > 0 and len(eval_b) > 0:
            b_flip_in_a = _quat_rotate_points(eval_b, q_rel_flip) + pos_arr
            d_ab = np.linalg.norm(eval_a[:, None, :] - b_flip_in_a[None, :, :], axis=2)
            raw_ov = np.maximum(0.0, float(r_sum_nm) - d_ab)
            if raw_ov.size:
                excess_clash = max(0.0, float(raw_ov.max()) - float(baseline_overlap_nm))

        # 3. Interface patch shift under flip.
        patch_flip_in_a = pos_arr + _quat_rotate_points(patch_b[None, :], q_rel_flip)[0]
        patch_shift = float(np.linalg.norm(patch_flip_in_a - patch_a))

        # 4. Alignment with interface normal.
        align_pen = (1.0 - abs(float(np.dot(u, n_in_b)))) if n_in_b is not None else 0.0

        # 5. For elongated rods/duplexes, penalize spinning along the long axis e0.
        rod_pen = 0.5 * (float(np.dot(u, e0)) ** 2) if is_elongated else 0.0

        score = 2.0 * self_rmsd + 2.0 * excess_clash + 1.0 * patch_shift + 0.5 * align_pen + rod_pen
        if score < best_score:
            best_score = score
            best_axis = u

    return (0.0, float(best_axis[0]), float(best_axis[1]), float(best_axis[2]))


def compute_pair_baseline_overlap_nm(
    anchor_shape: PuppetShape,
    partner_shape: PuppetShape,
    pose_uid: str,
    rel_pos_nm: Tuple[float, float, float],
    rel_quat_wxyz: Tuple[float, float, float, float],
    flip_quat_wxyz: Optional[Tuple[float, float, float, float]] = None,
) -> float:
    """Compute scalar crystal bead overlap (nm) between ``anchor_shape`` and ``partner_shape``.

    When ``flip_quat_wxyz`` is provided (e.g. for a 2-fold symmetric partner), returns
    the maximum of the unflipped and flipped overlaps so neither orientation is falsely
    blocked during tighter complex pose transitions (ES -> TS -> EP).
    """
    beads_a = _beads_for_pose_uid(anchor_shape, pose_uid)
    beads_b = _beads_for_pose_uid(partner_shape, pose_uid)
    if len(beads_a) == 0 or len(beads_b) == 0:
        return 0.0

    pos_arr = np.asarray(rel_pos_nm, dtype=np.float64)
    r_sum = float(anchor_shape.bead_radius_nm + partner_shape.bead_radius_nm)

    def _max_ov(q_wxyz: Tuple[float, float, float, float]) -> float:
        b_in_a = _quat_rotate_points(beads_b, q_wxyz) + pos_arr
        dist = np.linalg.norm(beads_a[:, None, :] - b_in_a[None, :, :], axis=2)
        if dist.size == 0:
            return 0.0
        return float(max(0.0, float(np.max(r_sum - dist))))

    ov = _max_ov(rel_quat_wxyz)
    if flip_quat_wxyz is not None:
        q_flipped = _quat_mul_tuple(rel_quat_wxyz, flip_quat_wxyz)
        ov = max(ov, _max_ov(q_flipped))
    return ov


def score_dock_transform(
    rel_pos_actual_nm: Tuple[float, float, float],
    rel_quat_actual_wxyz: Tuple[float, float, float, float],
    rel_pos_saved_nm: Tuple[float, float, float],
    rel_quat_saved_wxyz: Tuple[float, float, float, float],
    patch_partner_nm: Tuple[float, float, float],
    two_fold_symmetry: bool = False,
    flip_quat_wxyz: Optional[Tuple[float, float, float, float]] = None,
) -> Tuple[float, float, bool]:
    """Unified dock scorer matching ``engine._evaluate_dock_geometry`` bit-for-bit.

    Returns ``(offset_nm, rotation_deg, matched_flipped)``.
    Uses the saved interface patch and partner-local ``flip_quat_wxyz`` — never
    arbitrary Cartesian X/Y/Z half-turns.
    """
    qa = Quaternion(rel_quat_actual_wxyz).normalized()
    qs = Quaternion(rel_quat_saved_wxyz).normalized()

    def _angle_deg(q1: Quaternion, q2: Quaternion) -> float:
        dot = min(1.0, max(-1.0, abs(float(q1.dot(q2)))))
        return math.degrees(2.0 * math.acos(dot))

    best_ang = _angle_deg(qa, qs)
    matched_flipped = False
    q_target = qs

    if two_fold_symmetry:
        if flip_quat_wxyz is not None and Quaternion(flip_quat_wxyz).magnitude > 1e-6:
            q_flip = Quaternion(flip_quat_wxyz).normalized()
        else:
            p_arr = np.asarray(patch_partner_nm, dtype=np.float64)
            pn = float(np.linalg.norm(p_arr))
            if pn > 1e-6:
                ax = -p_arr / pn
            else:
                ax = np.array([0.0, 0.0, 1.0], dtype=np.float64)
            q_flip = Quaternion((0.0, float(ax[0]), float(ax[1]), float(ax[2]))).normalized()
        qs_alt = (qs @ q_flip).normalized()
        ang_alt = _angle_deg(qa, qs_alt)
        if ang_alt < best_ang:
            best_ang = ang_alt
            matched_flipped = True
            q_target = qs_alt

    p_b = np.asarray(patch_partner_nm, dtype=np.float64)
    q_target_t = (float(q_target.w), float(q_target.x), float(q_target.y), float(q_target.z))
    q_actual_t = (float(qa.w), float(qa.x), float(qa.y), float(qa.z))

    patch_target_in_a = np.asarray(rel_pos_saved_nm, dtype=np.float64) + _quat_rotate_points(p_b[None, :], q_target_t)[0]
    patch_actual_in_a = np.asarray(rel_pos_actual_nm, dtype=np.float64) + _quat_rotate_points(p_b[None, :], q_actual_t)[0]
    offset_nm = float(np.linalg.norm(patch_actual_in_a - patch_target_in_a))
    return offset_nm, float(best_ang), matched_flipped


def extract_dock_spec(
    scene,
    pose,
    anchor_type: int,
    partner_type: int,
    anchor_shape: PuppetShape,
    partner_shape: PuppetShape,
    partner_slot: str = "",
    capture_offset_nm: Optional[float] = None,
    capture_rotation_deg: Optional[float] = None,
    two_fold_symmetry: Optional[bool] = None,
    ref_contact_ns: float = 1.0,
    partner_pose_index: Optional[int] = None,
) -> DockSpec:
    """Build an authoritative ``DockSpec`` with patches, 2-fold dyad, and baseline overlaps.

    ``patch_anchor_nm`` and ``patch_partner_nm`` represent the SAME interface contact
    midpoint expressed in anchor root space and partner root space respectively, so at
    the exact saved dock their world-space distance is 0.0 nm.
    """
    pose_uid = pose.uid if pose is not None else ""
    rel = extract_root_relative_transform(scene, pose, anchor_shape, partner_shape)
    if rel is None:
        if pose is not None:
            logger.warning(
                "Could not extract relative transform for dock pose '%s' (%s -> %s); using fallback.",
                pose.name, anchor_shape.name, partner_shape.name,
            )
        rel_pos_nm = (3.0, 0.0, 0.0)
        rel_quat_wxyz = (1.0, 0.0, 0.0, 0.0)
    else:
        rel_pos_nm, rel_quat_wxyz = rel

    # Read tolerance defaults from the complex pose's partner controller entry if present.
    pose_offset = 0.55
    pose_rot = 45.0
    pose_two_fold = False
    if pose is not None:
        for t in pose.transforms:
            if t.puppet_id == partner_shape.puppet_id and getattr(t, "is_controller", False):
                pose_offset = float(getattr(t, "capture_offset_nm", pose_offset))
                pose_rot = float(getattr(t, "capture_rotation_deg", pose_rot))
                pose_two_fold = bool(getattr(t, "two_fold_symmetry", pose_two_fold))
                break

    tol_offset = float(pose_offset if capture_offset_nm is None else capture_offset_nm)
    tol_rot = float(pose_rot if capture_rotation_deg is None else capture_rotation_deg)
    tol_two_fold = bool(pose_two_fold if two_fold_symmetry is None else two_fold_symmetry)

    beads_a = _beads_for_pose_uid(anchor_shape, pose_uid)
    beads_b = _beads_for_pose_uid(partner_shape, pose_uid)

    contact_in_a, contact_in_b, normal_in_a, dist = _compute_interface_patch(
        beads_a, beads_b, rel_pos_nm, rel_quat_wxyz
    )

    r_sum = float(anchor_shape.bead_radius_nm + partner_shape.bead_radius_nm)
    baseline_pair_overlap = (
        np.maximum(0.0, r_sum - dist).astype(np.float64)
        if dist.size
        else np.zeros((len(beads_a), len(beads_b)), dtype=np.float64)
    )
    baseline_overlap_nm = float(baseline_pair_overlap.max()) if baseline_pair_overlap.size else 0.0

    # Compute true partner-local 2-fold symmetry dyad quaternion (never degenerates near centroid).
    flip_quat_wxyz = compute_two_fold_flip_quat(
        beads_a,
        beads_b,
        rel_pos_nm,
        rel_quat_wxyz,
        tuple(float(v) for v in contact_in_a),
        tuple(float(v) for v in contact_in_b),
        interface_normal_in_a=normal_in_a,
        r_sum_nm=r_sum,
        baseline_overlap_nm=baseline_overlap_nm,
    )

    # When 2-fold symmetry is enabled, include the flipped crystal contact in the
    # per-pair overlap baseline so flipped binds settle without false clashes.
    if tol_two_fold and len(beads_a) > 0 and len(beads_b) > 0:
        pos_arr = np.asarray(rel_pos_nm, dtype=np.float64)
        q_rel_flip = _quat_mul_tuple(rel_quat_wxyz, flip_quat_wxyz)
        beads_b_flip_in_a = _quat_rotate_points(beads_b, q_rel_flip) + pos_arr
        dist_flip = np.linalg.norm(beads_a[:, None, :] - beads_b_flip_in_a[None, :, :], axis=2)
        ov_flip = np.maximum(0.0, r_sum - dist_flip).astype(np.float64)
        baseline_pair_overlap = np.maximum(baseline_pair_overlap, ov_flip)
        baseline_overlap_nm = float(baseline_pair_overlap.max()) if baseline_pair_overlap.size else 0.0

    # Partner's saved conformation index matching pose.uid (or -1 if absent).
    if partner_pose_index is None:
        if pose_uid and pose_uid in partner_shape.pose_uids:
            p_pose_idx = int(partner_shape.pose_uids.index(pose_uid))
        else:
            p_pose_idx = -1
    else:
        p_pose_idx = int(partner_pose_index)

    return DockSpec(
        pose_uid=pose_uid,
        anchor_type=int(anchor_type),
        partner_type=int(partner_type),
        partner_slot=partner_slot or partner_shape.puppet_id,
        rel_pos_nm=tuple(float(v) for v in rel_pos_nm),
        rel_quat_wxyz=tuple(float(v) for v in rel_quat_wxyz),
        patch_anchor_nm=tuple(float(v) for v in contact_in_a),
        patch_partner_nm=tuple(float(v) for v in contact_in_b),
        capture_offset_nm=tol_offset,
        capture_rotation_deg=tol_rot,
        two_fold_symmetry=tol_two_fold,
        ref_contact_ns=float(ref_contact_ns),
        baseline_overlap_nm=baseline_overlap_nm,
        baseline_pair_overlap=baseline_pair_overlap,
        flip_quat_wxyz=tuple(float(v) for v in flip_quat_wxyz),
        has_flip_quat=True,
        partner_pose_index=p_pose_idx,
    )


def rotation_error_deg(
    q_actual_wxyz: Tuple[float, float, float, float],
    q_target_wxyz: Tuple[float, float, float, float],
    two_fold_symmetry: bool = False,
    axis_local: Optional[np.ndarray] = None,
    flip_quat_wxyz: Optional[Tuple[float, float, float, float]] = None,
) -> float:
    """Full 3D rotation angle (degrees, including twist) between two unit quaternions."""
    qa = Quaternion(q_actual_wxyz).normalized()
    qt = Quaternion(q_target_wxyz).normalized()

    def _angle_deg(q1: Quaternion, q2: Quaternion) -> float:
        dot = min(1.0, max(-1.0, abs(float(q1.dot(q2)))))
        return math.degrees(2.0 * math.acos(dot))

    err = _angle_deg(qa, qt)
    if two_fold_symmetry:
        if flip_quat_wxyz is not None and Quaternion(flip_quat_wxyz).magnitude > 1e-6:
            q_flip = (qt @ Quaternion(flip_quat_wxyz).normalized()).normalized()
            err = min(err, _angle_deg(qa, q_flip))
        elif axis_local is not None and float(np.linalg.norm(axis_local)) >= 1e-6:
            ax = Vector(axis_local / float(np.linalg.norm(axis_local)))
            q_flip = (qt @ Quaternion(ax, math.pi)).normalized()
            err = min(err, _angle_deg(qa, q_flip))
        else:
            q_flip = (qt @ Quaternion(Vector((0.0, 0.0, 1.0)), math.pi)).normalized()
            err = min(err, _angle_deg(qa, q_flip))
    return float(err)


def evaluated_puppet_world_points_and_radii_nm(
    context,
    puppet_id: str,
    max_points: int = 1500,
) -> Tuple[np.ndarray, np.ndarray]:
    """Fast evaluated world-space ``(points_nm, radii_nm)`` sample for ``puppet_id``.

    Respects authored visibility and scales PointCloud radii by each instance's
    world linear mean scale factor.
    """
    from ..core import evaluated_bounds as ev_bounds

    _members, _o2m, owners = resolve_puppet_drawables(context, puppet_id)
    if not owners:
        return np.zeros((0, 3), dtype=np.float64), np.zeros((0,), dtype=np.float64)
    owner_names = {o.name for o in owners}
    pt_chunks = []
    rad_chunks = []
    for _name, world_bu, local_radii, linear in ev_bounds.evaluated_points(context, owner_names):
        if len(world_bu) > 0:
            scale_est = float(np.linalg.norm(linear, axis=1).mean())
            pt_chunks.append(world_bu * NM_PER_BU)
            rad_chunks.append(local_radii * scale_est * NM_PER_BU)
    if not pt_chunks:
        return np.zeros((0, 3), dtype=np.float64), np.zeros((0,), dtype=np.float64)
    pts = np.concatenate(pt_chunks, axis=0)
    rads = np.concatenate(rad_chunks, axis=0)
    n = len(pts)
    if n > max_points:
        step = max(1, n // max_points)
        pts = pts[::step][:max_points]
        rads = rads[::step][:max_points]
    return pts, rads


def evaluated_puppet_world_points_nm(context, puppet_id: str, max_points: int = 1500) -> np.ndarray:
    """Fast evaluated world-space point sample (nm) for ``puppet_id`` (for live Dock Edit checks)."""
    pts, _rads = evaluated_puppet_world_points_and_radii_nm(context, puppet_id, max_points=max_points)
    return pts


def compute_interface_clash_and_error(
    context,
    anchor_puppet_id: str,
    partner_puppet_id: str,
    saved_pose=None,
    tol_offset_nm: float = 0.55,
    tol_rot_deg: float = 45.0,
    two_fold: bool = False,
    clash_cutoff_nm: float = 0.22,
    dock_spec: Optional[DockSpec] = None,
) -> Dict[str, object]:
    """Compute live Dock Edit Mode diagnostics using the exact same scorer as the engine.

    Uses the saved interface patch and partner-local 2-fold dyad quaternion
    (``score_dock_transform`` + ``compute_two_fold_flip_quat``), accounts for
    PointCloud sphere radii in clash/clearance measurements, and explicitly reports
    missing geometry or comparison transforms instead of silently returning 0 error.

    Returns dict with keys: ``clashes``, ``min_dist_nm``, ``offset_nm``, ``rot_deg``,
    ``passes``, ``status``, ``contact_anchor_bu``, ``contact_partner_bu``,
    ``contact_normal_bu``, ``geometry_available``, ``steric_ok``, ``matched_flipped``,
    ``flip_quat_wxyz``.
    """
    scene = context.scene
    pts_a, rad_a = evaluated_puppet_world_points_and_radii_nm(context, anchor_puppet_id, max_points=900)
    pts_b, rad_b = evaluated_puppet_world_points_and_radii_nm(context, partner_puppet_id, max_points=900)

    clashes = 0
    min_dist_nm = 0.0
    contact_a_nm = np.zeros(3, dtype=np.float64)
    contact_b_nm = np.zeros(3, dtype=np.float64)
    normal_nm = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    flip_quat_wxyz: Tuple[float, float, float, float] = (1.0, 0.0, 0.0, 0.0)

    if len(pts_a) == 0 or len(pts_b) == 0:
        return {
            "clashes": 0,
            "min_dist_nm": 0.0,
            "offset_nm": 0.0,
            "rot_deg": 0.0,
            "passes": False,
            "geometry_available": False,
            "steric_ok": False,
            "matched_flipped": False,
            "flip_quat_wxyz": flip_quat_wxyz,
            "status": "Geometry unavailable — anchor or partner has no visible evaluated geometry",
            "contact_anchor_bu": Vector((0.0, 0.0, 0.0)),
            "contact_partner_bu": Vector((0.0, 0.0, 0.0)),
            "contact_normal_bu": Vector((0.0, 0.0, 1.0)),
        }

    # Chunked radius-aware surface-to-surface pairwise distances (exact for meshes & spheres).
    min_d_b = np.full(len(pts_b), math.inf, dtype=np.float64)
    nearest_a_for_b = np.zeros(len(pts_b), dtype=np.int64)
    chunk = 200
    for start in range(0, len(pts_b), chunk):
        sub_b = pts_b[start:start + chunk]
        sub_rb = rad_b[start:start + chunk]
        diff = sub_b[:, None, :] - pts_a[None, :, :]
        center_d = np.sqrt(np.einsum("bki,bki->bk", diff, diff))
        surf_d = center_d - sub_rb[:, None] - rad_a[None, :]
        idx_min = np.argmin(surf_d, axis=1)
        min_d_b[start:start + chunk] = surf_d[np.arange(len(sub_b)), idx_min]
        nearest_a_for_b[start:start + chunk] = idx_min

    min_dist_nm = float(min_d_b.min())
    clashes = int(np.sum(min_d_b < clash_cutoff_nm))
    steric_ok = clashes == 0

    # Live interface contact points & outward normal (anchor -> partner) for viewport overlay.
    best_b = int(np.argmin(min_d_b))
    best_a = int(nearest_a_for_b[best_b])
    close_mask = min_d_b <= (min_dist_nm + 0.35)
    if np.any(close_mask):
        contact_b_nm = pts_b[close_mask].mean(axis=0)
        contact_a_nm = pts_a[nearest_a_for_b[close_mask]].mean(axis=0)
    else:
        contact_b_nm = pts_b[best_b]
        contact_a_nm = pts_a[best_a]
    vec = contact_b_nm - contact_a_nm
    vnorm = float(np.linalg.norm(vec))
    if vnorm > 1e-6:
        normal_nm = vec / vnorm
    else:
        ca = pts_a.mean(axis=0)
        cb = pts_b.mean(axis=0)
        dv = cb - ca
        dn = float(np.linalg.norm(dv))
        normal_nm = dv / dn if dn > 1e-6 else np.array([0.0, 0.0, 1.0])

    # Compare live relative transform against saved dock pose using the unified scorer.
    ctrl_a = find_puppet_controller(scene, anchor_puppet_id)
    ctrl_b = find_puppet_controller(scene, partner_puppet_id)
    if ctrl_a is None or ctrl_b is None:
        return {
            "clashes": clashes,
            "min_dist_nm": min_dist_nm,
            "offset_nm": 0.0,
            "rot_deg": 0.0,
            "passes": False,
            "geometry_available": False,
            "steric_ok": steric_ok,
            "matched_flipped": False,
            "flip_quat_wxyz": flip_quat_wxyz,
            "status": "Puppet controller missing — cannot evaluate dock geometry",
            "contact_anchor_bu": Vector(contact_a_nm * BU_PER_NM),
            "contact_partner_bu": Vector(contact_b_nm * BU_PER_NM),
            "contact_normal_bu": Vector(normal_nm),
        }

    if dock_spec is None and saved_pose is None:
        return {
            "clashes": clashes,
            "min_dist_nm": min_dist_nm,
            "offset_nm": 0.0,
            "rot_deg": 0.0,
            "passes": False,
            "geometry_available": True,
            "steric_ok": steric_ok,
            "matched_flipped": False,
            "flip_quat_wxyz": flip_quat_wxyz,
            "status": "No saved dock pose available for comparison",
            "contact_anchor_bu": Vector(contact_a_nm * BU_PER_NM),
            "contact_partner_bu": Vector(contact_b_nm * BU_PER_NM),
            "contact_normal_bu": Vector(normal_nm),
        }

    # Construct centered rigid root frames matching build_puppet_shape / extract_dock_spec.
    ctrl_a_rigid = _rigid_matrix(ctrl_a.matrix_world)
    ctrl_b_rigid = _rigid_matrix(ctrl_b.matrix_world)
    loc_a_nm = np.array(ctrl_a_rigid.to_translation(), dtype=np.float64) * NM_PER_BU
    loc_b_nm = np.array(ctrl_b_rigid.to_translation(), dtype=np.float64) * NM_PER_BU
    rot_a_np = np.array(ctrl_a_rigid.to_3x3(), dtype=np.float64)
    rot_b_np = np.array(ctrl_b_rigid.to_3x3(), dtype=np.float64)

    pts_a_ctrl = (pts_a - loc_a_nm) @ rot_a_np
    pts_b_ctrl = (pts_b - loc_b_nm) @ rot_b_np
    c_a_ctrl_nm = pts_a_ctrl.mean(axis=0)
    c_b_ctrl_nm = pts_b_ctrl.mean(axis=0)
    pts_a_root = pts_a_ctrl - c_a_ctrl_nm
    pts_b_root = pts_b_ctrl - c_b_ctrl_nm

    root_to_ctrl_a = Matrix.Translation(Vector(-c_a_ctrl_nm * BU_PER_NM))
    root_to_ctrl_b = Matrix.Translation(Vector(-c_b_ctrl_nm * BU_PER_NM))

    live_rel_ctrl = ctrl_a_rigid.inverted() @ ctrl_b_rigid
    live_rel_root = root_to_ctrl_a @ live_rel_ctrl @ root_to_ctrl_b.inverted()
    live_loc_bu, live_quat, _ = _rigid_decompose(live_rel_root)
    live_pos_nm = (live_loc_bu[0] * NM_PER_BU, live_loc_bu[1] * NM_PER_BU, live_loc_bu[2] * NM_PER_BU)

    if dock_spec is not None:
        saved_pos_nm = dock_spec.rel_pos_nm
        saved_quat = dock_spec.rel_quat_wxyz
        patch_partner_nm = dock_spec.patch_partner_nm
        if dock_spec.has_flip_quat:
            flip_quat_wxyz = dock_spec.flip_quat_wxyz
        else:
            sub_a = _subsample_points(pts_a_root, max_points=120)
            sub_b = _subsample_points(pts_b_root, max_points=120)
            flip_quat_wxyz = compute_two_fold_flip_quat(
                sub_a, sub_b, saved_pos_nm, saved_quat, dock_spec.patch_anchor_nm, patch_partner_nm
            )
    else:
        saved_rel_ctrl = extract_pose_controller_relative(
            scene, saved_pose, anchor_puppet_id, partner_puppet_id
        )
        if saved_rel_ctrl is None:
            return {
                "clashes": clashes,
                "min_dist_nm": min_dist_nm,
                "offset_nm": 0.0,
                "rot_deg": 0.0,
                "passes": False,
                "geometry_available": True,
                "steric_ok": steric_ok,
                "matched_flipped": False,
                "flip_quat_wxyz": flip_quat_wxyz,
                "status": "Saved dock transform unavailable in pose",
                "contact_anchor_bu": Vector(contact_a_nm * BU_PER_NM),
                "contact_partner_bu": Vector(contact_b_nm * BU_PER_NM),
                "contact_normal_bu": Vector(normal_nm),
            }
        saved_rel_root = root_to_ctrl_a @ _rigid_matrix(saved_rel_ctrl) @ root_to_ctrl_b.inverted()
        s_loc_bu, saved_quat, _ = _rigid_decompose(saved_rel_root)
        saved_pos_nm = (s_loc_bu[0] * NM_PER_BU, s_loc_bu[1] * NM_PER_BU, s_loc_bu[2] * NM_PER_BU)

        # Compute invariant saved-dock contact patch & true 2-fold dyad from saved_rel_root
        # (never shifting with the user's live drag position!).
        sub_idx_a = np.arange(0, len(pts_a_root), max(1, len(pts_a_root) // 120))[:120]
        sub_idx_b = np.arange(0, len(pts_b_root), max(1, len(pts_b_root) // 120))[:120]
        sub_a = pts_a_root[sub_idx_a]
        sub_b = pts_b_root[sub_idx_b]
        sub_ra = rad_a[sub_idx_a]
        sub_rb = rad_b[sub_idx_b]

        saved_patch_a, saved_patch_b, saved_norm_a, _saved_dist = _compute_interface_patch(
            sub_a, sub_b, saved_pos_nm, saved_quat, rad_a=sub_ra, rad_b=sub_rb
        )
        patch_partner_nm = tuple(float(v) for v in saved_patch_b)
        flip_quat_wxyz = compute_two_fold_flip_quat(
            sub_a,
            sub_b,
            saved_pos_nm,
            saved_quat,
            tuple(float(v) for v in saved_patch_a),
            patch_partner_nm,
            interface_normal_in_a=saved_norm_a,
        )

    offset_nm, rot_deg, matched_flipped = score_dock_transform(
        live_pos_nm,
        live_quat,
        saved_pos_nm,
        saved_quat,
        patch_partner_nm,
        two_fold_symmetry=two_fold,
        flip_quat_wxyz=flip_quat_wxyz,
    )

    offset_ok = offset_nm <= tol_offset_nm + 1e-6
    rot_ok = rot_deg <= tol_rot_deg + 1e-6
    passes = offset_ok and rot_ok

    if passes:
        if steric_ok:
            status = f"{offset_nm:.2f} nm, {rot_deg:.0f} deg — Geometry passes"
        else:
            status = f"{offset_nm:.2f} nm, {rot_deg:.0f} deg — Geometry passes ({clashes} steric clashes)"
    elif not offset_ok and not rot_ok:
        status = (
            f"Would miss: offset {offset_nm:.2f} nm > {tol_offset_nm:.2f} nm, "
            f"rotation {rot_deg:.0f} deg > {tol_rot_deg:.0f} deg"
        )
    elif not offset_ok:
        status = f"Would miss: offset {offset_nm:.2f} nm > {tol_offset_nm:.2f} nm"
    else:
        status = f"Would miss: rotation {rot_deg:.0f} deg > {tol_rot_deg:.0f} deg"

    return {
        "clashes": clashes,
        "min_dist_nm": min_dist_nm,
        "offset_nm": offset_nm,
        "rot_deg": rot_deg,
        "passes": passes,
        "geometry_available": True,
        "steric_ok": steric_ok,
        "matched_flipped": matched_flipped,
        "flip_quat_wxyz": flip_quat_wxyz,
        "status": status,
        "contact_anchor_bu": Vector(contact_a_nm * BU_PER_NM),
        "contact_partner_bu": Vector(contact_b_nm * BU_PER_NM),
        "contact_normal_bu": Vector(normal_nm),
    }


# ---------------------------------------------------------------------------
# Flexible Linker Readiness Guard
# ---------------------------------------------------------------------------

def detect_cast_linkers(scene, cast_items=None) -> List[str]:
    """Detect active ``scene.pb2_linkers`` attached to any cast puppet and return warnings."""
    linkers = getattr(scene, "pb2_linkers", None)
    if not linkers:
        return []

    if cast_items is None:
        try:
            from . import props
            cast_items = props.settings(scene).cast
        except Exception:
            cast_items = ()

    cast_by_puppet: Dict[str, str] = {}
    for item in cast_items:
        if getattr(item, "is_derived_product", False):
            continue
        pid = getattr(item, "puppet_id", "") or ""
        if pid:
            cast_by_puppet[pid] = item.name or pid

    if not cast_by_puppet:
        return []

    warnings: List[str] = []
    seen = set()
    for linker in linkers:
        if not getattr(linker, "is_valid", True):
            continue
        l_pid = getattr(linker, "puppet_id", "") or ""
        if l_pid in cast_by_puppet:
            key = (l_pid, linker.name)
            if key in seen:
                continue
            seen.add(key)
            warnings.append(
                f"Puppet '{cast_by_puppet[l_pid]}' has active Flexible Linker '{linker.name}' — "
                f"per-agent dynamic linkers are not yet supported; remove or detach before baking."
            )
    return warnings
