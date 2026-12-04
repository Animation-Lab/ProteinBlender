"""Isolated, auto-framed, studio-lit thumbnail rendering for Pose Library cards.

Captures only the components belonging to a pose (puppet chains, split domains,
domain copies, bound ligands, flexible linkers, filament/assembly instances, and
Morphset display objects), chooses a clear orthographic viewpoint where every
major part is visible and tightly fills the frame, renders at 512x512 in an
isolated temporary scene using Blender's EEVEE engine (with Cycles CPU fallback),
and stores the packed result copy-on-write on ``ScenePose.thumbnail`` with a
matching 512x512 custom ``ImagePreview``.
"""

from __future__ import annotations

from contextlib import contextmanager
import logging
import math
import os
import sys
import tempfile
import uuid
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector

from . import evaluated_bounds as ev_bounds
from . import hetero_groups, lighting, morphsets

logger = logging.getLogger(__name__)

THUMBNAIL_RESOLUTION = 512
THUMBNAIL_FILL_TARGET = 0.88
_THUMB_TAG = "pb_pose_thumbnail"
_TEMP_SCENE_NAME = ".PB Pose Thumbnail"
_ILLUSTRATION_TAG = "pb_flat_illustration"
_SCORE_GRID = 64

# Re-entrant guard read by ProteinBlender's global app handlers so temporary
# thumbnail renders never trigger orphan purges, filament key resets, or color
# re-writes on the user's authoring scene.
_render_depth = 0


def is_thumbnail_rendering() -> bool:
    """True while an isolated pose thumbnail render is in progress."""
    return _render_depth > 0


@contextmanager
def thumbnail_rendering():
    """Re-entrant context manager marking an isolated thumbnail render."""
    global _render_depth
    _render_depth += 1
    try:
        yield
    finally:
        _render_depth -= 1


# ---------------------------------------------------------------------------
# Explicit pose membership resolution
# ---------------------------------------------------------------------------

def _is_helper_rig_object(obj: bpy.types.Object) -> bool:
    """True for bend-rig curves / control helpers that are not pose geometry."""
    for key in ("pb_bend_rig", "pb_bend_curve", "pb_bend_node",
                "pb_symmetry_bend_curve", "pb_dna_bend_curve", "pb_pivot_helper"):
        if obj.get(key):
            return True
    return False


def _resolve_morphset_display_objects(scene, root_obj) -> List[bpy.types.Object]:
    """Return the active display/output objects for a Morphset root.

    Resolves output-or-source *per member slot* so a partially shared Morphset
    (where one chain is driven by a keyed morph's output while another chain
    in the same morph is still drawn by its source object) keeps every visible
    member without doubling outputs and sources.
    """
    resolved: List[bpy.types.Object] = []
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


def _anchor_puppet(scene, puppet_ids: Sequence[str]):
    """``(puppet id, controller)`` of the anchor: the FIRST listed puppet
    that has a controller, else ``(first listed id or "", None)``."""
    by_id = {
        it.item_id: it
        for it in getattr(scene, "outliner_items", ())
        if it.item_type == "PUPPET"
    }
    ordered = list(dict.fromkeys(filter(None, puppet_ids)))
    for pid in ordered:
        item = by_id.get(pid)
        if item and item.controller_object_name:
            ctrl = bpy.data.objects.get(item.controller_object_name)
            if ctrl is not None:
                return pid, ctrl
    return (ordered[0] if ordered else ""), None


def _anchor_rotation(scene, puppet_ids: Sequence[str]) -> Matrix:
    """Orthonormal 3x3 world rotation of the anchor controller.

    The anchor is the pose's FIRST puppet (the one a complex pose docks its
    partners to), so a free-enzyme pose ``[EcoRV]`` and a complex pose
    ``[EcoRV, DNA]`` store their camera in the same controller's frame. Falls
    back to the next listed puppet that has a controller.
    """
    _pid, ctrl = _anchor_puppet(scene, puppet_ids)
    if ctrl is not None:
        return ctrl.matrix_world.to_quaternion().to_matrix()
    return Matrix.Identity(3)


def resolve_pose_members(
    context,
    puppet_ids: Iterable[str],
) -> Tuple[List[bpy.types.Object], Dict[str, str], Matrix]:
    """Resolve visible drawable objects belonging to ``puppet_ids``.

    Returns ``(objects, group_by_name, anchor_rot_3x3)`` where:
      - ``objects`` are unique drawable objects in ``context.scene`` that are
        currently visible in ``context.view_layer`` (authoring visibility;
        ``hide_render`` is intentionally ignored).
      - ``group_by_name`` maps each object's name to a logical member group ID
        used by the multi-view visibility scorer.
      - ``anchor_rot_3x3`` is the pure 3x3 world rotation of the deterministic
        anchor puppet controller (or identity if none exists).
    """
    from ..utils.chain_utils import get_puppet_member_objects
    from ..utils.scene_manager import ProteinBlenderScene

    scene = context.scene
    view_layer = context.view_layer
    scene_obj_names = set(scene.objects.keys())
    scene_manager = ProteinBlenderScene.get_instance()

    pids = [pid for pid in dict.fromkeys(puppet_ids) if pid]
    pid_set = set(pids)
    puppets_by_id = {
        it.item_id: it
        for it in getattr(scene, "outliner_items", ())
        if it.item_type == "PUPPET" and it.item_id in pid_set
    }

    candidates: List[bpy.types.Object] = []
    seen = set()
    group_by_name: Dict[str, str] = {}

    def _add(obj, group_id: str) -> None:
        if obj is None or obj.name in seen or obj.name not in scene_obj_names:
            return
        seen.add(obj.name)
        candidates.append(obj)
        group_by_name[obj.name] = group_id

    for pid in pids:
        puppet_item = puppets_by_id.get(pid)
        if puppet_item is None:
            continue
        member_objs = get_puppet_member_objects(scene, scene_manager, puppet_item)
        for obj in member_objs:
            if obj is None:
                continue
            if obj.get(morphsets.TAG):
                for disp in _resolve_morphset_display_objects(scene, obj):
                    _add(disp, f"morph:{disp.name}")
                    for lig in hetero_groups.ligands_on(disp):
                        _add(lig, f"ligand:{lig.name}")
            else:
                _add(obj, f"member:{obj.name}")
                # Collect attached ligands BEFORE filtering chain visibility so
                # visible ligands still appear if the user hid their host chain.
                for lig in hetero_groups.ligands_on(obj):
                    _add(lig, f"ligand:{lig.name}")

    # Include valid visible flexible linkers owned by any selected puppet.
    for linker in getattr(scene, "pb2_linkers", ()):
        if (linker.puppet_id in pid_set
                and getattr(linker, "is_valid", True)
                and getattr(linker, "is_visible", True)
                and linker.curve_object_name):
            curve_obj = scene.objects.get(linker.curve_object_name)
            if curve_obj is not None:
                _add(curve_obj, f"linker:{curve_obj.name}")

    visible_objects: List[bpy.types.Object] = []
    for obj in candidates:
        if obj.type not in ev_bounds.DRAWN_TYPES:
            continue
        if _is_helper_rig_object(obj):
            continue
        try:
            if not obj.visible_get(view_layer=view_layer):
                continue
        except RuntimeError:
            continue
        visible_objects.append(obj)

    anchor_rot = _anchor_rotation(scene, pids)
    return visible_objects, group_by_name, anchor_rot


# ---------------------------------------------------------------------------
# Frozen evaluated geometry snapshot (single depsgraph traversal)
# ---------------------------------------------------------------------------

def _unwrap_illustration_material(mat, cloned_materials: Dict[str, bpy.types.Material]):
    """If ``mat`` has an active PB flat-illustration bypass, return a private
    copy with the bypass turned off so studio lighting shades the thumbnail."""
    if mat is None or mat.node_tree is None:
        return mat
    bypass = next(
        (n for n in mat.node_tree.nodes if n.get(_ILLUSTRATION_TAG) == "bypass"),
        None,
    )
    if bypass is None or bypass.inputs[0].default_value <= 0.0:
        return mat
    cached = cloned_materials.get(mat.name)
    if cached is not None:
        return cached
    copy = mat.copy()
    copy.name = f".PB_ThumbMat_{uuid.uuid4().hex[:6]}"
    copy_bypass = next(
        (n for n in copy.node_tree.nodes if n.get(_ILLUSTRATION_TAG) == "bypass"),
        None,
    )
    if copy_bypass is not None:
        copy_bypass.inputs[0].default_value = 0.0
    cloned_materials[mat.name] = copy
    return copy


def _sanitize_datablock_materials(data, cloned_materials: Dict[str, bpy.types.Material]) -> None:
    if not hasattr(data, "materials"):
        return
    for idx in range(len(data.materials)):
        mat = data.materials[idx]
        unwrapped = _unwrap_illustration_material(mat, cloned_materials)
        if unwrapped is not None and unwrapped != mat:
            data.materials[idx] = unwrapped


def _extract_mesh_points(mesh: bpy.types.Mesh) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    count = len(mesh.vertices)
    if not count:
        return None
    pts = np.empty(count * 3, dtype=np.float64)
    mesh.vertices.foreach_get("co", pts)
    return pts.reshape(-1, 3), np.zeros(count, dtype=np.float64)


def _snapshot_evaluated_geometry(
    context,
    owners: set,
    group_by_name: Dict[str, str],
    temp_datablocks: List,
    cloned_materials: Dict[str, bpy.types.Material],
):
    """Freeze evaluated drawables and extract exact world points in one pass.

    Appends every newly created Mesh/PointCloud datablock to ``temp_datablocks``
    and every cloned material to ``cloned_materials`` as soon as it is created so
    the caller's ``finally`` block can release them even if an error happens
    mid-traversal.

    Note: ``obj.data.copy()`` on evaluated depsgraph instances yields ordinary
    non-evaluated ID datablocks whose material slots reference original materials
    (verified on Blender 5.0, 5.1, and 5.2), with no COW-pointer hazard.
    """
    context.view_layer.update()
    dg = context.evaluated_depsgraph_get()

    geom_cache = {}
    point_chunks = []
    frozen_entries = []

    for instance in dg.object_instances:
        obj = instance.object
        if not instance.show_self or obj.type not in ev_bounds.DRAWN_TYPES:
            continue
        owner = instance.parent.original if instance.is_instance else obj.original
        if owner.name not in owners:
            continue

        key = (obj.type, obj.data.as_pointer())
        if key not in geom_cache:
            frozen = None
            local_pts = None
            if obj.type == "POINTCLOUD":
                if len(obj.data.points) > 0:
                    local_pts = ev_bounds._local_points(obj)
                    frozen = obj.data.copy()
                    frozen.name = f".PB_ThumbPC_{uuid.uuid4().hex[:6]}"
                    temp_datablocks.append(frozen)
                    _sanitize_datablock_materials(frozen, cloned_materials)
            elif obj.type == "MESH":
                if len(obj.data.vertices) > 0:
                    local_pts = ev_bounds._local_points(obj)
                    frozen = obj.data.copy()
                    frozen.name = f".PB_ThumbMesh_{uuid.uuid4().hex[:6]}"
                    temp_datablocks.append(frozen)
                    _sanitize_datablock_materials(frozen, cloned_materials)
            else:
                try:
                    m = bpy.data.meshes.new_from_object(
                        obj, preserve_all_data_layers=True, depsgraph=dg)
                except RuntimeError:
                    m = None
                if m is not None:
                    if len(m.vertices) > 0:
                        m.name = f".PB_ThumbConv_{uuid.uuid4().hex[:6]}"
                        temp_datablocks.append(m)
                        local_pts = _extract_mesh_points(m)
                        _sanitize_datablock_materials(m, cloned_materials)
                        frozen = m
                    else:
                        bpy.data.meshes.remove(m)
            geom_cache[key] = (frozen, local_pts)

        frozen, local_pts = geom_cache[key]
        if frozen is None or local_pts is None:
            continue

        pts, radii = local_pts
        matrix_np = np.array(instance.matrix_world, dtype=np.float64)
        linear = matrix_np[:3, :3]
        world_pts = pts @ linear.T + matrix_np[:3, 3]
        finite = np.isfinite(world_pts).all(axis=1)
        if not finite.any():
            continue

        group_id = group_by_name.get(owner.name, f"member:{owner.name}")
        point_chunks.append((group_id, world_pts[finite], radii[finite], linear))

        # Preserve OBJECT-linked material slots (data.copy() only keeps DATA slots).
        obj_slots = []
        for idx, slot in enumerate(obj.material_slots):
            if slot.link == "OBJECT":
                mat = _unwrap_illustration_material(slot.material, cloned_materials)
                obj_slots.append((idx, mat))
        frozen_entries.append((frozen, instance.matrix_world.copy(), obj_slots))

    return point_chunks, frozen_entries


# ---------------------------------------------------------------------------
# Best-perspective camera selection & exact orthographic framing
# ---------------------------------------------------------------------------

def _normalize(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-12 else np.array([0.0, 0.0, 1.0], dtype=np.float64)


def _basis_from_forward(forward: np.ndarray, hint_up: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return orthonormal ``(right, up, forward)`` with ``right x up = -forward``."""
    f = _normalize(forward)
    u = hint_up - float(np.dot(hint_up, f)) * f
    if float(np.linalg.norm(u)) < 1e-6:
        for alt in (np.array([0.0, 1.0, 0.0]), np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0])):
            cand = alt - float(np.dot(alt, f)) * f
            if float(np.linalg.norm(cand)) >= 1e-4:
                u = cand
                break
    u = _normalize(u)
    # Camera looks along +f (= local -Z), so +Z = -f and right = cross(f, u).
    r = _normalize(np.cross(f, u))
    u = _normalize(np.cross(r, f))
    return r, u, f


def _canonical_up_sign(r: np.ndarray, u: np.ndarray, f: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Flip (r, u) by 180 deg if needed so ``u`` stays in a deterministic positive hemisphere."""
    if abs(u[2]) > 0.15:
        flip = u[2] < 0.0
    elif abs(u[1]) > 0.15:
        flip = u[1] < 0.0
    else:
        flip = u[0] < 0.0
    if flip:
        return -r, -u, f
    return r, u, f


def _fibonacci_directions(count: int = 36) -> List[np.ndarray]:
    golden = math.pi * (3.0 - math.sqrt(5.0))
    dirs = []
    for i in range(count):
        z = 1.0 - 2.0 * (i + 0.5) / count
        rad = math.sqrt(max(0.0, 1.0 - z * z))
        theta = golden * i
        dirs.append(np.array([math.cos(theta) * rad, math.sin(theta) * rad, z], dtype=np.float64))
    return dirs


def _sample_points_for_scoring(point_chunks, anchor_rot_np: np.ndarray, center_world: np.ndarray):
    """Build compact deterministic anchor-local samples for candidate scoring."""
    # 13 canonical directions in local space to always retain silhouette extremes.
    ext_dirs = np.array([
        [1, 0, 0], [0, 1, 0], [0, 0, 1],
        [1, 1, 0], [1, -1, 0], [1, 0, 1], [1, 0, -1], [0, 1, 1], [0, 1, -1],
        [1, 1, 1], [1, 1, -1], [1, -1, 1], [-1, 1, 1],
    ], dtype=np.float64)
    ext_dirs /= np.linalg.norm(ext_dirs, axis=1, keepdims=True)

    group_names = sorted({g for g, _, _, _ in point_chunks})
    group_index = {g: i for i, g in enumerate(group_names)}
    per_group_cap = max(300, min(2000, 12000 // max(1, len(group_names))))

    # Count total points per group first so striding is balanced across instances.
    group_totals = {g: 0 for g in group_names}
    for g, pts, _, _ in point_chunks:
        group_totals[g] += len(pts)

    sampled_pts = []
    sampled_rad = []
    sampled_grp = []

    for g, world_pts, local_radii, linear in point_chunks:
        n = len(world_pts)
        # Approximate scalar radius for fast 64x64 scoring (exact ellipsoid used in final fit).
        row_norms = np.linalg.norm(linear, axis=1)
        approx_scale = float(row_norms.mean())
        w_rad = local_radii * approx_scale

        pts_local = (world_pts - center_world) @ anchor_rot_np
        step = max(1, group_totals[g] // per_group_cap)
        idx = np.arange(0, n, step, dtype=np.int64)
        if step > 1 and n > 26:
            proj = pts_local @ ext_dirs.T
            ext_idx = np.concatenate([proj.argmax(axis=0), proj.argmin(axis=0)])
            idx = np.unique(np.concatenate([idx, ext_idx]))

        sampled_pts.append(pts_local[idx])
        sampled_rad.append(w_rad[idx])
        sampled_grp.append(np.full(len(idx), group_index[g], dtype=np.int32))

    return (
        np.concatenate(sampled_pts, axis=0),
        np.concatenate(sampled_rad, axis=0),
        np.concatenate(sampled_grp, axis=0),
        len(group_names),
    )


def _pca_local_axes(pts_local: np.ndarray) -> Optional[np.ndarray]:
    """Return 3x3 columns [e1, e2, e3] sorted descending by eigenvalue, or None."""
    if len(pts_local) < 3:
        return None
    centered = pts_local - pts_local.mean(axis=0)
    cov = (centered.T @ centered) / max(1, len(pts_local))
    evals, evecs = np.linalg.eigh(cov)
    order = np.argsort(evals)[::-1]
    evals = evals[order]
    evecs = evecs[:, order]
    if evals[0] <= 1e-12:
        return None
    # Deterministic sign convention on eigenvectors.
    for col in range(3):
        v = evecs[:, col]
        k = int(np.argmax(np.abs(v)))
        if v[k] < 0.0:
            evecs[:, col] = -v
    if np.linalg.det(evecs) < 0.0:
        evecs[:, 2] = -evecs[:, 2]
    return evecs


def _best_roll_basis(forward_loc: np.ndarray, pts_local: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Pick a clean roll for ``forward_loc`` (upright when compact, horizontal when elongated)."""
    r0, u0, f = _basis_from_forward(forward_loc, np.array([0.0, 0.0, 1.0], dtype=np.float64))
    r0, u0, f = _canonical_up_sign(r0, u0, f)

    if len(pts_local) < 3:
        return r0, u0, f

    x0 = pts_local @ r0
    y0 = pts_local @ u0
    xy = np.stack([x0 - x0.mean(), y0 - y0.mean()], axis=1)
    cov2 = (xy.T @ xy) / len(xy)
    ev2, evec2 = np.linalg.eigh(cov2)

    # When the 2D silhouette is clearly elongated (e.g. a filament or two
    # separated domains), align its major axis horizontally so it spans cleanly
    # left-to-right instead of sitting awkwardly tilted at 45 degrees.
    if ev2[1] > max(ev2[0] * 1.6, 1e-12):
        major = evec2[:, 1]
        ang = math.atan2(float(major[1]), float(major[0]))
        c, s = math.cos(ang), math.sin(ang)
        rr = c * r0 + s * u0
        uu = -s * r0 + c * u0
        rr, uu, _ = _canonical_up_sign(rr, uu, f)
        return rr, uu, f

    return r0, u0, f


# Precomputed disk offsets for vectorized 64x64 splat rasterization.
_DISK_OFFSETS = {}
for _rad_px in range(0, 4):
    _ox, _oy = [], []
    for _dy in range(-_rad_px, _rad_px + 1):
        for _dx in range(-_rad_px, _rad_px + 1):
            if _dx * _dx + _dy * _dy <= _rad_px * _rad_px + 0.25:
                _ox.append(_dx)
                _oy.append(_dy)
    _DISK_OFFSETS[_rad_px] = (np.array(_ox, dtype=np.int32), np.array(_oy, dtype=np.int32))


def _evaluate_candidate_metrics(
    r: np.ndarray,
    u: np.ndarray,
    f: np.ndarray,
    pts_local: np.ndarray,
    rad_local: np.ndarray,
    grp_local: np.ndarray,
    n_groups: int,
    total_var: float,
) -> Tuple[float, float, float, float]:
    """Compute ``(world_area, member_vis, spread_2d, elev_prior)`` on a 64x64 z-buffer."""
    G = _SCORE_GRID
    xs = pts_local @ r
    ys = pts_local @ u
    # Depth increases toward the camera (along -f).
    zs = -(pts_local @ f)

    x_min = float((xs - rad_local).min())
    x_max = float((xs + rad_local).max())
    y_min = float((ys - rad_local).min())
    y_max = float((ys + rad_local).max())
    width = max(x_max - x_min, 1e-6)
    height = max(y_max - y_min, 1e-6)
    span = max(width, height)
    scale = span / THUMBNAIL_FILL_TARGET

    cx = 0.5 * (x_min + x_max)
    cy = 0.5 * (y_min + y_max)

    ix = np.clip(((xs - cx) / scale + 0.5) * G, 0, G - 1).astype(np.int32)
    iy = np.clip(((ys - cy) / scale + 0.5) * G, 0, G - 1).astype(np.int32)
    pr = np.clip(np.rint((rad_local / scale) * G).astype(np.int32), 0, 3)

    # Sort back-to-front so frontmost points overwrite backmost in vectorized indexing.
    order = np.argsort(zs, kind="mergesort")
    ix = ix[order]
    iy = iy[order]
    pr = pr[order]
    grp = grp_local[order]

    owner_buf = np.full(G * G, -1, dtype=np.int32)
    own_counts = np.zeros(n_groups, dtype=np.int64) if n_groups > 1 else None

    unique_radii = np.unique(pr)
    if len(unique_radii) == 1:
        ox, oy = _DISK_OFFSETS[int(unique_radii[0])]
        sx = np.clip(ix[:, None] + ox[None, :], 0, G - 1)
        sy = np.clip(iy[:, None] + oy[None, :], 0, G - 1)
        flat = (sy * G + sx).ravel()
        vals = np.repeat(grp, len(ox))
        owner_buf[flat] = vals
        if own_counts is not None:
            pair_key = vals.astype(np.int64) * (G * G) + flat.astype(np.int64)
            uniq_pairs = np.unique(pair_key)
            uniq_grps = (uniq_pairs // (G * G)).astype(np.int32)
            own_counts = np.bincount(uniq_grps, minlength=n_groups)
    else:
        z_buf = np.full(G * G, -math.inf, dtype=np.float64)
        zs_s = zs[order]
        pair_chunks = [] if own_counts is not None else None
        for rad_val in unique_radii:
            sel = pr == rad_val
            ox, oy = _DISK_OFFSETS[int(rad_val)]
            sx = np.clip(ix[sel, None] + ox[None, :], 0, G - 1)
            sy = np.clip(iy[sel, None] + oy[None, :], 0, G - 1)
            flat = (sy * G + sx).ravel()
            z_rep = np.repeat(zs_s[sel], len(ox))
            g_rep = np.repeat(grp[sel], len(ox))
            if pair_chunks is not None:
                pair_chunks.append(g_rep.astype(np.int64) * (G * G) + flat.astype(np.int64))
            closer = z_rep >= z_buf[flat]
            if closer.any():
                f_c = flat[closer]
                z_buf[f_c] = z_rep[closer]
                owner_buf[f_c] = g_rep[closer]
        if pair_chunks:
            uniq_pairs = np.unique(np.concatenate(pair_chunks))
            uniq_grps = (uniq_pairs // (G * G)).astype(np.int32)
            own_counts = np.bincount(uniq_grps, minlength=n_groups)

    occupied = int(np.count_nonzero(owner_buf >= 0))
    # True visible silhouette area in world units^2 — rewards broadside views
    # and never gets tricked by zooming into an end-on foreshortened angle.
    pixel_size = scale / float(G)
    world_area = float(occupied) * (pixel_size * pixel_size)

    # Fraction of 3D point variance visible in the 2D image plane (anti-foreshortening).
    if total_var > 1e-12:
        spread_2d = float(np.var(xs) + np.var(ys)) / total_var
    else:
        spread_2d = 1.0

    # Per-member visibility: compare each major member's visible pixels against
    # its own isolated splatted footprint so ratios stay strictly in [0, 1].
    if n_groups > 1 and own_counts is not None:
        vis_counts = np.bincount(owner_buf[owner_buf >= 0], minlength=n_groups)
        total_own = int(own_counts.sum())
        min_major = max(3, int(0.02 * total_own))
        ratios = [
            min(1.0, float(vis_counts[g]) / float(own_counts[g]))
            for g in range(n_groups)
            if own_counts[g] >= min_major
        ]
        if len(ratios) >= 2:
            member_vis = 0.60 * min(ratios) + 0.40 * (sum(ratios) / len(ratios))
        elif len(ratios) == 1:
            member_vis = ratios[0]
        else:
            member_vis = 1.0
    else:
        member_vis = 1.0

    # Gentle elevation prior (~20 deg above local XY plane), avoiding poles/underneath.
    elev = float(-f[2])
    elev_prior = max(0.0, 1.0 - abs(elev - 0.35) / 0.85)

    return world_area, member_vis, spread_2d, elev_prior


def _choose_camera_frame(
    point_chunks,
    anchor_rot: Matrix,
    reference_view: Optional[Sequence[float]] = None,
):
    """Choose optimal orthographic camera orientation and exact tight fit.

    Returns dict with ``location``, ``rotation_matrix`` (3x3 world),
    ``local_view_quat`` (controller-local Quaternion), ``ortho_scale``,
    ``clip_start``, ``clip_end``, ``center``, ``radius``, ``right``, ``up``,
    ``forward``.
    """
    # Compute rough world center for numerical stability when subtracting origin.
    all_mins = np.min([pts.min(axis=0) for _, pts, _, _ in point_chunks], axis=0)
    all_maxs = np.max([pts.max(axis=0) for _, pts, _, _ in point_chunks], axis=0)
    rough_center = 0.5 * (all_mins + all_maxs)

    anchor_rot_np = np.array(anchor_rot, dtype=np.float64)
    pts_local, rad_local, grp_local, n_groups = _sample_points_for_scoring(
        point_chunks, anchor_rot_np, rough_center)
    total_var = float(np.var(pts_local, axis=0).sum()) if len(pts_local) > 1 else 0.0

    candidates: List[Tuple[np.ndarray, np.ndarray, np.ndarray]] = []
    has_ref = False
    if reference_view is not None and len(reference_view) == 4:
        q_ref = Quaternion(reference_view)
        if q_ref.magnitude > 1e-6:
            q_ref.normalize()
            m_ref = np.array(q_ref.to_matrix(), dtype=np.float64)
            # Blender camera looks along -Z, with +X right and +Y up.
            r_ref = _normalize(m_ref[:, 0])
            u_ref = _normalize(m_ref[:, 1])
            f_ref = _normalize(-m_ref[:, 2])
            candidates.append((r_ref, u_ref, f_ref))
            has_ref = True

    dir_list: List[np.ndarray] = []
    pca = _pca_local_axes(pts_local)
    if pca is not None:
        e1, e2, e3 = pca[:, 0], pca[:, 1], pca[:, 2]
        tilt = math.radians(22.0)
        ct, st = math.cos(tilt), math.sin(tilt)
        for sign in (1.0, -1.0):
            base = sign * e3
            dir_list.append(base)
            dir_list.append(_normalize(ct * base + st * e1))
            dir_list.append(_normalize(ct * base - st * e1))
            dir_list.append(_normalize(ct * base + st * e2))
            dir_list.append(_normalize(ct * base - st * e2))
    else:
        # Degenerate (single atom or colinear): fixed 3/4 view.
        dir_list.append(_normalize(np.array([-0.55, 0.75, -0.36], dtype=np.float64)))

    dir_list.extend(_fibonacci_directions(36))

    for d_loc in dir_list:
        r_loc, u_loc, f_loc = _best_roll_basis(d_loc, pts_local)
        candidates.append((r_loc, u_loc, f_loc))

    raw_metrics = [
        _evaluate_candidate_metrics(r, u, f, pts_local, rad_local, grp_local, n_groups, total_var)
        for (r, u, f) in candidates
    ]
    max_area = max((m[0] for m in raw_metrics), default=1.0)
    if max_area <= 1e-12:
        max_area = 1.0
    scores = [
        0.38 * (area / max_area) + 0.34 * vis + 0.20 * spread + 0.08 * elev
        for (area, vis, spread, elev) in raw_metrics
    ]

    best_idx = int(np.argmax(scores))
    # 5% consistency hysteresis: keep sibling pose's view unless clearly beaten.
    if has_ref and scores[best_idx] <= scores[0] * 1.05:
        best_idx = 0

    r_loc, u_loc, f_loc = candidates[best_idx]

    # Map winning local camera basis to world space via anchor_rot.
    r_w = _normalize(anchor_rot_np @ r_loc)
    u_w = _normalize(anchor_rot_np @ u_loc)
    f_w = _normalize(anchor_rot_np @ f_loc)
    # Re-orthogonalize cleanly.
    r_w = _normalize(np.cross(f_w, u_w))
    u_w = _normalize(np.cross(r_w, f_w))

    # Exact orthographic fit across ALL evaluated points + exact ellipsoid radii:
    # For sphere radius r and linear matrix A, support along unit axis a is r * ||A^T a||.
    x_min = y_min = z_min = math.inf
    x_max = y_max = z_max = -math.inf
    z_axis = -f_w  # camera +Z (points toward camera)

    for _grp, world_pts, local_radii, linear in point_chunks:
        reach_r = local_radii * float(np.linalg.norm(linear.T @ r_w))
        reach_u = local_radii * float(np.linalg.norm(linear.T @ u_w))
        reach_z = local_radii * float(np.linalg.norm(linear.T @ z_axis))

        px = world_pts @ r_w
        py = world_pts @ u_w
        pz = world_pts @ z_axis

        x_min = min(x_min, float((px - reach_r).min()))
        x_max = max(x_max, float((px + reach_r).max()))
        y_min = min(y_min, float((py - reach_u).min()))
        y_max = max(y_max, float((py + reach_u).max()))
        z_min = min(z_min, float((pz - reach_z).min()))
        z_max = max(z_max, float((pz + reach_z).max()))

    cx = 0.5 * (x_min + x_max)
    cy = 0.5 * (y_min + y_max)
    cz = 0.5 * (z_min + z_max)

    width = max(x_max - x_min, 1e-4)
    height = max(y_max - y_min, 1e-4)
    depth_span = max(z_max - z_min, 1e-4)

    ortho_scale = max(width, height) / THUMBNAIL_FILL_TARGET
    cam_target = Vector(r_w * cx + u_w * cy + z_axis * cz)

    # Place camera well in front of frontmost geometry, with subject-scaled clip planes.
    dist = depth_span * 2.5 + ortho_scale * 2.5
    cam_loc = cam_target + Vector(z_axis) * dist
    clip_start = max(1e-4, min(dist * 0.25, (dist - depth_span * 0.6) * 0.25))
    clip_end = dist + depth_span * 3.0 + ortho_scale * 4.0

    # Blender camera rotation matrix has columns [right, up, -forward].
    rot_world = Matrix((
        (r_w[0], u_w[0], z_axis[0]),
        (r_w[1], u_w[1], z_axis[1]),
        (r_w[2], u_w[2], z_axis[2]),
    ))
    rot_local = Matrix((
        (r_loc[0], u_loc[0], -f_loc[0]),
        (r_loc[1], u_loc[1], -f_loc[1]),
        (r_loc[2], u_loc[2], -f_loc[2]),
    ))
    radius = max(0.5 * math.sqrt(width * width + height * height + depth_span * depth_span), 0.01)

    return {
        "location": cam_loc,
        "rotation_matrix": rot_world,
        "local_view_quat": rot_local.to_quaternion(),
        "ortho_scale": float(ortho_scale),
        "clip_start": float(clip_start),
        "clip_end": float(clip_end),
        "center": cam_target,
        "radius": float(radius),
        "right": Vector(r_w),
        "up": Vector(u_w),
        "forward": Vector(f_w),
    }


# ---------------------------------------------------------------------------
# Isolated temporary-scene EEVEE renderer (with Cycles CPU fallback)
# ---------------------------------------------------------------------------

def _configure_temp_scene_engine(tmp_scene, engine: str, resolution: int) -> None:
    tmp_scene.render.engine = engine
    tmp_scene.render.resolution_x = resolution
    tmp_scene.render.resolution_y = resolution
    tmp_scene.render.resolution_percentage = 100
    tmp_scene.render.film_transparent = True
    tmp_scene.render.use_compositing = False
    tmp_scene.render.use_sequencer = False
    if hasattr(tmp_scene.render, "use_stamp"):
        tmp_scene.render.use_stamp = False
    tmp_scene.render.image_settings.file_format = "PNG"
    tmp_scene.render.image_settings.color_mode = "RGBA"
    tmp_scene.render.image_settings.color_depth = "8"

    # Standard color management keeps molecular colors vivid and faithful.
    vs = tmp_scene.view_settings
    try:
        vs.view_transform = "Standard"
        vs.look = "None"
    except TypeError:
        pass
    vs.exposure = 0.0
    vs.gamma = 1.0

    if engine == "BLENDER_EEVEE":
        eevee = tmp_scene.eevee
        if hasattr(eevee, "taa_render_samples"):
            eevee.taa_render_samples = 16
        if hasattr(eevee, "use_raytracing"):
            eevee.use_raytracing = False
        if hasattr(eevee, "use_shadows"):
            eevee.use_shadows = True
    elif engine == "CYCLES":
        cycles = tmp_scene.cycles
        cycles.device = "CPU"
        cycles.samples = 8
        if hasattr(cycles, "use_denoising"):
            cycles.use_denoising = False


def _has_shear(matrix_world: Matrix) -> bool:
    """True when ``matrix_world``'s 3x3 linear part has non-orthogonal columns."""
    lin = np.array(matrix_world.to_3x3(), dtype=np.float64)
    norms = np.linalg.norm(lin, axis=0)
    if (norms < 1e-8).any():
        return False
    unit = lin / norms[None, :]
    gram = unit.T @ unit - np.eye(3)
    return float(np.max(np.abs(gram))) > 1e-4


@contextmanager
def _preserve_render_slot():
    """Redirect thumbnail renders into a dedicated Render Result slot so the
    user's currently viewed slot is never overwritten."""
    rr = bpy.data.images.get("Render Result")
    if rr is None or not hasattr(rr, "render_slots"):
        yield
        return
    prev_idx = rr.render_slots.active_index
    tmp_slot = next((s for s in rr.render_slots if s.name == ".PB_ThumbSlot"), None)
    if tmp_slot is None:
        tmp_slot = rr.render_slots.new(name=".PB_ThumbSlot")
    rr.render_slots.active = tmp_slot
    try:
        yield
    finally:
        try:
            rr.render_slots.active_index = prev_idx
        except (ReferenceError, AttributeError, IndexError):
            pass


def _preferred_render_engines() -> Tuple[str, ...]:
    """Return render engines in priority order for thumbnail capture.

    In headless Linux ``--background`` sessions, EEVEE either aborts the
    process with SIGABRT (when no display server exists) or falls back to CPU
    software OpenGL (llvmpipe under Xvfb, ~25-30s per 512px thumbnail). Cycles
    CPU renders the same thumbnail in ~1s with no GPU/display dependency.
    Interactive GUI sessions (and Windows/macOS) continue to prefer EEVEE.
    """
    override = os.environ.get("PB_THUMBNAIL_ENGINE", "").strip().upper()
    if override in ("CYCLES", "BLENDER_EEVEE"):
        return (override,)
    if sys.platform.startswith("linux") and bpy.app.background:
        return ("CYCLES",)
    return ("BLENDER_EEVEE", "CYCLES")


def _render_to_rgba(context, tmp_scene, png_path: str, resolution: int) -> np.ndarray:
    """Render ``tmp_scene`` to ``png_path`` and load as ``(H, W, 4)`` float32."""
    tmp_scene.render.filepath = png_path
    engines = _preferred_render_engines()
    last_exc = None
    with _preserve_render_slot():
        for eng in engines:
            try:
                _configure_temp_scene_engine(tmp_scene, eng, resolution)
                with context.temp_override(scene=tmp_scene, view_layer=tmp_scene.view_layers[0]):
                    res = bpy.ops.render.render(write_still=True, scene=tmp_scene.name)
                if "FINISHED" in res and os.path.isfile(png_path):
                    last_exc = None
                    break
                last_exc = RuntimeError(f"{eng} render returned {res}")
            except Exception as exc:
                last_exc = exc
                logger.warning("Pose thumbnail render with %s failed: %s", eng, exc)
    if last_exc is not None:
        raise last_exc

    tmp_img = bpy.data.images.load(png_path, check_existing=False)
    try:
        w, h = tmp_img.size
        buf = np.empty(w * h * 4, dtype=np.float32)
        tmp_img.pixels.foreach_get(buf)
        return buf.reshape(h, w, 4)
    finally:
        bpy.data.images.remove(tmp_img)


def _build_pointcloud_sphere_group(material, temp_node_groups: List) -> bpy.types.NodeTree:
    """Build a tiny temporary GN tree that instances smooth icospheres on a PointCloud.

    Registers the new node group in ``temp_node_groups`` immediately upon
    allocation so ``finally`` cleans it up even if wiring fails.
    """
    ng = bpy.data.node_groups.new(f".PB_ThumbSpheres_{uuid.uuid4().hex[:6]}", "GeometryNodeTree")
    temp_node_groups.append(ng)
    ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")

    # Create all nodes BEFORE taking any references (CLAUDE.md reallocation rule).
    ng.nodes.new("NodeGroupInput").name = "GI"
    ng.nodes.new("NodeGroupOutput").name = "GO"
    ng.nodes.new("GeometryNodeMeshIcoSphere").name = "ICO"
    ng.nodes.new("GeometryNodeSetShadeSmooth").name = "SMOOTH"
    ng.nodes.new("GeometryNodeInputRadius").name = "RAD"
    ng.nodes.new("GeometryNodeInstanceOnPoints").name = "IOP"
    if material is not None:
        ng.nodes.new("GeometryNodeSetMaterial").name = "MAT"

    nodes = ng.nodes
    links = ng.links
    nodes["ICO"].inputs["Radius"].default_value = 1.0
    nodes["ICO"].inputs["Subdivisions"].default_value = 2

    links.new(nodes["ICO"].outputs["Mesh"], nodes["SMOOTH"].inputs["Geometry"])
    links.new(nodes["GI"].outputs["Geometry"], nodes["IOP"].inputs["Points"])
    links.new(nodes["SMOOTH"].outputs["Geometry"], nodes["IOP"].inputs["Instance"])
    links.new(nodes["RAD"].outputs["Radius"], nodes["IOP"].inputs["Scale"])
    if material is not None:
        nodes["MAT"].inputs["Material"].default_value = material
        links.new(nodes["IOP"].outputs["Instances"], nodes["MAT"].inputs["Geometry"])
        links.new(nodes["MAT"].outputs["Geometry"], nodes["GO"].inputs["Geometry"])
    else:
        links.new(nodes["IOP"].outputs["Instances"], nodes["GO"].inputs["Geometry"])
    return ng


def render_pose_thumbnail_rgba(
    context,
    puppet_ids: Sequence[str],
    reference_view: Optional[Sequence[float]] = None,
    resolution: int = THUMBNAIL_RESOLUTION,
) -> Tuple[np.ndarray, Quaternion]:
    """Render an isolated transparent RGBA pose thumbnail at ``resolution``.

    Returns ``(rgba, local_view_quat)`` where ``rgba`` is ``(H, W, 4)`` float32
    in sRGB display encoding (bottom-to-top rows matching ``Image.pixels``) and
    ``local_view_quat`` is the chosen camera rotation in the anchor controller's
    local frame.
    """
    if hasattr(bpy.app, "is_job_running") and bpy.app.is_job_running("RENDER"):
        raise RuntimeError("A render job is already running")

    visible_objects, group_by_name, anchor_rot = resolve_pose_members(context, puppet_ids)
    if not visible_objects:
        raise ValueError("No visible objects found for the pose's puppets")

    owners = {obj.name for obj in visible_objects}
    temp_datablocks: List = []
    cloned_materials: Dict[str, bpy.types.Material] = {}
    tmp_scene = None
    tmp_objects = []
    cam_data = None
    light_datablocks = []
    tmp_world = None
    temp_node_groups = []

    try:
        point_chunks, frozen_entries = _snapshot_evaluated_geometry(
            context, owners, group_by_name, temp_datablocks, cloned_materials)
        if not point_chunks or not frozen_entries:
            raise ValueError("Pose objects evaluated to empty geometry")

        cam_spec = _choose_camera_frame(point_chunks, anchor_rot, reference_view=reference_view)

        with thumbnail_rendering():
            tmp_scene = bpy.data.scenes.new(_TEMP_SCENE_NAME)
            # Copy timing as properties (NEVER frame_set, which fires handlers).
            tmp_scene.frame_current = context.scene.frame_current
            tmp_scene.frame_subframe = context.scene.frame_subframe
            tmp_scene.render.fps = context.scene.render.fps
            tmp_scene.render.fps_base = context.scene.render.fps_base

            # Populate frozen geometry objects (register each immediately on allocation).
            pc_groups_by_mat = {}
            for idx, (frozen_data, matrix_world, obj_slots) in enumerate(frozen_entries):
                use_data = frozen_data
                use_matrix = matrix_world
                if isinstance(frozen_data, bpy.types.Mesh) and _has_shear(matrix_world):
                    # Assigning a sheared matrix to an unparented object decomposes
                    # and drops the shear; bake the affine transform into a private mesh.
                    baked = frozen_data.copy()
                    baked.name = f".PB_ThumbShear_{idx}_{uuid.uuid4().hex[:4]}"
                    temp_datablocks.append(baked)
                    baked.transform(matrix_world)
                    use_data = baked
                    use_matrix = Matrix.Identity(4)

                o_new = bpy.data.objects.new(f".PB_ThumbObj_{idx}", use_data)
                tmp_objects.append(o_new)
                o_new.matrix_world = use_matrix
                for slot_idx, mat in obj_slots:
                    if slot_idx < len(o_new.material_slots):
                        o_new.material_slots[slot_idx].link = "OBJECT"
                        o_new.material_slots[slot_idx].material = mat
                if isinstance(use_data, bpy.types.PointCloud):
                    eff_mat = None
                    for slot_idx, mat in obj_slots:
                        if slot_idx == 0 and mat is not None:
                            eff_mat = mat
                            break
                    if eff_mat is None and len(use_data.materials) > 0:
                        eff_mat = use_data.materials[0]
                    mat_key = eff_mat.name if eff_mat is not None else ""
                    if mat_key not in pc_groups_by_mat:
                        pc_groups_by_mat[mat_key] = _build_pointcloud_sphere_group(
                            eff_mat, temp_node_groups)
                    mod = o_new.modifiers.new("PB_ThumbSpheres", "NODES")
                    mod.node_group = pc_groups_by_mat[mat_key]
                tmp_scene.collection.objects.link(o_new)

            # Orthographic camera fitted to the pose.
            cam_data = bpy.data.cameras.new(".PB_ThumbCam")
            cam_data.type = "ORTHO"
            cam_data.ortho_scale = cam_spec["ortho_scale"]
            cam_data.clip_start = cam_spec["clip_start"]
            cam_data.clip_end = cam_spec["clip_end"]
            cam_obj = bpy.data.objects.new(".PB_ThumbCam", cam_data)
            cam_obj.location = cam_spec["location"]
            cam_obj.rotation_euler = cam_spec["rotation_matrix"].to_euler()
            tmp_scene.collection.objects.link(cam_obj)
            tmp_objects.append(cam_obj)
            tmp_scene.camera = cam_obj

            # Studio 4-light rig aligned to our thumbnail camera.
            cam_rot_quat = cam_spec["rotation_matrix"].to_quaternion()
            rig_lights, ambient_strength = lighting.rig_layout(
                cam_spec["center"],
                cam_spec["radius"],
                cam_rot_quat,
                preset="STUDIO",
                brightness=0.82,
            )
            for spec in rig_lights:
                ld = bpy.data.lights.new(f".PB_Thumb_{spec['role']}", "AREA")
                ld.shape = "DISK"
                ld.normalize = True
                ld.color = (1.0, 1.0, 1.0)
                ld.energy = spec["energy"]
                ld.size = spec["size"]
                ld.use_shadow = spec["use_shadow"]
                ld.specular_factor = spec["specular_factor"]
                light_datablocks.append(ld)
                lo = bpy.data.objects.new(f".PB_Thumb_{spec['role']}", ld)
                lo.location = spec["location"]
                lo.rotation_euler = spec["rotation"]
                tmp_scene.collection.objects.link(lo)
                tmp_objects.append(lo)

            # Private neutral ambient world (create all nodes before linking per CLAUDE.md).
            tmp_world = bpy.data.worlds.new(".PB_ThumbWorld")
            nodes = tmp_world.node_tree.nodes
            nodes.clear()
            nodes.new("ShaderNodeBackground").name = "PB_Thumb_BG"
            nodes.new("ShaderNodeOutputWorld").name = "PB_Thumb_Out"
            bg = nodes["PB_Thumb_BG"]
            out = nodes["PB_Thumb_Out"]
            bg.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
            bg.inputs["Strength"].default_value = ambient_strength
            tmp_world.node_tree.links.new(bg.outputs[0], out.inputs["Surface"])
            tmp_scene.world = tmp_world

            with tempfile.TemporaryDirectory(prefix="pb_thumb_") as tmp_dir:
                png_path = os.path.join(tmp_dir, "thumb.png")
                rgba = _render_to_rgba(context, tmp_scene, png_path, resolution)

                # Validate foreground and perform a one-shot alpha-bbox self-check
                # if rendered pixels clip an edge or leave excessive whitespace.
                mask = rgba[..., 3] > 0.05
                if not mask.any():
                    raise RuntimeError("Rendered pose thumbnail contained no visible foreground pixels")
                ys, xs = np.nonzero(mask)
                x0, x1 = int(xs.min()), int(xs.max())
                y0, y1 = int(ys.min()), int(ys.max())
                h, w = mask.shape
                span = max(x1 - x0 + 1, y1 - y0 + 1) / float(max(w, h))
                min_margin = min(x0, w - 1 - x1, y0, h - 1 - y1)
                if min_margin < 3 or span < 0.80 or span > 0.93:
                    dx_norm = (0.5 * (x0 + x1 + 1) / float(w)) - 0.5
                    dy_norm = (0.5 * (y0 + y1 + 1) / float(h)) - 0.5
                    cur_scale = cam_data.ortho_scale
                    cam_obj.location = (
                        cam_obj.location
                        + cam_spec["right"] * (dx_norm * cur_scale)
                        + cam_spec["up"] * (dy_norm * cur_scale)
                    )
                    if min_margin < 3:
                        new_scale = cur_scale * max(1.12, span / THUMBNAIL_FILL_TARGET)
                    else:
                        new_scale = cur_scale * (span / THUMBNAIL_FILL_TARGET)
                    cam_data.ortho_scale = max(new_scale, 1e-4)
                    rgba = _render_to_rgba(context, tmp_scene, png_path, resolution)
                    if not (rgba[..., 3] > 0.05).any():
                        raise RuntimeError("Corrective pose thumbnail render was empty")

            return rgba, cam_spec["local_view_quat"]
    finally:
        with thumbnail_rendering():
            for o in tmp_objects:
                if o is not None and o.name in bpy.data.objects:
                    bpy.data.objects.remove(o, do_unlink=True)
            if cam_data is not None and cam_data.name in bpy.data.cameras:
                bpy.data.cameras.remove(cam_data)
            for ld in light_datablocks:
                if ld is not None and ld.name in bpy.data.lights:
                    bpy.data.lights.remove(ld)
            if tmp_world is not None and tmp_world.name in bpy.data.worlds:
                bpy.data.worlds.remove(tmp_world)
            for data in temp_datablocks:
                if data is None:
                    continue
                if isinstance(data, bpy.types.PointCloud) and data.name in bpy.data.pointclouds:
                    bpy.data.pointclouds.remove(data)
                elif isinstance(data, bpy.types.Mesh) and data.name in bpy.data.meshes:
                    bpy.data.meshes.remove(data)
            for mat in cloned_materials.values():
                if mat is not None and mat.name in bpy.data.materials:
                    bpy.data.materials.remove(mat)
            for ng in temp_node_groups:
                if ng is not None and ng.name in bpy.data.node_groups:
                    bpy.data.node_groups.remove(ng)
            if tmp_scene is not None and tmp_scene.name in bpy.data.scenes:
                bpy.data.scenes.remove(tmp_scene)


# ---------------------------------------------------------------------------
# Backdrop & restrained outer silhouette compositing
# ---------------------------------------------------------------------------

def composite_thumbnail(rgba: np.ndarray) -> np.ndarray:
    """Composite transparent sRGB RGBA onto a neutral studio backdrop.

    The backdrop and ~1px outer contour are strictly neutral gray (R == G == B)
    so molecular colors remain unbiased and both bright and dark structures stand
    out clearly inside Blender's dark Properties panel.
    """
    rgba = np.clip(np.asarray(rgba, dtype=np.float32), 0.0, 1.0)
    h, w, _ = rgba.shape

    # Soft vertical neutral studio gradient (row 0 = bottom, row h-1 = top).
    # Mid-slate neutral gray (R == G == B) separates clearly from Blender's dark
    # Properties box while keeping dark structures and the subtle outer contour legible.
    t = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    bg_srgb = 0.24 + 0.08 * t  # ~#3D3D3D -> #525252
    bg_lin = np.power(bg_srgb, 2.2)
    bg_rgb_lin = np.broadcast_to(bg_lin[..., None], (h, w, 3)).copy()

    alpha = rgba[..., 3]
    fg_lin = np.power(rgba[..., :3], 2.2)

    # Restrained ~1px outer contour around opaque-ish silhouettes only so thin
    # linkers and translucent ligands stay sharp.
    padded = np.pad(alpha, 1, mode="constant", constant_values=0.0)
    dilated = np.maximum.reduce([
        padded[0:h, 1:w + 1],
        padded[2:h + 2, 1:w + 1],
        padded[1:h + 1, 0:w],
        padded[1:h + 1, 2:w + 2],
        padded[0:h, 0:w] * 0.7,
        padded[0:h, 2:w + 2] * 0.7,
        padded[2:h + 2, 0:w] * 0.7,
        padded[2:h + 2, 2:w + 2] * 0.7,
    ])
    edge = np.clip((dilated - alpha) * np.clip((dilated - 0.25) / 0.35, 0.0, 1.0), 0.0, 1.0)
    outline_alpha = edge * 0.55
    outline_lin = 0.008  # dark neutral charcoal in linear space

    # Composite outline over backdrop, then foreground over that.
    base_lin = bg_rgb_lin * (1.0 - outline_alpha[..., None]) + outline_lin * outline_alpha[..., None]
    out_lin = fg_lin * alpha[..., None] + base_lin * (1.0 - alpha[..., None])
    out_srgb = np.power(np.clip(out_lin, 0.0, 1.0), 1.0 / 2.2)

    result = np.empty((h, w, 4), dtype=np.float32)
    result[..., :3] = out_srgb
    result[..., 3] = 1.0
    return result


# ---------------------------------------------------------------------------
# Copy-on-write Image storage, cleanup, and legacy migration
# ---------------------------------------------------------------------------

def _remove_if_unused(img: Optional[bpy.types.Image]) -> None:
    """Remove an addon-owned thumbnail Image once no pose references it."""
    if img is None:
        return
    try:
        name = img.name
    except ReferenceError:
        return
    if name not in bpy.data.images:
        return
    if not (img.get(_THUMB_TAG) or name.startswith(".PB Pose Thumb ")):
        return
    if img.users == 0:
        bpy.data.images.remove(img)


def _create_packed_thumbnail_image(uid: str, pixels_hwc4: np.ndarray) -> bpy.types.Image:
    """Create a fresh packed 512x512 Image with custom 512x512 ImagePreview."""
    h, w, _ = pixels_hwc4.shape
    flat = np.ascontiguousarray(pixels_hwc4, dtype=np.float32).ravel()
    img_name = f".PB Pose Thumb {uid[:8]}_{uuid.uuid4().hex[:6]}"
    img = bpy.data.images.new(name=img_name, width=w, height=h, alpha=True)
    try:
        img[_THUMB_TAG] = True
        try:
            img.colorspace_settings.name = "sRGB"
        except (AttributeError, TypeError):
            pass
        img.pixels.foreach_set(flat)
        img.pack()

        # Populate custom full-resolution UI preview BEFORE publishing the Image so
        # Blender's icon preview job honors PRV_USER_EDITED and never caps at 256px.
        pv = img.preview_ensure()
        if pv is not None:
            pv.image_size = (w, h)
            pv.image_pixels_float.foreach_set(flat)
        return img
    except Exception:
        if img.name in bpy.data.images:
            bpy.data.images.remove(img)
        raise


#: ID property on a ScenePose naming the puppet whose controller frame its
#: ``thumbnail_view`` is stored in. Poses saved before it existed stored the
#: view in the frame of their lexically first puppet id.
THUMBNAIL_VIEW_ANCHOR_PROP = "pb_thumbnail_view_anchor"


def _pose_ids(pose) -> List[str]:
    return [pid for pid in (getattr(pose, "puppet_ids", "") or "").split(",") if pid]


def thumbnail_view_anchor(pose) -> str:
    """The puppet whose controller frame ``pose.thumbnail_view`` is in: the
    recorded one, else (a legacy pose) its lexically first puppet id."""
    try:
        recorded = pose.get(THUMBNAIL_VIEW_ANCHOR_PROP)
    except (AttributeError, TypeError):
        recorded = getattr(pose, THUMBNAIL_VIEW_ANCHOR_PROP, None)
    if recorded:
        return str(recorded)
    ids = sorted(set(_pose_ids(pose)))
    return ids[0] if ids else ""


def _record_view_anchor(pose, anchor: str) -> None:
    try:
        pose[THUMBNAIL_VIEW_ANCHOR_PROP] = anchor or ""
    except (AttributeError, TypeError):
        try:
            setattr(pose, THUMBNAIL_VIEW_ANCHOR_PROP, anchor or "")
        except (AttributeError, TypeError):
            pass


def _has_recorded_anchor(pose) -> bool:
    try:
        return bool(pose.get(THUMBNAIL_VIEW_ANCHOR_PROP))
    except (AttributeError, TypeError):
        return bool(getattr(pose, THUMBNAIL_VIEW_ANCHOR_PROP, ""))


def migrate_thumbnail_view(scene, pose) -> bool:
    """Move a legacy pose's saved view into its current anchor's frame, once.

    Legacy poses stored ``thumbnail_view`` relative to their lexically first
    puppet's controller; thumbnails are now framed relative to the FIRST
    listed puppet. Where the two differ, the view is re-expressed in the new
    anchor's frame (same world view as the old anchor gives it now), or
    dropped when either controller is gone, so a refresh does not silently
    turn the picture. Records the anchor either way. Returns whether the
    view changed.
    """
    if not getattr(pose, "has_thumbnail_view", False) or _has_recorded_anchor(pose):
        return False
    ids = _pose_ids(pose)
    legacy = thumbnail_view_anchor(pose)
    anchor, anchor_ctrl = _anchor_puppet(scene, ids)
    if not anchor or anchor == legacy:
        _record_view_anchor(pose, anchor or legacy)
        return False
    _legacy_pid, legacy_ctrl = _anchor_puppet(scene, [legacy])
    if legacy_ctrl is None or anchor_ctrl is None:
        pose.has_thumbnail_view = False
        _record_view_anchor(pose, anchor)
        return True
    q_old = Quaternion(tuple(pose.thumbnail_view))
    if q_old.magnitude < 1e-9:
        pose.has_thumbnail_view = False
        _record_view_anchor(pose, anchor)
        return True
    q_old.normalize()
    r_legacy = legacy_ctrl.matrix_world.to_quaternion()
    r_anchor = anchor_ctrl.matrix_world.to_quaternion()
    q_new = (r_anchor.inverted() @ r_legacy @ q_old).normalized()
    pose.thumbnail_view = (q_new.w, q_new.x, q_new.y, q_new.z)
    _record_view_anchor(pose, anchor)
    return True


def _find_reference_view(scene, pose, puppet_ids: Sequence[str]) -> Optional[Tuple[float, float, float, float]]:
    """Return a controller-local view quaternion from ``pose`` or a sibling pose.

    Siblings with exactly the same puppets are preferred; failing that, any
    sibling with the same ANCHOR (first) puppet, so the enzyme faces the camera
    the same way in its free poses and in its complexes with a partner. The
    view is stored relative to the anchor's controller, so a sibling anchored
    on another puppet never lends its view. Legacy views (stored in their
    lexically first puppet's frame) are migrated first
    (:func:`migrate_thumbnail_view`).
    """
    migrate_thumbnail_view(scene, pose)
    if getattr(pose, "has_thumbnail_view", False):
        return tuple(pose.thumbnail_view)
    ordered = [pid for pid in puppet_ids if pid]
    target_key = tuple(sorted(set(ordered)))
    if not target_key or not hasattr(scene, "pose_library"):
        return None
    anchor = ordered[0]
    same_anchor = None
    for other in reversed(list(scene.pose_library)):
        if other == pose:
            continue
        if not getattr(other, "has_thumbnail_view", False):
            continue
        migrate_thumbnail_view(scene, other)
        if not getattr(other, "has_thumbnail_view", False):
            continue
        other_ids = [pid for pid in (other.puppet_ids or "").split(",") if pid]
        # The view is stored in the anchor's frame, so only a sibling with
        # the same anchor shares it.
        if not other_ids or other_ids[0] != anchor or thumbnail_view_anchor(other) != anchor:
            continue
        if tuple(sorted(set(other_ids))) == target_key:
            return tuple(other.thumbnail_view)
        if same_anchor is None:
            same_anchor = tuple(other.thumbnail_view)
    return same_anchor


def capture_pose_thumbnail(context, pose, resolution: int = THUMBNAIL_RESOLUTION) -> bool:
    """Render and store an isolated 512x512 thumbnail for ``pose`` (copy-on-write).

    Never raises: on failure (e.g. nothing visible or render busy), marks
    ``pose.thumbnail_stale = True`` and leaves any previous thumbnail intact so
    pose Create/Update always completes safely.
    """
    if not getattr(pose, "uid", ""):
        pose.uid = uuid.uuid4().hex

    puppet_ids = [pid for pid in (pose.puppet_ids or "").split(",") if pid]
    if not puppet_ids:
        pose.thumbnail_stale = True
        return False

    ref_view = _find_reference_view(context.scene, pose, puppet_ids)
    view_anchor, _ctrl = _anchor_puppet(context.scene, puppet_ids)
    try:
        raw_rgba, local_view = render_pose_thumbnail_rgba(
            context, puppet_ids, reference_view=ref_view, resolution=resolution)
        composited = composite_thumbnail(raw_rgba)
        new_img = _create_packed_thumbnail_image(pose.uid, composited)
    except Exception as exc:
        logger.warning("Could not capture pose thumbnail for %r: %s", pose.name, exc)
        pose.thumbnail_stale = True
        return False

    old_img = getattr(pose, "thumbnail", None)
    pose.thumbnail = new_img
    pose.thumbnail_view = (local_view.w, local_view.x, local_view.y, local_view.z)
    pose.has_thumbnail_view = True
    _record_view_anchor(pose, view_anchor)
    pose.thumbnail_stale = False
    pose.preview_path = ""

    if old_img is not None and old_img != new_img:
        _remove_if_unused(old_img)
    return True


def cleanup_pose_thumbnail(pose) -> None:
    """Release ``pose``'s thumbnail reference and remove the Image if unused."""
    old_img = getattr(pose, "thumbnail", None)
    if old_img is not None:
        pose.thumbnail = None
        _remove_if_unused(old_img)


def _ensure_custom_preview(img: bpy.types.Image) -> None:
    """Ensure ``img.preview`` carries full-resolution pixels matching ``img.size``."""
    w, h = img.size
    if w <= 0 or h <= 0:
        return
    pv = img.preview_ensure()
    if pv is None:
        return
    if tuple(pv.image_size) == (w, h) and pv.is_image_custom:
        return
    try:
        buf = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(buf)
        pv.image_size = (w, h)
        pv.image_pixels_float.foreach_set(buf)
    except Exception as exc:
        logger.debug("Could not refresh custom preview for %r: %s", img.name, exc)


def migrate_legacy_thumbnails(scene=None) -> int:
    """Migrate legacy ``preview_path`` entries and self-heal custom previews on load.

    Avoids mutating legacy poses that have no migratable preview file so file
    load stays lossless for existing pose records.
    """
    scenes = [scene] if scene is not None else list(bpy.data.scenes)
    migrated = 0
    for sc in scenes:
        if not hasattr(sc, "pose_library"):
            continue
        for pose in sc.pose_library:
            img = getattr(pose, "thumbnail", None)
            if img is not None:
                _ensure_custom_preview(img)
                continue
            legacy_path = getattr(pose, "preview_path", "") or ""
            if not legacy_path:
                continue
            abs_path = bpy.path.abspath(legacy_path)
            if not os.path.isfile(abs_path):
                continue
            tmp_img = None
            try:
                tmp_img = bpy.data.images.load(abs_path, check_existing=False)
                w, h = tmp_img.size
                if w > 0 and h > 0:
                    if not getattr(pose, "uid", ""):
                        pose.uid = uuid.uuid4().hex
                    buf = np.empty(w * h * 4, dtype=np.float32)
                    tmp_img.pixels.foreach_get(buf)
                    packed = _create_packed_thumbnail_image(pose.uid, buf.reshape(h, w, 4))
                    pose.thumbnail = packed
                    pose.thumbnail_stale = False
                    migrated += 1
            except Exception as exc:
                logger.warning("Could not migrate legacy pose thumbnail %r: %s", legacy_path, exc)
            finally:
                if tmp_img is not None and tmp_img.name in bpy.data.images:
                    bpy.data.images.remove(tmp_img)
    return migrated
