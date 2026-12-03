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


@dataclass
class MemberSnapshot:
    """One articulated member of a puppet (chain, split domain, ligand, or morphset)."""

    member_index: int
    object_name: str
    slot_id: str
    pieces: List[FrozenPiece]
    local_points_bu: np.ndarray        # (K, 3) float64 in member frame (BU)
    local_radii_bu: np.ndarray         # (K,) float64 in member frame (BU)
    beads_in_member_nm: np.ndarray     # (M_m, 3) float64 in member frame (nm)
    snapshot_rel_to_ctrl: Matrix       # 4x4 BU transform of member relative to controller


@dataclass
class PuppetShape:
    """Complete evaluated shape, frozen drawables, and per-pose kinematics for one cast type."""

    puppet_id: str
    name: str
    controller_name: str
    root_to_ctrl: Matrix  # 4x4 rigid BU transform placing controller in centered agent root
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


def member_slot_id(obj, puppet_item=None, scene=None) -> str:
    """Derive a stable member slot identifier matching pose_props.PuppetTransform.slot_id."""
    if obj is None:
        return ""
    for key in ("pb_slot_id", "domain_id", "pb_morphset", "pb_hetero_id"):
        val = obj.get(key)
        if isinstance(val, str) and val:
            return val
    if scene is not None:
        for item in getattr(scene, "outliner_items", ()):
            if item.object_name == obj.name and item.item_type in ("DOMAIN", "CHAIN", "HETERO", "MORPHSET"):
                return item.item_id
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


@contextmanager
def temporary_unhide(context, objects: Iterable):
    """Temporarily make ``objects`` visible in viewport/view_layer for depsgraph evaluation."""
    view_layer = context.view_layer
    saved = []
    seen = set()
    for obj in objects:
        if obj is None or obj.name in seen:
            continue
        seen.add(obj.name)
        in_vl = obj.name in view_layer.objects
        was_hide_vp = bool(obj.hide_viewport)
        was_hide_get = bool(obj.hide_get(view_layer=view_layer)) if in_vl else False
        saved.append((obj, in_vl, was_hide_vp, was_hide_get))
        if was_hide_vp:
            obj.hide_viewport = False
        if in_vl and was_hide_get:
            obj.hide_set(False, view_layer=view_layer)
    try:
        view_layer.update()
        yield
    finally:
        for obj, in_vl, was_hide_vp, was_hide_get in saved:
            try:
                obj.hide_viewport = was_hide_vp
                if in_vl and obj.name in view_layer.objects:
                    obj.hide_set(was_hide_get, view_layer=view_layer)
            except ReferenceError:
                pass
        try:
            view_layer.update()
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

    with temporary_unhide(context, list(member_objects) + list(all_owner_objects)):
        dg = context.evaluated_depsgraph_get()
        member_inv_world = [m.matrix_world.inverted() for m in member_objects]

        for instance in dg.object_instances:
            obj = instance.object
            if not instance.show_self or obj.type not in ev_bounds.DRAWN_TYPES:
                continue
            owner = instance.parent.original if instance.is_instance else obj.original
            if owner.name not in owners:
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
                        frozen_datablocks.append(frozen)
                        is_pc = True
                elif obj.type == "MESH":
                    if len(obj.data.vertices) > 0:
                        local_pts = ev_bounds._local_points(obj)
                        frozen = obj.data.copy()
                        frozen.name = f".PB_SimMesh_{uuid.uuid4().hex[:6]}"
                        frozen[FROZEN_TAG] = True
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

            # Preserve OBJECT-linked material slots verbatim (Illustration shaders intact!).
            obj_slots = []
            for slot_idx, slot in enumerate(obj.material_slots):
                if slot.link == "OBJECT":
                    obj_slots.append((slot_idx, slot.material))

            pieces_per_member[m_idx].append(
                FrozenPiece(
                    data=frozen,
                    local_in_member=local_in_member,
                    object_material_slots=obj_slots,
                    is_pointcloud=is_pc,
                    source_name=owner.name,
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
    span_vec = pts.max(axis=0) - pts.min(axis=0)
    span_nm = float(np.linalg.norm(span_vec))

    if bead_radius_nm is None:
        if span_nm < SMALL_PROTEIN_SPAN_NM:
            bead_radius_nm = max(0.28, min(0.55, span_nm * 0.16))
        else:
            bead_radius_nm = max(0.45, min(1.10, span_nm / 9.5))

    if target_k is None:
        raw_k = int(round(max(span_nm, 0.5) / max(bead_radius_nm * 1.15, 0.2)))
        target_k = int(np.clip(raw_k, 4, 24))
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


def _match_member_transform(pose, puppet_id: str, obj_name: str, slot_id: str):
    """Find the non-controller PuppetTransform matching a puppet member (slot_id first)."""
    by_slot = None
    by_name = None
    for t in pose.transforms:
        if t.puppet_id != puppet_id or getattr(t, "is_controller", False):
            continue
        t_slot = getattr(t, "slot_id", "") or ""
        if slot_id and t_slot and t_slot == slot_id:
            by_slot = t
            break
        if t.object_name == obj_name and by_name is None:
            by_name = t
    return by_slot if by_slot is not None else by_name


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


def build_puppet_shape(
    context,
    puppet_id: str,
    pose_uids: Optional[Sequence[str]] = None,
    display_name: Optional[str] = None,
) -> PuppetShape:
    """Evaluate and freeze ``puppet_id`` once, then derive consistent per-pose beads & transforms."""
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

    pieces_per_member, pts_per_member_bu, rad_per_member_bu, frozen_dbs = snapshot_evaluated_members(
        context, member_objs, owner_to_member_idx, all_owners
    )

    try:
        ctrl_world = ctrl.matrix_world.copy() if ctrl is not None else Matrix.Identity(4)
        ctrl_inv = ctrl_world.inverted()
        ctrl_rot_4x4 = ctrl_world.to_quaternion().normalized().to_matrix().to_4x4()

        # Compute evaluated centroid of the puppet in world space at snapshot time.
        world_pts_list = []
        world_rad_list = []
        snapshot_rels: List[Matrix] = []
        for idx, obj in enumerate(member_objs):
            rel = ctrl_inv @ obj.matrix_world.copy()
            snapshot_rels.append(rel)
            if len(pts_per_member_bu[idx]) > 0:
                m = np.array(obj.matrix_world, dtype=np.float64)
                w_pts = pts_per_member_bu[idx] @ m[:3, :3].T + m[:3, 3]
                world_pts_list.append(w_pts)
                world_rad_list.append(rad_per_member_bu[idx])

        if world_pts_list:
            all_world_bu = np.concatenate(world_pts_list, axis=0)
            all_rad_bu = np.concatenate(world_rad_list, axis=0)
            centroid_world_bu = Vector(all_world_bu.mean(axis=0))
        else:
            all_world_bu = np.zeros((0, 3), dtype=np.float64)
            all_rad_bu = np.zeros((0,), dtype=np.float64)
            centroid_world_bu = ctrl_world.to_translation().copy()

        # Centered, unscaled root frame aligned with the controller's rotation.
        root_world_0 = Matrix.Translation(centroid_world_bu) @ ctrl_rot_4x4
        root_to_ctrl = root_world_0.inverted() @ ctrl_world

        # Evaluate overall span & bead budget on snapshot pose in centered root frame (nm).
        root_inv_np = np.array(root_world_0.inverted(), dtype=np.float64)
        if len(all_world_bu) > 0:
            all_root_nm = (all_world_bu @ root_inv_np[:3, :3].T + root_inv_np[:3, 3]) * NM_PER_BU
            all_rad_nm = all_rad_bu * NM_PER_BU
        else:
            all_root_nm = np.zeros((1, 3), dtype=np.float64)
            all_rad_nm = np.zeros((1,), dtype=np.float64)

        hydro_radius_nm = compute_hydro_radius_nm(all_root_nm, all_rad_nm)
        span_nm = float(np.linalg.norm(all_root_nm.max(axis=0) - all_root_nm.min(axis=0)))
        if span_nm < SMALL_PROTEIN_SPAN_NM:
            bead_radius_nm = max(0.28, min(0.55, span_nm * 0.16))
        else:
            bead_radius_nm = max(0.45, min(1.10, span_nm / 9.5))

        total_target_k = int(np.clip(round(max(span_nm, 0.5) / max(bead_radius_nm * 1.15, 0.2)), 4, 24))

        # Allocate beads per member proportional to evaluated point count so every pose
        # maintains an identical bead count M and exact 1-to-1 bead correspondence!
        member_counts = [len(p) for p in pts_per_member_bu]
        total_pts = max(1, sum(member_counts))
        non_empty_members = [i for i, c in enumerate(member_counts) if c > 0]
        if not non_empty_members:
            per_member_k = [1 if i == 0 else 0 for i in range(len(member_objs))]
        else:
            budget = max(total_target_k, len(non_empty_members))
            per_member_k = [0] * len(member_objs)
            for i in non_empty_members:
                per_member_k[i] = max(1, int(round(budget * (member_counts[i] / total_pts))))
            # Trim excess gently while keeping at least 1 bead per non-empty member.
            while sum(per_member_k) > max(24, len(non_empty_members)):
                largest = max(non_empty_members, key=lambda idx: per_member_k[idx])
                if per_member_k[largest] <= 1:
                    break
                per_member_k[largest] -= 1

        members: List[MemberSnapshot] = []
        for idx, obj in enumerate(member_objs):
            slot = member_slot_id(obj, puppet_item=puppet_item, scene=scene)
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
            elif k_m > 0:
                beads_m = np.zeros((1, 3), dtype=np.float64)
            else:
                beads_m = np.zeros((0, 3), dtype=np.float64)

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
                )
            )

        # Resolve list of poses to bake for this cast type.
        if pose_uids is None:
            resolved_poses = poses_for_puppet(scene, puppet_id)
            uid_list = [p.uid for p in resolved_poses]
        else:
            uid_list = list(pose_uids)

        if not uid_list:
            # Synthesize a single default pose from the live snapshot state.
            uid_list = [""]

        pose_member_transforms = []
        beads_per_pose: List[np.ndarray] = []

        for uid in uid_list:
            pose = find_pose_by_uid(scene, uid) if uid else None
            member_tf_list = []
            pose_bead_chunks = []
            for m in members:
                if pose is not None:
                    t = _match_member_transform(pose, puppet_id, m.object_name, m.slot_id)
                    rel_to_ctrl = _pose_transform_matrix(t) if t is not None else m.snapshot_rel_to_ctrl
                else:
                    rel_to_ctrl = m.snapshot_rel_to_ctrl
                mat_in_root = root_to_ctrl @ rel_to_ctrl
                member_tf_list.append(_rigid_decompose(mat_in_root))
                if len(m.beads_in_member_nm) > 0:
                    pose_bead_chunks.append(_transform_points_nm(m.beads_in_member_nm, mat_in_root))

            pose_member_transforms.append(member_tf_list)
            if pose_bead_chunks:
                beads_per_pose.append(np.concatenate(pose_bead_chunks, axis=0).astype(np.float64))
            else:
                beads_per_pose.append(np.zeros((1, 3), dtype=np.float64))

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
        i for i in member_indices if 0 <= int(i) < len(parent_shape.members)
    )
    if not valid_indices:
        raise ValueError(f"Split product '{name}' has no valid member indices.")

    sub_members = [parent_shape.members[i] for i in valid_indices]

    # Compute the product's own centered root frame from its subset points in pose 0.
    pts_in_parent_root_bu = []
    rad_in_parent_root_bu = []
    for sub_idx, orig_idx in enumerate(valid_indices):
        loc, quat, scale = parent_shape.pose_member_transforms[0][orig_idx]
        m_mat = Matrix.Translation(Vector(loc)) @ Quaternion(quat).to_matrix().to_4x4()
        s_mat = Matrix.Identity(4)
        s_mat[0][0], s_mat[1][1], s_mat[2][2] = scale
        m_mat = m_mat @ s_mat
        m_snap = sub_members[sub_idx]
        if len(m_snap.local_points_bu) > 0:
            mat_np = np.array(m_mat, dtype=np.float64)
            pts_in_parent_root_bu.append(m_snap.local_points_bu @ mat_np[:3, :3].T + mat_np[:3, 3])
            rad_in_parent_root_bu.append(m_snap.local_radii_bu)

    if pts_in_parent_root_bu:
        all_pts_bu = np.concatenate(pts_in_parent_root_bu, axis=0)
        all_rad_bu = np.concatenate(rad_in_parent_root_bu, axis=0)
        sub_center_in_parent_bu = Vector(all_pts_bu.mean(axis=0))
        hydro_nm = compute_hydro_radius_nm(all_pts_bu * NM_PER_BU, all_rad_bu * NM_PER_BU)
    else:
        sub_center_in_parent_bu = Vector((0.0, 0.0, 0.0))
        hydro_nm = max(0.45, parent_shape.hydro_radius_nm * 0.7)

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
            orig_mat = Matrix.Translation(Vector(loc)) @ Quaternion(quat).to_matrix().to_4x4()
            s_mat = Matrix.Identity(4)
            s_mat[0][0], s_mat[1][1], s_mat[2][2] = scale
            orig_mat = orig_mat @ s_mat

            mat_in_sub_root = inv_offset @ orig_mat
            member_tfs.append(_rigid_decompose(mat_in_sub_root))
            m_snap = sub_members[sub_idx]
            if len(m_snap.beads_in_member_nm) > 0:
                bead_chunks.append(_transform_points_nm(m_snap.beads_in_member_nm, mat_in_sub_root))

        pose_member_transforms.append(member_tfs)
        if bead_chunks:
            beads_per_pose.append(np.concatenate(bead_chunks, axis=0).astype(np.float64))
        else:
            beads_per_pose.append(np.zeros((1, 3), dtype=np.float64))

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

        # 3. Legacy fallback: reconstruct both controllers relative to their parent proteins.
        w_a = _controller_world_from_pose(scene, pose, anchor_puppet_id)
        w_b = _controller_world_from_pose(scene, pose, partner_puppet_id)
        if w_a is not None and w_b is not None:
            return w_a.inverted() @ w_b

    # 4. Live viewport fallback.
    ctrl_a = find_puppet_controller(scene, anchor_puppet_id)
    ctrl_b = find_puppet_controller(scene, partner_puppet_id)
    if ctrl_a is not None and ctrl_b is not None:
        return ctrl_a.matrix_world.inverted() @ ctrl_b.matrix_world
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
    rel_root = anchor_shape.root_to_ctrl @ rel_ctrl @ partner_shape.root_to_ctrl.inverted()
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
) -> DockSpec:
    """Build an authoritative ``DockSpec`` with patches and cached crystal baseline overlaps.

    ``patch_anchor_nm`` and ``patch_partner_nm`` represent the SAME interface contact
    midpoint expressed in anchor root space and partner root space respectively, so at
    the exact saved dock their world-space distance is 0.0 nm.
    """
    pose_uid = pose.uid if pose is not None else ""
    rel = extract_root_relative_transform(scene, pose, anchor_shape, partner_shape)
    if rel is None:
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

    pos_arr = np.array(rel_pos_nm, dtype=np.float64)
    beads_b_in_a = _quat_rotate_points(beads_b, rel_quat_wxyz) + pos_arr

    # Pairwise bead distances (M_A, M_B) in nm.
    diff = beads_a[:, None, :] - beads_b_in_a[None, :, :]
    dist = np.linalg.norm(diff, axis=2)

    r_sum = float(anchor_shape.bead_radius_nm + partner_shape.bead_radius_nm)
    baseline_pair_overlap = np.maximum(0.0, r_sum - dist).astype(np.float64)
    baseline_overlap_nm = float(baseline_pair_overlap.max()) if baseline_pair_overlap.size else 0.0

    # Closest opposing interface contact midpoint.
    if dist.size > 0:
        d_min = float(dist.min())
        cutoff = d_min + 0.65
        ia, ib = np.where(dist <= cutoff)
        if len(ia) == 0:
            flat_idx = int(np.argmin(dist))
            ia = np.array([flat_idx // dist.shape[1]])
            ib = np.array([flat_idx % dist.shape[1]])
        d_sel = dist[ia, ib]
        weights = np.exp(-((d_sel - d_min) / 0.35) ** 2)
        weights /= max(float(weights.sum()), 1e-12)
        mean_a = (beads_a[ia] * weights[:, None]).sum(axis=0)
        mean_b_in_a = (beads_b_in_a[ib] * weights[:, None]).sum(axis=0)
        contact_in_a = 0.5 * (mean_a + mean_b_in_a)
    else:
        contact_in_a = 0.5 * pos_arr

    # Express exact same contact point in partner root frame.
    q_inv = (rel_quat_wxyz[0], -rel_quat_wxyz[1], -rel_quat_wxyz[2], -rel_quat_wxyz[3])
    contact_in_b = _quat_rotate_points((contact_in_a - pos_arr)[None, :], q_inv)[0]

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
    )


def rotation_error_deg(
    q_actual_wxyz: Tuple[float, float, float, float],
    q_target_wxyz: Tuple[float, float, float, float],
    two_fold_symmetry: bool = False,
    axis_local: Optional[np.ndarray] = None,
) -> float:
    """Full 3D rotation angle (degrees, including twist) between two unit quaternions."""
    qa = Quaternion(q_actual_wxyz).normalized()
    qt = Quaternion(q_target_wxyz).normalized()

    def _angle_deg(q1: Quaternion, q2: Quaternion) -> float:
        dot = min(1.0, max(-1.0, abs(float(q1.dot(q2)))))
        return math.degrees(2.0 * math.acos(dot))

    err = _angle_deg(qa, qt)
    if two_fold_symmetry:
        if axis_local is None or float(np.linalg.norm(axis_local)) < 1e-6:
            # Check 180-degree flips about principal axes (palindromic duplex / C2 dimer).
            for axis in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)):
                q_flip = qt @ Quaternion(Vector(axis), math.pi)
                err = min(err, _angle_deg(qa, q_flip))
        else:
            ax = Vector(axis_local / float(np.linalg.norm(axis_local)))
            q_flip = qt @ Quaternion(ax, math.pi)
            err = min(err, _angle_deg(qa, q_flip))
    return float(err)


def evaluated_puppet_world_points_nm(context, puppet_id: str, max_points: int = 1500) -> np.ndarray:
    """Fast evaluated world-space point sample (nm) for ``puppet_id`` (for live Dock Edit checks)."""
    from ..core import evaluated_bounds as ev_bounds

    _members, _o2m, owners = resolve_puppet_drawables(context, puppet_id)
    if not owners:
        return np.zeros((0, 3), dtype=np.float64)
    owner_names = {o.name for o in owners}
    chunks = []
    for _name, world_bu, _radii, _lin in ev_bounds.evaluated_points(context, owner_names):
        if len(world_bu) > 0:
            chunks.append(world_bu * NM_PER_BU)
    if not chunks:
        return np.zeros((0, 3), dtype=np.float64)
    pts = np.concatenate(chunks, axis=0)
    return _subsample_points(pts, max_points=max_points)


def compute_interface_clash_and_error(
    context,
    anchor_puppet_id: str,
    partner_puppet_id: str,
    saved_pose=None,
    tol_offset_nm: float = 0.55,
    tol_rot_deg: float = 45.0,
    two_fold: bool = False,
    clash_cutoff_nm: float = 0.22,
) -> Dict[str, object]:
    """Compute live Dock Edit Mode diagnostics: interface clash count + acceptance readout.

    Returns dict with keys: ``clashes``, ``min_dist_nm``, ``offset_nm``, ``rot_deg``,
    ``passes``, ``status``, ``contact_anchor_bu``, ``contact_partner_bu``, ``contact_normal_bu``.
    """
    scene = context.scene
    pts_a = evaluated_puppet_world_points_nm(context, anchor_puppet_id, max_points=900)
    pts_b = evaluated_puppet_world_points_nm(context, partner_puppet_id, max_points=900)

    clashes = 0
    min_dist_nm = 0.0
    contact_a_nm = np.zeros(3, dtype=np.float64)
    contact_b_nm = np.zeros(3, dtype=np.float64)
    normal_nm = np.array([0.0, 0.0, 1.0], dtype=np.float64)

    if len(pts_a) > 0 and len(pts_b) > 0:
        # Chunked pairwise distance so memory stays small even for 900x900.
        min_d_b = np.full(len(pts_b), math.inf, dtype=np.float64)
        nearest_a_for_b = np.zeros(len(pts_b), dtype=np.int64)
        chunk = 200
        for start in range(0, len(pts_b), chunk):
            sub_b = pts_b[start:start + chunk]
            diff = sub_b[:, None, :] - pts_a[None, :, :]
            d2 = np.einsum("bki,bki->bk", diff, diff)
            idx_min = np.argmin(d2, axis=1)
            min_d_b[start:start + chunk] = np.sqrt(d2[np.arange(len(sub_b)), idx_min])
            nearest_a_for_b[start:start + chunk] = idx_min

        min_dist_nm = float(min_d_b.min())
        clashes = int(np.sum(min_d_b < clash_cutoff_nm))

        # Interface contact points & outward normal from anchor to partner.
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

    # Compare live relative controller transform against saved dock pose.
    offset_nm = 0.0
    rot_deg = 0.0
    ctrl_a = find_puppet_controller(scene, anchor_puppet_id)
    ctrl_b = find_puppet_controller(scene, partner_puppet_id)
    if ctrl_a is not None and ctrl_b is not None and saved_pose is not None:
        saved_rel = extract_pose_controller_relative(
            scene, saved_pose, anchor_puppet_id, partner_puppet_id
        )
        if saved_rel is not None:
            live_rel = ctrl_a.matrix_world.inverted() @ ctrl_b.matrix_world
            # Measure offset at the contact point (in anchor controller frame) when available.
            if len(pts_a) > 0 and len(pts_b) > 0:
                contact_mid_bu = Vector(0.5 * (contact_a_nm + contact_b_nm) * BU_PER_NM)
                contact_in_a = ctrl_a.matrix_world.inverted() @ contact_mid_bu
                # Where that same partner point would be under saved_rel:
                contact_in_b = live_rel.inverted() @ contact_in_a
                saved_contact_in_a = saved_rel @ contact_in_b
                offset_nm = float((contact_in_a - saved_contact_in_a).length) * NM_PER_BU
            else:
                offset_nm = float((live_rel.to_translation() - saved_rel.to_translation()).length) * NM_PER_BU

            q_live = live_rel.to_quaternion().normalized()
            q_saved = saved_rel.to_quaternion().normalized()
            rot_deg = rotation_error_deg(
                (q_live.w, q_live.x, q_live.y, q_live.z),
                (q_saved.w, q_saved.x, q_saved.y, q_saved.z),
                two_fold_symmetry=two_fold,
            )

    offset_ok = offset_nm <= tol_offset_nm + 1e-6
    rot_ok = rot_deg <= tol_rot_deg + 1e-6
    passes = offset_ok and rot_ok

    if passes:
        status = f"{offset_nm:.2f} nm, {rot_deg:.0f} deg — Geometry passes"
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
