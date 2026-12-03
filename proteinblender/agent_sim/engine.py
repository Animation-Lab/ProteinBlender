"""Pure-NumPy, bpy-free Brownian & event-driven agent simulation engine.

Consumes ``spec.SimConfig`` and produces ``spec.SimResult`` with zero Blender
dependencies so the exact same physics runs in Blender and standalone pytest.

Key design guarantees:
- Stokes-Einstein 3D overdamped Brownian translation and quaternion tumbling
  with separate RNG streams for placement, motion, and brain decisions.
- Adaptive substepping bounding substep RMS displacement by
  ``min(0.35, min_tol / 3.0)`` with an explicit ``max_substep_budget`` warning
  (never a silent substep cap).
- Non-uniform ``(Lx, Ly, Lz)`` bounding box with ``WALL_BOUNCE`` and
  ``WALL_WRAP`` (minimum-image) plus a 3D spatial hash grid for O(N) scaling.
- Multi-bead excluded volume using current/interpolated poses and swept
  anchor-vs-partner + external-neighbor clash detection measured strictly
  beyond ``DockSpec.baseline_overlap_nm`` / ``baseline_pair_overlap``.
- Continuous subframe Gillespie competing-rate ``WAIT`` arbitration, first-
  passage geometric ``PROXIMITY`` with full 3D rotation (including twist and
  2-fold symmetry) and hysteresis, substep-invariant ``CHANCE`` contact hazard,
  velocity-capped noisy ``BIND`` settle (concurrent + seat-then-close),
  ``REACT`` (Split/Swap 1->1, 1->2, 2->1), ``RELEASE``, ``BACK_TO``, and
  unbiased ``Skip Idle Wait``.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .spec import (
    BoxSpec,
    BrainSpec,
    CastSpec,
    DockSpec,
    EventRecord,
    NODE_BACK_TO,
    NODE_BIND,
    NODE_CHANCE,
    NODE_POSE,
    NODE_PROXIMITY,
    NODE_REACT,
    NODE_RELEASE,
    NODE_WAIT,
    REACT_SPLIT,
    REACT_SWAP,
    ReactSpec,
    SETTLE_AUTO,
    SETTLE_FRAMES,
    SETTLE_HOLD,
    SimConfig,
    SimResult,
    WAIT_FIXED,
    WAIT_HALF_LIFE,
    WALL_BOUNCE,
    WALL_WRAP,
)

# ---------------------------------------------------------------------------
# Physical constants & engine thresholds
# ---------------------------------------------------------------------------
# Stokes-Einstein for a sphere of radius R (nm) in water at 298 K.
TRANSLATION = 0.245      # nm^2 / ns  (divided by R_nm)
ROTATION = 0.184         # rad^2 / ns (divided by R_nm^3)

MAX_STEP_NM = 0.35
HYSTERESIS_FACTOR = 1.35
SETTLE_MIN_FRAMES = 2
SETTLE_MAX_FRAMES = 12
SETTLE_SPEED_FACTOR = 1.25   # <= 1.5 free RMS steps per frame
CLASH_EPS_NM = 1e-3          # 0.001 nm (0.01 A) numerical slack beyond baseline
MAX_HOPS_PER_SUBSTEP = 64
AVOGADRO_PER_NM3_MM = 6.02214076e-4  # 1 mM = 6.02214076e-4 molecules / nm^3

_IDENTITY_QUAT = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)


# ---------------------------------------------------------------------------
# Quaternion & rigid-transform utilities (w, x, y, z)
# ---------------------------------------------------------------------------
def qnorm(q: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(q))
    if n < 1e-12:
        return _IDENTITY_QUAT.copy()
    return q / n


def qconj(q: np.ndarray) -> np.ndarray:
    return np.array([q[0], -q[1], -q[2], -q[3]], dtype=np.float64)


def qmul(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    aw, ax, ay, az = float(a[0]), float(a[1]), float(a[2]), float(a[3])
    bw, bx, by, bz = float(b[0]), float(b[1]), float(b[2]), float(b[3])
    return np.array(
        [
            aw * bw - ax * bx - ay * by - az * bz,
            aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
        ],
        dtype=np.float64,
    )


def qmat(q: np.ndarray) -> np.ndarray:
    w, x, y, z = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    return np.array(
        [
            [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w)],
            [2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w)],
            [2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


def qrot(q: np.ndarray, v: np.ndarray) -> np.ndarray:
    return qmat(q) @ v


def qvec(v: np.ndarray) -> np.ndarray:
    angle = float(np.linalg.norm(v))
    if angle < 1e-12:
        return _IDENTITY_QUAT.copy()
    half = 0.5 * angle
    s = math.sin(half) / angle
    return np.array([math.cos(half), v[0] * s, v[1] * s, v[2] * s], dtype=np.float64)


def qaxis_angle(axis: np.ndarray, angle_rad: float) -> np.ndarray:
    n = float(np.linalg.norm(axis))
    if n < 1e-12 or abs(angle_rad) < 1e-12:
        return _IDENTITY_QUAT.copy()
    u = axis / n
    half = 0.5 * angle_rad
    s = math.sin(half)
    return np.array([math.cos(half), u[0] * s, u[1] * s, u[2] * s], dtype=np.float64)


def qangle_rad(a: np.ndarray, b: np.ndarray) -> float:
    """Shortest 3D rotation angle in [0, pi] between unit quaternions a and b."""
    dot = abs(float(np.dot(a, b)))
    if dot >= 1.0:
        return 0.0
    return 2.0 * math.acos(dot)


def qslerp(a: np.ndarray, b: np.ndarray, t: float) -> np.ndarray:
    """Spherical linear interpolation from a to b for t in [0, 1]."""
    if t <= 0.0:
        return qnorm(a)
    if t >= 1.0:
        return qnorm(b)
    dot = float(np.dot(a, b))
    b_adj = -b if dot < 0.0 else b
    dot = abs(dot)
    if dot > 0.999995:
        return qnorm((1.0 - t) * a + t * b_adj)
    theta = math.acos(min(1.0, dot))
    sin_t = math.sin(theta)
    w0 = math.sin((1.0 - t) * theta) / sin_t
    w1 = math.sin(t * theta) / sin_t
    return qnorm(w0 * a + w1 * b_adj)


def _random_unit_quat(rng: np.random.Generator) -> np.ndarray:
    q = rng.normal(size=4)
    return qnorm(q)


# ---------------------------------------------------------------------------
# Internal geometry & dock helpers
# ---------------------------------------------------------------------------
def _normalize_beads(beads_per_pose: Sequence[np.ndarray]) -> Tuple[np.ndarray, ...]:
    out = []
    for arr in beads_per_pose:
        a = np.asarray(arr, dtype=np.float64)
        if a.ndim != 2 or a.shape[1] != 3 or a.shape[0] == 0:
            a = np.zeros((1, 3), dtype=np.float64)
        else:
            a = np.ascontiguousarray(a, dtype=np.float64)
        out.append(a)
    if not out:
        out.append(np.zeros((1, 3), dtype=np.float64))
    return tuple(out)


def _effective_hydro_radius(cast: CastSpec, norm_beads: Tuple[np.ndarray, ...]) -> float:
    if cast.hydro_radius_nm > 1e-6:
        return max(0.25, float(cast.hydro_radius_nm))
    b0 = norm_beads[0]
    rg = float(np.sqrt(np.mean(np.sum((b0 - b0.mean(axis=0)) ** 2, axis=1))))
    return max(0.25, rg + float(cast.bead_radius_nm))


def _pose_extent(beads: np.ndarray, bead_radius: float) -> float:
    if beads.shape[0] == 0:
        return max(0.1, float(bead_radius))
    return float(np.linalg.norm(beads, axis=1).max()) + float(bead_radius)


def _min_image_diff(diff: np.ndarray, box_size: Optional[np.ndarray]) -> np.ndarray:
    if box_size is None:
        return diff
    return diff - box_size * np.round(diff / box_size)


def _pair_excess_overlap(
    beads_a: np.ndarray,
    rad_a: float,
    beads_b: np.ndarray,
    rad_b: float,
    baseline_overlap_nm: float = 0.0,
    baseline_pair_overlap: Optional[np.ndarray] = None,
    box_size: Optional[np.ndarray] = None,
) -> float:
    """Maximum steric overlap (nm) strictly beyond baseline crystal overlap."""
    diff = beads_a[:, None, :] - beads_b[None, :, :]
    if box_size is not None:
        diff = diff - box_size * np.round(diff / box_size)
    dist = np.sqrt(np.sum(diff * diff, axis=2))
    raw_overlap = (rad_a + rad_b) - dist
    if (
        baseline_pair_overlap is not None
        and baseline_pair_overlap.shape == raw_overlap.shape
    ):
        excess = raw_overlap - baseline_pair_overlap
    else:
        excess = raw_overlap - float(baseline_overlap_nm)
    mx = float(np.max(excess)) if excess.size > 0 else 0.0
    return mx if mx > 0.0 else 0.0


def _pair_min_gap(
    beads_a: np.ndarray,
    rad_a: float,
    beads_b: np.ndarray,
    rad_b: float,
    box_size: Optional[np.ndarray] = None,
) -> float:
    diff = beads_a[:, None, :] - beads_b[None, :, :]
    if box_size is not None:
        diff = diff - box_size * np.round(diff / box_size)
    dist = np.sqrt(np.sum(diff * diff, axis=2))
    return float(np.min(dist)) - (rad_a + rad_b) if dist.size > 0 else 1e9


def _dock_symmetry_flip_quat(dock: DockSpec) -> np.ndarray:
    """180-degree rotation quaternion in partner local frame about the interface dyad."""
    patch_p = np.asarray(dock.patch_partner_nm, dtype=np.float64)
    n_p = float(np.linalg.norm(patch_p))
    if n_p > 1e-6:
        axis = -patch_p / n_p
    else:
        rel_pos = np.asarray(dock.rel_pos_nm, dtype=np.float64)
        patch_a = np.asarray(dock.patch_anchor_nm, dtype=np.float64)
        rel_q = qnorm(np.asarray(dock.rel_quat_wxyz, dtype=np.float64))
        v = rel_pos - patch_a
        if float(np.linalg.norm(v)) > 1e-6:
            axis = qmat(rel_q).T @ v
        elif float(np.linalg.norm(rel_pos)) > 1e-6:
            axis = qmat(rel_q).T @ rel_pos
        else:
            axis = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        n = float(np.linalg.norm(axis))
        axis = axis / n if n > 1e-12 else np.array([0.0, 0.0, 1.0], dtype=np.float64)
    return np.array([0.0, axis[0], axis[1], axis[2]], dtype=np.float64)


@dataclass
class _CompiledDock:
    dock_id: str
    spec: DockSpec
    rel_pos: np.ndarray
    rel_quat: np.ndarray
    rel_quat_flipped: np.ndarray
    flip_quat: np.ndarray
    patch_anchor: np.ndarray
    patch_partner: np.ndarray
    patch_target_local: np.ndarray
    patch_target_local_flipped: np.ndarray
    baseline_pair: Optional[np.ndarray]
    contact_gap_nm: float


def _compile_dock(dock_id: str, dock: DockSpec) -> _CompiledDock:
    rel_pos = np.asarray(dock.rel_pos_nm, dtype=np.float64)
    rel_q = qnorm(np.asarray(dock.rel_quat_wxyz, dtype=np.float64))
    flip_q = _dock_symmetry_flip_quat(dock)
    rel_q_flipped = qnorm(qmul(rel_q, flip_q))
    patch_a = np.asarray(dock.patch_anchor_nm, dtype=np.float64)
    patch_p = np.asarray(dock.patch_partner_nm, dtype=np.float64)
    patch_target = rel_pos + qrot(rel_q, patch_p)
    patch_target_flipped = rel_pos + qrot(rel_q_flipped, patch_p)
    bp = None
    if dock.baseline_pair_overlap is not None:
        bp = np.asarray(dock.baseline_pair_overlap, dtype=np.float64)
    contact_gap = max(0.05, min(0.35, float(dock.capture_offset_nm)))
    return _CompiledDock(
        dock_id=dock_id,
        spec=dock,
        rel_pos=rel_pos,
        rel_quat=rel_q,
        rel_quat_flipped=rel_q_flipped,
        flip_quat=flip_q,
        patch_anchor=patch_a,
        patch_partner=patch_p,
        patch_target_local=patch_target,
        patch_target_local_flipped=patch_target_flipped,
        baseline_pair=bp,
        contact_gap_nm=contact_gap,
    )


def _evaluate_dock_geometry(
    cdock: _CompiledDock,
    pos_a: np.ndarray,
    q_a: np.ndarray,
    pos_p: np.ndarray,
    q_p: np.ndarray,
    box_size: Optional[np.ndarray],
) -> Tuple[float, float, bool]:
    """Return ``(offset_nm, rotation_deg, matched_flipped)`` for an anchor/partner pair."""
    dp = _min_image_diff(pos_p - pos_a, box_size)
    pos_p_img = pos_a + dp
    rot_a = qmat(q_a)

    # Full 3D rotation error (including twist) against identity target
    q_target = qmul(q_a, cdock.rel_quat)
    ang_id = qangle_rad(q_p, q_target)
    matched_flipped = False
    best_ang = ang_id

    if cdock.spec.two_fold_symmetry:
        q_target_alt = qmul(q_a, cdock.rel_quat_flipped)
        ang_alt = qangle_rad(q_p, q_target_alt)
        if ang_alt < best_ang:
            best_ang = ang_alt
            matched_flipped = True

    target_patch_local = (
        cdock.patch_target_local_flipped if matched_flipped else cdock.patch_target_local
    )
    world_patch_target = pos_a + rot_a @ target_patch_local
    world_patch_actual = pos_p_img + qrot(q_p, cdock.patch_partner)
    offset_nm = float(np.linalg.norm(world_patch_actual - world_patch_target))
    return offset_nm, math.degrees(best_ang), matched_flipped


# ---------------------------------------------------------------------------
# Spatial Hash Grid
# ---------------------------------------------------------------------------
class _SpatialGrid:
    """Uniform 3D spatial hash supporting both bounded and periodic boxes."""

    def __init__(
        self,
        box_size: np.ndarray,
        cell_size: float,
        periodic: bool,
    ) -> None:
        self.box_size = box_size.copy()
        self.half = box_size * 0.5
        self.periodic = periodic
        if periodic:
            self.dims = np.maximum(1, np.floor(box_size / max(cell_size, 1e-3)).astype(int))
            self.cell_w = box_size / self.dims
        else:
            self.dims = None
            self.cell_w = np.full(3, max(cell_size, 1e-3), dtype=np.float64)
        self.cells: Dict[Tuple[int, int, int], List[int]] = {}
        self.agent_cell: Dict[int, Tuple[int, int, int]] = {}

    def _key(self, pos: np.ndarray) -> Tuple[int, int, int]:
        if self.periodic:
            rel = (pos + self.half) % self.box_size
            idx = np.floor(rel / self.cell_w).astype(int) % self.dims
            return (int(idx[0]), int(idx[1]), int(idx[2]))
        return (
            int(math.floor(float(pos[0]) / float(self.cell_w[0]))),
            int(math.floor(float(pos[1]) / float(self.cell_w[1]))),
            int(math.floor(float(pos[2]) / float(self.cell_w[2]))),
        )

    def insert(self, idx: int, pos: np.ndarray) -> None:
        key = self._key(pos)
        old = self.agent_cell.get(idx)
        if old is not None:
            if old == key:
                return
            bucket = self.cells.get(old)
            if bucket is not None:
                try:
                    bucket.remove(idx)
                except ValueError:
                    pass
                if not bucket:
                    del self.cells[old]
        self.agent_cell[idx] = key
        bucket = self.cells.get(key)
        if bucket is None:
            self.cells[key] = [idx]
        else:
            bucket.append(idx)

    def remove(self, idx: int) -> None:
        old = self.agent_cell.pop(idx, None)
        if old is None:
            return
        bucket = self.cells.get(old)
        if bucket is not None:
            try:
                bucket.remove(idx)
            except ValueError:
                pass
            if not bucket:
                del self.cells[old]

    def query(self, pos: np.ndarray, radius: float) -> List[int]:
        cx, cy, cz = self._key(pos)
        rx = int(math.ceil(radius / float(self.cell_w[0])))
        ry = int(math.ceil(radius / float(self.cell_w[1])))
        rz = int(math.ceil(radius / float(self.cell_w[2])))
        out: List[int] = []
        if self.periodic:
            nx, ny, nz = int(self.dims[0]), int(self.dims[1]), int(self.dims[2])
            xs = range(nx) if 2 * rx + 1 >= nx else ((cx + dx) % nx for dx in range(-rx, rx + 1))
            ys_list = list(range(ny)) if 2 * ry + 1 >= ny else [(cy + dy) % ny for dy in range(-ry, ry + 1)]
            zs_list = list(range(nz)) if 2 * rz + 1 >= nz else [(cz + dz) % nz for dz in range(-rz, rz + 1)]
            for x in xs:
                for y in ys_list:
                    for z in zs_list:
                        bucket = self.cells.get((x, y, z))
                        if bucket:
                            out.extend(bucket)
        else:
            for dx in range(-rx, rx + 1):
                x = cx + dx
                for dy in range(-ry, ry + 1):
                    y = cy + dy
                    for dz in range(-rz, rz + 1):
                        bucket = self.cells.get((x, y, cz + dz))
                        if bucket:
                            out.extend(bucket)
        return out


# ---------------------------------------------------------------------------
# Initial non-overlapping placement & preview
# ---------------------------------------------------------------------------
def _compute_initial_placement(
    config: SimConfig,
) -> Tuple[np.ndarray, np.ndarray, bool, str, float, Dict[str, float], float]:
    """Seeded non-overlapping initial placement for all initially active copies."""
    box_size = np.asarray(config.box.size_nm, dtype=np.float64)
    if box_size.shape != (3,) or np.any(box_size <= 0.0):
        raise ValueError(f"Invalid box dimensions: {config.box.size_nm}")
    half = box_size * 0.5
    volume_nm3 = float(box_size[0] * box_size[1] * box_size[2])
    periodic = config.box.wall_mode == WALL_WRAP
    box_for_wrap = box_size if periodic else None

    ss = np.random.SeedSequence(int(config.seed))
    place_seed, _, _ = ss.spawn(3)
    rng = np.random.default_rng(place_seed)

    # Pre-normalize cast beads & compute metrics
    beads_by_cast: List[Tuple[np.ndarray, ...]] = []
    hydro_by_cast: List[float] = []
    extent0_by_cast: List[float] = []
    molarity_by_type: Dict[str, float] = {}
    total_mol_vol = 0.0

    active_types: List[int] = []
    active_copy_nums: List[int] = []
    for t_idx, cast in enumerate(config.cast):
        nb = _normalize_beads(cast.beads_per_pose)
        beads_by_cast.append(nb)
        r_h = _effective_hydro_radius(cast, nb)
        hydro_by_cast.append(r_h)
        extent0_by_cast.append(_pose_extent(nb[0], cast.bead_radius_nm))
        cnt = max(0, int(cast.count))
        molarity_by_type[cast.name] = (
            float(cnt) / (AVOGADRO_PER_NM3_MM * volume_nm3) if volume_nm3 > 0.0 else 0.0
        )
        total_mol_vol += cnt * (4.0 / 3.0) * math.pi * (r_h ** 3)
        for c_num in range(cnt):
            active_types.append(t_idx)
            active_copy_nums.append(c_num + 1)

    n_active = len(active_types)
    fill_fraction = total_mol_vol / volume_nm3 if volume_nm3 > 0.0 else 0.0
    total_molarity_mM = sum(molarity_by_type.values())

    positions = np.zeros((n_active, 3), dtype=np.float64)
    rotations = np.tile(_IDENTITY_QUAT, (n_active, 1))
    if n_active == 0:
        msg = f"0 agents, 0.0 mM, 0% full"
        return positions, rotations, True, msg, volume_nm3, molarity_by_type, 0.0

    # Place largest agents first for reliable packing
    order = sorted(range(n_active), key=lambda idx: -extent0_by_cast[active_types[idx]])
    max_ext = max(extent0_by_cast[t] for t in active_types)
    grid = _SpatialGrid(box_size, max(2.0 * max_ext, 2.0), periodic)

    placed_world_beads: Dict[int, np.ndarray] = {}
    placed_extents: Dict[int, float] = {}

    max_tries = 4000
    for idx in order:
        t_idx = active_types[idx]
        cast = config.cast[t_idx]
        local_beads = beads_by_cast[t_idx][0]
        rad = float(cast.bead_radius_nm)
        ext = extent0_by_cast[t_idx]

        if not periodic and 2.0 * rad > float(np.min(box_size)) + 1e-9:
            msg = (
                f"Box ({box_size[0]:.1f} x {box_size[1]:.1f} x {box_size[2]:.1f} nm) "
                f"is too small for {cast.name} (bead diameter {2.0 * rad:.2f} nm)"
            )
            return positions, rotations, False, msg, volume_nm3, molarity_by_type, fill_fraction

        placed = False
        for _ in range(max_tries):
            q = _random_unit_quat(rng)
            b_rot = local_beads @ qmat(q).T
            if periodic:
                pos = rng.uniform(-half, half)
            else:
                b_min = b_rot.min(axis=0)
                b_max = b_rot.max(axis=0)
                lo = -half + rad - b_min
                hi = half - rad - b_max
                if np.any(lo > hi + 1e-9):
                    continue
                hi = np.maximum(lo, hi)
                pos = rng.uniform(lo, hi)

            world_b = pos + b_rot
            # Check neighbors via spatial grid
            clashed = False
            for j in grid.query(pos, ext + max_ext):
                dp = _min_image_diff(positions[j] - pos, box_for_wrap)
                if float(np.linalg.norm(dp)) > ext + placed_extents[j] + 1e-9:
                    continue
                gap = _pair_min_gap(
                    world_b,
                    rad,
                    placed_world_beads[j],
                    float(config.cast[active_types[j]].bead_radius_nm),
                    box_for_wrap,
                )
                if gap < -1e-6:
                    clashed = True
                    break
            if not clashed:
                positions[idx] = pos
                rotations[idx] = q
                placed_world_beads[idx] = world_b
                placed_extents[idx] = ext
                grid.insert(idx, pos)
                placed = True
                break

        if not placed:
            msg = (
                f"Box ({box_size[0]:.1f} x {box_size[1]:.1f} x {box_size[2]:.1f} nm) "
                f"is too small to place {n_active} agents without overlap "
                f"(failed on {cast.name} #{active_copy_nums[idx]})"
            )
            return positions, rotations, False, msg, volume_nm3, molarity_by_type, fill_fraction

    msg = (
        f"{n_active} agents, {total_molarity_mM:.2g} mM, "
        f"{fill_fraction * 100.0:.0f}% full"
    )
    return positions, rotations, True, msg, volume_nm3, molarity_by_type, fill_fraction


def preview_initial_placement(
    config: SimConfig,
) -> Tuple[np.ndarray, np.ndarray, bool, str, float, Dict[str, float], float]:
    """Fast seeded Frame-1 placement check for UI preview & overflow detection.

    Returns ``(positions, rotations, ok, message, volume_nm3, molarity_mM_by_type,
    fill_fraction)`` for the initially active copies (``sum(c.count)``).
    """
    return _compute_initial_placement(config)


# ---------------------------------------------------------------------------
# Bound partner & settle tracking state
# ---------------------------------------------------------------------------
@dataclass
class _HeldPartner:
    partner: int
    dock_id: str
    rel_pos: np.ndarray
    rel_quat: np.ndarray
    flipped: bool
    baseline_overlap_nm: float
    baseline_pair_overlap: Optional[np.ndarray]
    # Optional relative-transform blend during complex pose transitions (ES -> TS1 -> ...)
    blend_start_rel_pos: Optional[np.ndarray] = None
    blend_start_rel_quat: Optional[np.ndarray] = None
    blend_target_rel_pos: Optional[np.ndarray] = None
    blend_target_rel_quat: Optional[np.ndarray] = None


@dataclass
class _ActiveSettle:
    partner: int
    dock_id: str
    bind_node_id: str
    dest_node_id: str
    prox_node_id: str
    chance_node_id: str
    start_ns: float
    duration_ns: float
    strategy: str             # "CONCURRENT" or "SEAT_THEN_CLOSE"
    rel_pos_0: np.ndarray
    rel_quat_0: np.ndarray
    rel_pos_1: np.ndarray
    rel_quat_1: np.ndarray
    flipped: bool
    pose_from: int
    pose_to: int
    jitter_pos: np.ndarray
    jitter_rot: np.ndarray
    baseline_overlap_nm: float
    baseline_pair_overlap: Optional[np.ndarray]


@dataclass
class _EncounterState:
    in_contact: bool = False
    armed: bool = True
    qualified_this_contact: bool = False
    suppress_near_miss: bool = False
    best_offset_nm: float = 1e9
    best_rot_deg: float = 180.0
    best_score: float = 1e9
    chance_node_id: str = ""
    hazard_attempted: bool = False


# ---------------------------------------------------------------------------
# Main Simulation Engine
# ---------------------------------------------------------------------------
class Simulation:
    """Deterministic Brownian + event-driven brain simulator."""

    def __init__(self, config: SimConfig) -> None:
        self.config = config
        self.box_size = np.asarray(config.box.size_nm, dtype=np.float64)
        if self.box_size.shape != (3,) or np.any(self.box_size <= 0.0):
            raise ValueError(f"Invalid box dimensions: {config.box.size_nm}")
        self.half = self.box_size * 0.5
        self.periodic = config.box.wall_mode == WALL_WRAP
        self._box_for_wrap: Optional[np.ndarray] = self.box_size if self.periodic else None
        self.ns_per_frame = max(1e-6, float(config.ns_per_frame))

        # Separate RNG streams: placement, motion, brain/rule rolls
        ss = np.random.SeedSequence(int(config.seed))
        place_seed, motion_seed, brain_seed = ss.spawn(3)
        self.place_rng = np.random.default_rng(place_seed)
        self.motion_rng = np.random.default_rng(motion_seed)
        self.brain_rng = np.random.default_rng(brain_seed)

        # Normalize cast specifications
        self.cast: Tuple[CastSpec, ...] = tuple(config.cast)
        self.beads_per_cast: List[Tuple[np.ndarray, ...]] = []
        self.extents_per_cast: List[List[float]] = []
        self.hydro_radius: List[float] = []
        self.sequence_durations: List[Dict[str, float]] = []  # per cast: node_id -> effective blend_ns

        for cast in self.cast:
            nb = _normalize_beads(cast.beads_per_pose)
            self.beads_per_cast.append(nb)
            self.extents_per_cast.append([_pose_extent(b, cast.bead_radius_nm) for b in nb])
            self.hydro_radius.append(_effective_hydro_radius(cast, nb))
            self.sequence_durations.append(self._compute_sequence_blend_ns(cast.brain))

        # Pre-compute per-(cast_idx, pose_node_id) proximity & immediate edges for fast substep loops
        self._has_any_brain = any(c.brain is not None for c in self.cast)
        self._has_any_proximity = False
        self._pose_prox_nodes: Dict[Tuple[int, str], Tuple] = {}
        self._pose_immediate_targets: Dict[Tuple[int, str], Tuple[str, ...]] = {}
        for t_idx, cast in enumerate(self.cast):
            if cast.brain is None:
                continue
            for nid, node in cast.brain.nodes.items():
                if node.kind != NODE_POSE:
                    continue
                pnodes = tuple(
                    cast.brain.node(cid)
                    for cid in node.outputs
                    if cid and cast.brain.node(cid) is not None and cast.brain.node(cid).kind == NODE_PROXIMITY
                )
                if pnodes:
                    self._has_any_proximity = True
                    self._pose_prox_nodes[(t_idx, nid)] = pnodes
                imms = tuple(
                    cid
                    for cid in node.outputs
                    if cid
                    and cast.brain.node(cid) is not None
                    and cast.brain.node(cid).kind not in (NODE_WAIT, NODE_PROXIMITY)
                )
                if imms:
                    self._pose_immediate_targets[(t_idx, nid)] = imms

        # Compile docks
        self.docks: Dict[str, _CompiledDock] = {
            did: _compile_dock(did, dspec) for did, dspec in config.docks.items()
        }

        # Pre-allocate all instances (initial active copies + pre-allocated React product pool)
        agent_types_list: List[int] = []
        initial_active_list: List[bool] = []
        copy_number_list: List[int] = []
        for t_idx, cast in enumerate(self.cast):
            cnt = max(0, int(cast.count))
            max_inst = max(cnt, int(cast.max_instances))
            for k in range(max_inst):
                agent_types_list.append(t_idx)
                initial_active_list.append(k < cnt)
                copy_number_list.append(k + 1)

        self.n = len(agent_types_list)
        self.agent_types = np.array(agent_types_list, dtype=np.int32)
        self.copy_number = np.array(copy_number_list, dtype=np.int32)
        self.active = np.array(initial_active_list, dtype=bool)
        self.ever_activated = self.active.copy()

        # Kinematic & pose state
        self.pos = np.zeros((self.n, 3), dtype=np.float64)
        self.q = np.tile(_IDENTITY_QUAT, (self.n, 1))
        self.pose_index = np.zeros(self.n, dtype=np.int32)
        self.pose_blend_from = np.full(self.n, -1, dtype=np.int32)
        self.pose_blend_u = np.ones(self.n, dtype=np.float64)
        self.pose_blend_start_ns = np.zeros(self.n, dtype=np.float64)
        self.pose_blend_duration_ns = np.zeros(self.n, dtype=np.float64)

        # Brain & binding state
        self.node_id: List[str] = [""] * self.n
        self.wait_deadline_ns = np.full(self.n, math.inf, dtype=np.float64)
        self.wait_winner_node_id: List[str] = [""] * self.n
        self.pending_immediate_fired = np.zeros(self.n, dtype=bool)
        self.held_partners: List[List[_HeldPartner]] = [[] for _ in range(self.n)]
        self.anchor_of = np.full(self.n, -1, dtype=np.int32)
        self.active_settle: List[Optional[_ActiveSettle]] = [None] * self.n
        self.settling_as_partner = np.full(self.n, -1, dtype=np.int32)

        # Encounter hysteresis state keyed by (agent_i, partner_j, prox_node_id)
        self.encounters: Dict[Tuple[int, int, str], _EncounterState] = {}

        # World-bead cache
        self._world_cache: List[Optional[np.ndarray]] = [None] * self.n
        self._max_extent = (
            max((max(exts) for exts in self.extents_per_cast if exts), default=1.0)
        )
        self._max_dock_reach = max(
            (
                float(d.spec.capture_offset_nm) * HYSTERESIS_FACTOR + d.contact_gap_nm * HYSTERESIS_FACTOR
                for d in self.docks.values()
            ),
            default=0.0,
        )
        self.grid = _SpatialGrid(self.box_size, max(2.0 * self._max_extent, 2.0), self.periodic)

        # Diagnostics & outputs
        self.frame = 0
        self.time_ns = 0.0
        self.events: List[EventRecord] = []
        self.warnings: List[str] = []
        self._warned_keys: set = set()
        self.funnel: Dict[str, Dict[str, int]] = {}
        self._init_funnel()

        self._substeps = self._compute_substeps()

        # Place initial active agents & enter start nodes
        self.place_initial()
        self._initialize_brains()

    # ------------------------------------------------------------------
    # Setup helpers
    # ------------------------------------------------------------------
    def _init_funnel(self) -> None:
        for cast in self.cast:
            if cast.brain is None:
                continue
            for nid, node in cast.brain.nodes.items():
                if node.kind in (NODE_PROXIMITY, NODE_CHANCE):
                    self.funnel[nid] = {
                        "contacts": 0,
                        "oriented": 0,
                        "bound": 0,
                        "blocked": 0,
                        "failed_chance": 0,
                    }

    def _compute_sequence_blend_ns(self, brain: Optional[BrainSpec]) -> Dict[str, float]:
        """Compute per-node blend duration (ns), honoring shared sequence_group budgets."""
        out: Dict[str, float] = {}
        if brain is None:
            return out
        groups: Dict[str, List[str]] = {}
        group_totals: Dict[str, int] = {}
        for nid, node in brain.nodes.items():
            if node.kind != NODE_POSE:
                continue
            if node.sequence_group and node.sequence_total_frames > 0:
                groups.setdefault(node.sequence_group, []).append(nid)
                group_totals[node.sequence_group] = max(
                    group_totals.get(node.sequence_group, 0),
                    int(node.sequence_total_frames),
                )
            else:
                out[nid] = max(0.0, float(node.blend_frames)) * self.ns_per_frame

        for grp, nids in groups.items():
            total_frames = float(group_totals[grp])
            raw = [max(0.0, float(brain.nodes[nid].blend_frames)) for nid in nids]
            raw_sum = sum(raw)
            if raw_sum <= 1e-9:
                per = total_frames / len(nids)
                for nid in nids:
                    out[nid] = per * self.ns_per_frame
            else:
                scale = total_frames / raw_sum
                for nid, bf in zip(nids, raw):
                    out[nid] = bf * scale * self.ns_per_frame
        return out

    def _warn_once(self, key: str, msg: str) -> None:
        if key not in self._warned_keys:
            self._warned_keys.add(key)
            self.warnings.append(msg)

    def _compute_substeps(self) -> int:
        if self.n == 0:
            return 1
        # Collect active docks referenced by brains (or all configured docks)
        active_tols: List[float] = []
        for cast in self.cast:
            if max(cast.count, cast.max_instances) <= 0 or cast.brain is None:
                continue
            for node in cast.brain.nodes.values():
                if node.kind == NODE_PROXIMITY and node.dock_id in self.docks:
                    active_tols.append(float(self.docks[node.dock_id].spec.capture_offset_nm))
        if not active_tols and self.docks:
            active_tols = [float(d.spec.capture_offset_nm) for d in self.docks.values()]

        if active_tols:
            min_tol = min(active_tols)
            step_limit = max(1e-4, min(MAX_STEP_NM, min_tol / 3.0))
        else:
            step_limit = MAX_STEP_NM

        d_max = 0.0
        for t_idx, cast in enumerate(self.cast):
            if max(cast.count, cast.max_instances) <= 0 or cast.mobility <= 0.0:
                continue
            d_t = (TRANSLATION / self.hydro_radius[t_idx]) * float(cast.mobility)
            if d_t > d_max:
                d_max = d_t

        if d_max <= 0.0:
            return 1

        rms_frame = math.sqrt(6.0 * d_max * self.ns_per_frame)
        needed = max(1, int(math.ceil((rms_frame / step_limit) ** 2)))
        budget = max(1, int(self.config.max_substep_budget))
        if needed > budget:
            actual_rms = math.sqrt(6.0 * d_max * self.ns_per_frame / budget)
            self.warnings.append(
                f"Adaptive substeps needed {needed} per frame for {step_limit:.3f} nm "
                f"limit, capped at max_substep_budget={budget} (actual substep RMS "
                f"{actual_rms:.3f} nm). Lower ns_per_frame or raise max_substep_budget."
            )
            return budget
        return needed

    def substeps(self) -> int:
        return self._substeps

    def place_initial(self) -> None:
        """Place all initially active copies non-overlapping inside the box."""
        positions, rotations, ok, message, _, _, _ = _compute_initial_placement(self.config)
        if not ok:
            raise ValueError(message)

        # Reset grid
        self.grid = _SpatialGrid(self.box_size, max(2.0 * self._max_extent, 2.0), self.periodic)
        self._world_cache = [None] * self.n

        active_idx = 0
        for i in range(self.n):
            if self.active[i]:
                self.pos[i] = positions[active_idx]
                self.q[i] = rotations[active_idx]
                self.grid.insert(i, self.pos[i])
                active_idx += 1
            else:
                self.pos[i] = 0.0
                self.q[i] = _IDENTITY_QUAT

    def _initialize_brains(self) -> None:
        for i in range(self.n):
            if not self.active[i]:
                continue
            brain = self.cast[int(self.agent_types[i])].brain
            if brain is None or not brain.start_node_id:
                self.node_id[i] = ""
                self.pose_index[i] = 0
                self.pose_blend_from[i] = -1
                self.pose_blend_u[i] = 1.0
                continue
            start_node = brain.node(brain.start_node_id)
            if start_node is None:
                continue
            if start_node.kind == NODE_POSE:
                p_idx = self._clamp_pose_index(i, start_node.pose_index)
                self.pose_index[i] = p_idx
                self.pose_blend_from[i] = -1
                self.pose_blend_u[i] = 1.0
                self.pose_blend_duration_ns[i] = 0.0
                self.node_id[i] = start_node.node_id
                self._world_cache[i] = None
                self._arm_pose_triggers(i, start_node, t_now=0.0)
            else:
                self.node_id[i] = start_node.node_id

    # ------------------------------------------------------------------
    # Pose beads & spatial collision checks
    # ------------------------------------------------------------------
    def _clamp_pose_index(self, i: int, p_idx: int) -> int:
        n_poses = len(self.beads_per_cast[int(self.agent_types[i])])
        if p_idx < 0 or p_idx >= n_poses:
            return int(self.pose_index[i]) if 0 <= int(self.pose_index[i]) < n_poses else 0
        return int(p_idx)

    def _local_beads(self, i: int, pose_idx: Optional[int] = None, blend_from: Optional[int] = None, blend_u: Optional[float] = None) -> np.ndarray:
        t_idx = int(self.agent_types[i])
        beads_tuple = self.beads_per_cast[t_idx]
        p_to = int(self.pose_index[i]) if pose_idx is None else pose_idx
        p_from = int(self.pose_blend_from[i]) if blend_from is None else blend_from
        u = float(self.pose_blend_u[i]) if blend_u is None else blend_u

        b_to = beads_tuple[p_to]
        if p_from >= 0 and p_from < len(beads_tuple) and p_from != p_to and u < 1.0 - 1e-9:
            b_from = beads_tuple[p_from]
            if b_from.shape == b_to.shape:
                return (1.0 - u) * b_from + u * b_to
            return b_from if u < 0.5 else b_to
        return b_to

    def _world_beads(self, i: int) -> np.ndarray:
        cached = self._world_cache[i]
        if cached is not None:
            return cached
        lb = self._local_beads(i)
        wb = self.pos[i] + lb @ qmat(self.q[i]).T
        self._world_cache[i] = wb
        return wb

    def _extent_of(self, i: int) -> float:
        t_idx = int(self.agent_types[i])
        exts = self.extents_per_cast[t_idx]
        e = exts[int(self.pose_index[i])]
        bf = int(self.pose_blend_from[i])
        if 0 <= bf < len(exts) and float(self.pose_blend_u[i]) < 1.0:
            e = max(e, exts[bf])
        return e

    def _wall_penetration(self, world_beads: np.ndarray, rad: float) -> float:
        if self.periodic:
            return 0.0
        pen = np.abs(world_beads) + rad - self.half
        mx = float(np.max(pen)) if pen.size > 0 else 0.0
        return mx if mx > 0.0 else 0.0

    def _body_members(self, i: int) -> List[int]:
        """Return the rigid complex containing agent i (anchor first, then partners)."""
        anchor = int(self.anchor_of[i])
        if anchor >= 0:
            i = anchor
        members = [i]
        for hp in self.held_partners[i]:
            members.append(hp.partner)
        st = self.active_settle[i]
        if st is not None and st.partner not in members:
            members.append(st.partner)
        return members

    def _depth(self, members: Sequence[int]) -> float:
        """Maximum steric penetration across walls, external neighbors, AND intra-complex pairs.

        Fixes the prototype's blind spot by sweeping anchor-vs-held-partner beads
        beyond each dock's cached baseline crystal overlap as well as all external
        neighbors and bounding-box walls.
        """
        member_set = set(members)
        max_pen = 0.0

        # 1. Wall + external neighbor penetration
        for m in members:
            wb = self._world_beads(m)
            rad_m = float(self.cast[int(self.agent_types[m])].bead_radius_nm)
            wpen = self._wall_penetration(wb, rad_m)
            if wpen > max_pen:
                max_pen = wpen
            ext_m = self._extent_of(m)
            for j in self.grid.query(self.pos[m], ext_m + self._max_extent):
                if j in member_set or not self.active[j]:
                    continue
                dp = _min_image_diff(self.pos[j] - self.pos[m], self._box_for_wrap)
                if float(np.linalg.norm(dp)) > ext_m + self._extent_of(j) + 1e-9:
                    continue
                rad_j = float(self.cast[int(self.agent_types[j])].bead_radius_nm)
                ov = _pair_excess_overlap(
                    wb, rad_m, self._world_beads(j), rad_j, 0.0, None, self._box_for_wrap
                )
                if ov > max_pen:
                    max_pen = ov

        # 2. Intra-complex overlap beyond baseline (anchor vs held/settling partners)
        anchor = members[0]
        if len(members) > 1:
            wb_a = self._world_beads(anchor)
            rad_a = float(self.cast[int(self.agent_types[anchor])].bead_radius_nm)
            for hp in self.held_partners[anchor]:
                p = hp.partner
                rad_p = float(self.cast[int(self.agent_types[p])].bead_radius_nm)
                ov = _pair_excess_overlap(
                    wb_a,
                    rad_a,
                    self._world_beads(p),
                    rad_p,
                    hp.baseline_overlap_nm,
                    hp.baseline_pair_overlap,
                    None,
                )
                if ov > max_pen:
                    max_pen = ov
            st = self.active_settle[anchor]
            if st is not None:
                p = st.partner
                rad_p = float(self.cast[int(self.agent_types[p])].bead_radius_nm)
                ov = _pair_excess_overlap(
                    wb_a,
                    rad_a,
                    self._world_beads(p),
                    rad_p,
                    st.baseline_overlap_nm,
                    st.baseline_pair_overlap,
                    None,
                )
                if ov > max_pen:
                    max_pen = ov
        return max_pen

    # ------------------------------------------------------------------
    # Brownian rigid-body motion
    # ------------------------------------------------------------------
    def _wrap_members_if_periodic(self, members: Sequence[int]) -> None:
        if not self.periodic:
            return
        anchor = members[0]
        wrapped = ((self.pos[anchor] + self.half) % self.box_size) - self.half
        shift = wrapped - self.pos[anchor]
        if float(np.linalg.norm(shift)) > 1e-12:
            for m in members:
                self.pos[m] = self.pos[m] + shift
                self._world_cache[m] = None

    def _move(self, members: Sequence[int], dt: float) -> None:
        kinds = [int(self.agent_types[m]) for m in members]
        mobility = min(float(self.cast[k].mobility) for k in kinds)
        if mobility <= 0.0:
            return
        tumbling = min(float(self.cast[k].tumbling) for k in kinds)

        # Combined volume-conserving hydrodynamic sphere radius
        radius = sum(self.hydro_radius[k] ** 3 for k in kinds) ** (1.0 / 3.0)
        d_t = (TRANSLATION / radius) * mobility
        d_r = (ROTATION / (radius ** 3)) * mobility * max(0.0, tumbling)

        step = self.motion_rng.normal(size=3) * math.sqrt(2.0 * d_t * dt)
        if d_r > 0.0:
            turn = qvec(self.motion_rng.normal(size=3) * math.sqrt(2.0 * d_r * dt))
        else:
            turn = _IDENTITY_QUAT

        old = [(self.pos[m].copy(), self.q[m].copy(), self._world_cache[m]) for m in members]
        before = self._depth(members)

        # Pivot about combined bead center of mass
        if len(members) == 1:
            pivot = self._world_beads(members[0]).mean(axis=0)
        else:
            pivot = np.mean([self._world_beads(m).mean(axis=0) for m in members], axis=0)

        rot = qmat(turn)
        for m in members:
            self.pos[m] = pivot + rot @ (self.pos[m] - pivot) + step
            self.q[m] = qnorm(qmul(turn, self.q[m]))
            self._world_cache[m] = None

        self._wrap_members_if_periodic(members)

        after = self._depth(members)
        if after > before + 1e-9:
            for m, (op, oq, ow) in zip(members, old):
                self.pos[m] = op
                self.q[m] = oq
                self._world_cache[m] = ow
        else:
            for m in members:
                self.grid.insert(m, self.pos[m])

    # ------------------------------------------------------------------
    # Swept clash check for settle & complex pose transitions
    # ------------------------------------------------------------------
    def _sweep_settle_path(
        self,
        anchor: int,
        partner: int,
        pose_from: int,
        pose_to: int,
        rel_pos_0: np.ndarray,
        rel_q_0: np.ndarray,
        rel_pos_1: np.ndarray,
        rel_q_1: np.ndarray,
        baseline_overlap_nm: float,
        baseline_pair_overlap: Optional[np.ndarray],
        strategy: str,
        samples: int = 10,
        check_externals: bool = True,
    ) -> Tuple[bool, float, str]:
        """Sweep anchor-vs-partner AND complex-vs-external overlap along u in [0, 1]."""
        pos_a = self.pos[anchor]
        q_a = self.q[anchor]
        rot_a = qmat(q_a)
        rad_a = float(self.cast[int(self.agent_types[anchor])].bead_radius_nm)
        rad_p = float(self.cast[int(self.agent_types[partner])].bead_radius_nm)
        lb_p = self._local_beads(partner)

        exclude = {anchor, partner}
        for hp in self.held_partners[anchor]:
            exclude.add(hp.partner)

        # Pre-gather candidate external neighbors around anchor + partner envelope
        ext_search = (
            max(self.extents_per_cast[int(self.agent_types[anchor])][pose_from],
                self.extents_per_cast[int(self.agent_types[anchor])][pose_to])
            + float(max(np.linalg.norm(rel_pos_0), np.linalg.norm(rel_pos_1)))
            + self._extent_of(partner)
            + self._max_extent
        )
        neighbors: List[Tuple[int, np.ndarray, float]] = []
        if check_externals:
            for j in self.grid.query(pos_a, ext_search):
                if j in exclude or not self.active[j]:
                    continue
                neighbors.append(
                    (j, self._world_beads(j), float(self.cast[int(self.agent_types[j])].bead_radius_nm))
                )

        # Evaluate samples u in (0, 1]
        u_split = 0.6
        max_excess = 0.0
        for s in range(1, samples + 1):
            u = float(s) / float(samples)
            if strategy == "SEAT_THEN_CLOSE":
                u_partner = min(1.0, u / u_split)
                u_pose = max(0.0, (u - u_split) / (1.0 - u_split))
            else:
                u_partner = u
                u_pose = u

            lb_a = self._local_beads(anchor, pose_idx=pose_to, blend_from=pose_from, blend_u=u_pose)
            wb_a = pos_a + lb_a @ rot_a.T

            rp = (1.0 - u_partner) * rel_pos_0 + u_partner * rel_pos_1
            rq = qslerp(rel_q_0, rel_q_1, u_partner)
            pos_p = pos_a + rot_a @ rp
            q_p = qnorm(qmul(q_a, rq))
            wb_p = pos_p + lb_p @ qmat(q_p).T

            # 1. Anchor vs settling partner beyond crystal baseline
            ov_ap = _pair_excess_overlap(
                wb_a, rad_a, wb_p, rad_p, baseline_overlap_nm, baseline_pair_overlap, None
            )
            if ov_ap > max_excess:
                max_excess = ov_ap
            if ov_ap > CLASH_EPS_NM:
                return False, ov_ap, f"anchor-partner clash ({ov_ap:.2f} nm beyond baseline)"

            # 2. Anchor vs already-held partners (for multi-partner complexes)
            for hp in self.held_partners[anchor]:
                if hp.partner == partner:
                    continue
                rad_h = float(self.cast[int(self.agent_types[hp.partner])].bead_radius_nm)
                wb_h = self._world_beads(hp.partner)
                ov_ah = _pair_excess_overlap(
                    wb_a, rad_a, wb_h, rad_h, hp.baseline_overlap_nm, hp.baseline_pair_overlap, None
                )
                if ov_ah > CLASH_EPS_NM:
                    return False, ov_ah, f"held-partner clash ({ov_ah:.2f} nm beyond baseline)"

            # 3. Wall bounds (for WALL_BOUNCE) & external neighbors
            if check_externals:
                if not self.periodic:
                    wp_a = self._wall_penetration(wb_a, rad_a)
                    wp_p = self._wall_penetration(wb_p, rad_p)
                    if wp_a > CLASH_EPS_NM or wp_p > CLASH_EPS_NM:
                        wp = max(wp_a, wp_p)
                        return False, wp, f"wall clash ({wp:.2f} nm)"

                for j, wb_j, rad_j in neighbors:
                    ov_aj = _pair_excess_overlap(wb_a, rad_a, wb_j, rad_j, 0.0, None, self._box_for_wrap)
                    if ov_aj > CLASH_EPS_NM:
                        return False, ov_aj, f"neighbor clash ({ov_aj:.2f} nm)"
                    ov_pj = _pair_excess_overlap(wb_p, rad_p, wb_j, rad_j, 0.0, None, self._box_for_wrap)
                    if ov_pj > CLASH_EPS_NM:
                        return False, ov_pj, f"partner-neighbor clash ({ov_pj:.2f} nm)"

        return True, max_excess, ""

    def _sweep_complex_pose_transition(
        self,
        anchor: int,
        pose_from: int,
        pose_to: int,
        target_rel_map: Dict[int, Tuple[np.ndarray, np.ndarray]],
        samples: int = 8,
    ) -> Tuple[bool, bool, str]:
        """Sweep complex pose transition (anchor vs held partners + external neighbors).

        Returns ``(ok, partner_clashed, reason)``.
        """
        pos_a = self.pos[anchor]
        q_a = self.q[anchor]
        rot_a = qmat(q_a)
        rad_a = float(self.cast[int(self.agent_types[anchor])].bead_radius_nm)
        held = self.held_partners[anchor]
        exclude = {anchor} | {hp.partner for hp in held}

        ext_search = (
            max(self.extents_per_cast[int(self.agent_types[anchor])][pose_from],
                self.extents_per_cast[int(self.agent_types[anchor])][pose_to])
            + self._max_extent
        )
        neighbors: List[Tuple[np.ndarray, float]] = []
        for j in self.grid.query(pos_a, ext_search):
            if j in exclude or not self.active[j]:
                continue
            neighbors.append(
                (self._world_beads(j), float(self.cast[int(self.agent_types[j])].bead_radius_nm))
            )

        for s in range(1, samples + 1):
            u = float(s) / float(samples)
            lb_a = self._local_beads(anchor, pose_idx=pose_to, blend_from=pose_from, blend_u=u)
            wb_a = pos_a + lb_a @ rot_a.T

            for hp in held:
                p = hp.partner
                rad_p = float(self.cast[int(self.agent_types[p])].bead_radius_nm)
                lb_p = self._local_beads(p)
                t_p = int(self.agent_types[p])
                if t_p in target_rel_map:
                    t_pos, t_q = target_rel_map[t_p]
                    rp = (1.0 - u) * hp.rel_pos + u * t_pos
                    rq = qslerp(hp.rel_quat, t_q, u)
                else:
                    rp = hp.rel_pos
                    rq = hp.rel_quat
                pos_p = pos_a + rot_a @ rp
                q_p = qnorm(qmul(q_a, rq))
                wb_p = pos_p + lb_p @ qmat(q_p).T

                ov_ap = _pair_excess_overlap(
                    wb_a, rad_a, wb_p, rad_p, hp.baseline_overlap_nm, hp.baseline_pair_overlap, None
                )
                if ov_ap > CLASH_EPS_NM:
                    return False, True, f"complex pose transition clash ({ov_ap:.2f} nm beyond baseline)"

                if not self.periodic and self._wall_penetration(wb_p, rad_p) > CLASH_EPS_NM:
                    return False, False, "complex pose transition wall clash"
                for wb_j, rad_j in neighbors:
                    if _pair_excess_overlap(wb_p, rad_p, wb_j, rad_j, 0.0, None, self._box_for_wrap) > CLASH_EPS_NM:
                        return False, False, "complex pose transition neighbor clash"

            if not self.periodic and self._wall_penetration(wb_a, rad_a) > CLASH_EPS_NM:
                return False, False, "complex pose transition wall clash"
            for wb_j, rad_j in neighbors:
                if _pair_excess_overlap(wb_a, rad_a, wb_j, rad_j, 0.0, None, self._box_for_wrap) > CLASH_EPS_NM:
                    return False, False, "complex pose transition neighbor clash"

        return True, False, ""

    # ------------------------------------------------------------------
    # Live blend & settle progression
    # ------------------------------------------------------------------
    def _advance_blends_and_settles(self, t_end: float, dt: float, substep_t: float) -> None:
        if not self._has_any_brain:
            return
        for i in range(self.n):
            if not self.active[i]:
                continue
            st = self.active_settle[i]
            if st is None and (self.pose_blend_from[i] < 0 or self.pose_blend_u[i] >= 1.0):
                continue

            # 1. Active settle (drives BOTH partner settle & anchor blend on shared u)
            if st is not None:
                if st.duration_ns <= 1e-12:
                    u = 1.0
                else:
                    u = min(1.0, max(0.0, (t_end - st.start_ns) / st.duration_ns))

                if st.strategy == "SEAT_THEN_CLOSE":
                    u_split = 0.6
                    u_partner = min(1.0, u / u_split)
                    u_pose = max(0.0, (u - u_split) / (1.0 - u_split))
                else:
                    u_partner = u
                    u_pose = u

                self.pose_index[i] = st.pose_to
                self.pose_blend_from[i] = st.pose_from if u_pose < 1.0 else -1
                self.pose_blend_u[i] = u_pose
                self._world_cache[i] = None

                # Nominal relative transform
                rp_nom = (1.0 - u_partner) * st.rel_pos_0 + u_partner * st.rel_pos_1
                rq_nom = qslerp(st.rel_quat_0, st.rel_quat_1, u_partner)

                # Shrinking Brownian jitter (vanishes cleanly at u == 1.0)
                p = st.partner
                k_p = int(self.agent_types[p])
                mob_p = float(self.cast[k_p].mobility)
                tumb_p = float(self.cast[k_p].tumbling)
                if u < 1.0 - 1e-9 and mob_p > 0.0:
                    r_p = self.hydro_radius[k_p]
                    d_t_p = (TRANSLATION / r_p) * mob_p
                    d_r_p = (ROTATION / (r_p ** 3)) * mob_p * max(0.0, tumb_p)
                    st.jitter_pos = 0.5 * st.jitter_pos + self.motion_rng.normal(size=3) * (
                        0.25 * math.sqrt(2.0 * d_t_p * dt)
                    )
                    st.jitter_rot = 0.5 * st.jitter_rot + self.motion_rng.normal(size=3) * (
                        0.25 * math.sqrt(2.0 * d_r_p * dt)
                    )
                    amp = 1.0 - u
                    rp_try = rp_nom + amp * st.jitter_pos
                    rq_try = qnorm(qmul(qvec(amp * st.jitter_rot), rq_nom))
                else:
                    rp_try = rp_nom
                    rq_try = rq_nom

                rot_a = qmat(self.q[i])
                self.pos[p] = self.pos[i] + rot_a @ rp_try
                self.q[p] = qnorm(qmul(self.q[i], rq_try))
                self._world_cache[p] = None

                # Fall back to jitter-free nominal if jitter would clash
                if u < 1.0 - 1e-9 and self._depth(self._body_members(i)) > CLASH_EPS_NM:
                    self.pos[p] = self.pos[i] + rot_a @ rp_nom
                    self.q[p] = qnorm(qmul(self.q[i], rq_nom))
                    self._world_cache[p] = None
                self.grid.insert(p, self.pos[p])

                if u >= 1.0 - 1e-12:
                    # Finish settle: lock partner onto held_partners & arm ES timers!
                    self.active_settle[i] = None
                    self.settling_as_partner[p] = -1
                    self.pose_blend_from[i] = -1
                    self.pose_blend_u[i] = 1.0
                    self._world_cache[i] = None

                    hp = _HeldPartner(
                        partner=p,
                        dock_id=st.dock_id,
                        rel_pos=st.rel_pos_1.copy(),
                        rel_quat=st.rel_quat_1.copy(),
                        flipped=st.flipped,
                        baseline_overlap_nm=st.baseline_overlap_nm,
                        baseline_pair_overlap=st.baseline_pair_overlap,
                    )
                    self.held_partners[i].append(hp)
                    self.anchor_of[p] = i
                    self.pos[p] = self.pos[i] + rot_a @ hp.rel_pos
                    self.q[p] = qnorm(qmul(self.q[i], hp.rel_quat))
                    self._world_cache[p] = None
                    self.grid.insert(p, self.pos[p])

                    brain = self.cast[int(self.agent_types[i])].brain
                    dest_node = brain.node(st.dest_node_id) if brain is not None else None
                    if dest_node is not None and dest_node.kind == NODE_POSE:
                        self.node_id[i] = dest_node.node_id
                        self.events.append(
                            EventRecord(
                                frame=self.frame,
                                substep_t=substep_t,
                                kind="POSE",
                                agent=i,
                                node_id=dest_node.node_id,
                                partner=p,
                                pose_index=int(self.pose_index[i]),
                            )
                        )
                        self._arm_pose_triggers(i, dest_node, t_now=t_end)
                    elif dest_node is not None:
                        self._advance_from_node(i, dest_node.node_id, t_end, substep_t, hops=0)
                continue

            # 2. Normal conformational blend (non-settle)
            if self.pose_blend_from[i] >= 0 and self.pose_blend_u[i] < 1.0:
                dur = float(self.pose_blend_duration_ns[i])
                if dur <= 1e-12:
                    u = 1.0
                else:
                    u = min(1.0, max(0.0, (t_end - float(self.pose_blend_start_ns[i])) / dur))
                self.pose_blend_u[i] = u
                self._world_cache[i] = None

                # Interpolate held partner complex_partners transforms if any
                if self.held_partners[i]:
                    rot_a = qmat(self.q[i])
                    for hp in self.held_partners[i]:
                        if hp.blend_target_rel_pos is not None and hp.blend_start_rel_pos is not None:
                            hp.rel_pos = (1.0 - u) * hp.blend_start_rel_pos + u * hp.blend_target_rel_pos
                            hp.rel_quat = qslerp(hp.blend_start_rel_quat, hp.blend_target_rel_quat, u)
                            p = hp.partner
                            self.pos[p] = self.pos[i] + rot_a @ hp.rel_pos
                            self.q[p] = qnorm(qmul(self.q[i], hp.rel_quat))
                            self._world_cache[p] = None
                            self.grid.insert(p, self.pos[p])
                            if u >= 1.0 - 1e-12:
                                hp.blend_start_rel_pos = None
                                hp.blend_start_rel_quat = None
                                hp.blend_target_rel_pos = None
                                hp.blend_target_rel_quat = None

                if u >= 1.0 - 1e-12:
                    self.pose_blend_from[i] = -1
                    self.pose_blend_u[i] = 1.0
                    self._world_cache[i] = None
                    # Fire immediate non-trigger outgoing edge (e.g. TS1 -> TS2 -> TS3 -> CheckChance)
                    self._maybe_fire_immediate_after_blend(i, t_end, substep_t)

    def _maybe_fire_immediate_after_blend(self, i: int, t_now: float, substep_t: float) -> None:
        if self.pending_immediate_fired[i]:
            return
        brain = self.cast[int(self.agent_types[i])].brain
        if brain is None or not self.node_id[i]:
            return
        cur = brain.node(self.node_id[i])
        if cur is None or cur.kind != NODE_POSE:
            return
        # Immediate edges are children that are NOT WAIT and NOT PROXIMITY
        immediate_targets = [
            cid
            for cid in cur.outputs
            if cid and (brain.node(cid) is not None) and brain.node(cid).kind not in (NODE_WAIT, NODE_PROXIMITY)
        ]
        if immediate_targets:
            self.pending_immediate_fired[i] = True
            self._advance_from_node(i, immediate_targets[0], t_now, substep_t, hops=0)

    # ------------------------------------------------------------------
    # Competing-rate WAIT arbitration
    # ------------------------------------------------------------------
    def _arm_pose_triggers(self, i: int, pose_node, t_now: float) -> None:
        """Arm continuous competing-rate WAIT clocks upon entering a POSE node."""
        self.wait_deadline_ns[i] = math.inf
        self.wait_winner_node_id[i] = ""
        self.pending_immediate_fired[i] = False

        brain = self.cast[int(self.agent_types[i])].brain
        if brain is None:
            return

        exp_nodes: List[Tuple[str, float]] = []   # (node_id, rate_per_ns)
        fixed_candidates: List[Tuple[float, str]] = []  # (deadline_ns, node_id)

        for cid in pose_node.outputs:
            if not cid:
                continue
            child = brain.node(cid)
            if child is None or child.kind != NODE_WAIT:
                continue
            if child.wait_physical_ns is not None:
                dur_ns = float(child.wait_physical_ns)
            else:
                dur_ns = float(child.wait_frames) * self.ns_per_frame

            if child.wait_mode == WAIT_FIXED:
                fixed_candidates.append((t_now + max(0.0, dur_ns), child.node_id))
            else:
                # WAIT_HALF_LIFE
                if dur_ns <= 1e-12:
                    fixed_candidates.append((t_now, child.node_id))
                else:
                    rate = math.log(2.0) / dur_ns
                    exp_nodes.append((child.node_id, rate))

        candidates: List[Tuple[float, str]] = list(fixed_candidates)
        if exp_nodes:
            total_rate = sum(r for _, r in exp_nodes)
            dt_exp = float(self.brain_rng.exponential(1.0 / total_rate))
            # Pick winner with probability rate_k / total_rate
            u = float(self.brain_rng.random()) * total_rate
            acc = 0.0
            winner_id = exp_nodes[-1][0]
            for nid, r in exp_nodes:
                acc += r
                if u <= acc:
                    winner_id = nid
                    break
            candidates.append((t_now + dt_exp, winner_id))

        if candidates:
            min_t = min(t for t, _ in candidates)
            tied = [nid for t, nid in candidates if abs(t - min_t) <= 1e-12]
            winner = tied[0] if len(tied) == 1 else tied[int(self.brain_rng.integers(len(tied)))]
            self.wait_deadline_ns[i] = min_t
            self.wait_winner_node_id[i] = winner

    def _clear_agent_encounters(self, i: int, *, keep_release_guards: bool = False) -> None:
        to_del = [
            k
            for k, tr in self.encounters.items()
            if k[0] == i and not (keep_release_guards and not tr.armed and tr.suppress_near_miss)
        ]
        for k in to_del:
            del self.encounters[k]

    # ------------------------------------------------------------------
    # Proximity & orientation evaluation (every substep)
    # ------------------------------------------------------------------
    def _evaluate_proximities(self, t_end: float, dt: float, substep_t: float) -> None:
        if not self._has_any_proximity or self.n == 0:
            return
        # Quick collect of active agents currently in a pose with outgoing PROXIMITY nodes
        active_seekers: List[Tuple[int, Tuple]] = []
        for i in range(self.n):
            if not self.active[i] or self.active_settle[i] is not None:
                continue
            nid = self.node_id[i]
            if not nid:
                continue
            pnodes = self._pose_prox_nodes.get((int(self.agent_types[i]), nid))
            if pnodes:
                active_seekers.append((i, pnodes))
        if not active_seekers:
            return
        if len(active_seekers) > 1:
            perm = self.brain_rng.permutation(len(active_seekers))
            seekers_ordered = [active_seekers[int(k)] for k in perm]
        else:
            seekers_ordered = active_seekers

        for i, prox_nodes in seekers_ordered:
            if not self.active[i] or self.active_settle[i] is not None:
                continue
            brain = self.cast[int(self.agent_types[i])].brain
            if brain is None:
                continue

            ext_i = self._extent_of(i)
            rad_i = float(self.cast[int(self.agent_types[i])].bead_radius_nm)
            wb_i = self._world_beads(i)
            already_held = {hp.partner for hp in self.held_partners[i]}

            # Query candidate neighbors once using max reach across proximity nodes
            max_search_r = ext_i + self._max_extent + self._max_dock_reach + 1.0
            nearby = set(self.grid.query(self.pos[i], max_search_r))

            # Also keep any currently-tracked partners in our scan so exit hysteresis always fires!
            tracked_partners = {
                key[1] for key in self.encounters if key[0] == i
            }
            candidates = nearby | tracked_partners

            agent_transitioned = False
            for pnode in prox_nodes:
                if agent_transitioned:
                    break
                cdock = self.docks.get(pnode.dock_id)
                if cdock is None:
                    continue
                dock = cdock.spec
                tol_nm = float(dock.capture_offset_nm)
                tol_deg = float(dock.capture_rotation_deg)
                hyst_nm = tol_nm * HYSTERESIS_FACTOR
                contact_gap = cdock.contact_gap_nm
                hyst_gap = contact_gap * HYSTERESIS_FACTOR

                # Inspect downstream node for contact-time hazard CheckChance
                pass_id = pnode.outputs[0] if len(pnode.outputs) > 0 else ""
                fail_id = pnode.outputs[1] if len(pnode.outputs) > 1 else ""
                pass_node = brain.node(pass_id) if pass_id else None
                use_hazard = (
                    pass_node is not None
                    and pass_node.kind == NODE_CHANCE
                    and pass_node.use_contact_hazard
                    and float(dock.ref_contact_ns) > 0.0
                )

                # Evaluate candidates sorted deterministically (closest first on ties)
                scored_qualified: List[Tuple[float, int, float, float, bool]] = []

                for j in sorted(candidates):
                    if j == i or j in already_held:
                        continue
                    key = (i, j, pnode.node_id)
                    if (
                        not self.active[j]
                        or int(self.agent_types[j]) != dock.partner_type
                        or int(self.anchor_of[j]) >= 0
                        or int(self.settling_as_partner[j]) >= 0
                        or len(self.held_partners[j]) > 0
                    ):
                        self.encounters.pop(key, None)
                        continue

                    # Fast center-distance culling for untracked pairs
                    dp = _min_image_diff(self.pos[j] - self.pos[i], self._box_for_wrap)
                    center_dist = float(np.linalg.norm(dp))
                    ext_j = self._extent_of(j)
                    patch_reach = (
                        float(np.linalg.norm(cdock.patch_target_local))
                        + float(np.linalg.norm(cdock.patch_partner))
                        + hyst_nm
                    )
                    max_relevant = max(ext_i + ext_j + hyst_gap, patch_reach)
                    tracker = self.encounters.get(key)
                    if tracker is None and center_dist > max_relevant + 1e-6:
                        continue

                    offset_nm, rot_deg, matched_flipped = _evaluate_dock_geometry(
                        cdock, self.pos[i], self.q[i], self.pos[j], self.q[j], self._box_for_wrap
                    )
                    rad_j = float(self.cast[int(self.agent_types[j])].bead_radius_nm)
                    if center_dist <= ext_i + ext_j + hyst_gap + 0.5:
                        bead_gap = _pair_min_gap(
                            wb_i, rad_i, self._world_beads(j), rad_j, self._box_for_wrap
                        )
                    else:
                        bead_gap = center_dist - (ext_i + ext_j)

                    in_patch = offset_nm <= tol_nm
                    in_contact_now = in_patch or (bead_gap <= contact_gap)
                    outside_patch_hyst = offset_nm > hyst_nm
                    outside_contact_hyst = outside_patch_hyst and (bead_gap > hyst_gap)
                    qualified_now = in_patch and (rot_deg <= tol_deg)

                    score_now = max(
                        offset_nm / max(tol_nm, 1e-6),
                        rot_deg / max(tol_deg, 1e-6),
                    )
                    if tracker is None:
                        if not in_contact_now:
                            continue
                        tracker = _EncounterState(
                            in_contact=True,
                            armed=True,
                            qualified_this_contact=False,
                            suppress_near_miss=False,
                            best_offset_nm=offset_nm,
                            best_rot_deg=rot_deg,
                            best_score=score_now,
                        )
                        self.encounters[key] = tracker
                        self.funnel[pnode.node_id]["contacts"] += 1
                        self.events.append(
                            EventRecord(
                                frame=self.frame,
                                substep_t=substep_t,
                                kind="CONTACT",
                                agent=i,
                                node_id=pnode.node_id,
                                partner=j,
                                offset_nm=offset_nm,
                                rotation_deg=rot_deg,
                                limit_offset_nm=tol_nm,
                                limit_rotation_deg=tol_deg,
                            )
                        )
                    else:
                        # Re-arm once partner leaves the 1.35 * tol outer patch shell
                        if not tracker.armed and outside_patch_hyst:
                            tracker.armed = True
                            tracker.suppress_near_miss = False

                        if not tracker.in_contact and in_contact_now:
                            tracker.in_contact = True
                            tracker.qualified_this_contact = False
                            tracker.best_offset_nm = offset_nm
                            tracker.best_rot_deg = rot_deg
                            tracker.best_score = score_now
                            tracker.hazard_attempted = False
                            tracker.chance_node_id = ""
                            if not tracker.suppress_near_miss:
                                self.funnel[pnode.node_id]["contacts"] += 1
                                self.events.append(
                                    EventRecord(
                                        frame=self.frame,
                                        substep_t=substep_t,
                                        kind="CONTACT",
                                        agent=i,
                                        node_id=pnode.node_id,
                                        partner=j,
                                        offset_nm=offset_nm,
                                        rotation_deg=rot_deg,
                                        limit_offset_nm=tol_nm,
                                        limit_rotation_deg=tol_deg,
                                    )
                                )
                        elif tracker.in_contact:
                            # Track single closest-to-qualifying snapshot during this contact
                            if score_now < tracker.best_score:
                                tracker.best_score = score_now
                                tracker.best_offset_nm = offset_nm
                                tracker.best_rot_deg = rot_deg

                    # Handle contact exit past outer hysteresis shell
                    if tracker.in_contact and outside_contact_hyst:
                        was_qualified = tracker.qualified_this_contact
                        was_suppressed = tracker.suppress_near_miss
                        best_off = tracker.best_offset_nm
                        best_rot = tracker.best_rot_deg
                        had_hazard_attempt = tracker.hazard_attempted
                        hz_chance_id = tracker.chance_node_id

                        # Clean up tracker (now separated & re-armed)
                        del self.encounters[key]

                        if was_suppressed:
                            continue

                        if had_hazard_attempt and not agent_transitioned:
                            # Partner left qualified window without binding under contact hazard
                            self.funnel[pnode.node_id]["failed_chance"] += 1
                            if hz_chance_id and hz_chance_id in self.funnel:
                                self.funnel[hz_chance_id]["failed_chance"] += 1
                            p_name = self.cast[int(self.agent_types[j])].name
                            self.events.append(
                                EventRecord(
                                    frame=self.frame,
                                    substep_t=substep_t,
                                    kind="CHANCE_FAIL",
                                    agent=i,
                                    node_id=hz_chance_id or pnode.node_id,
                                    partner=j,
                                    offset_nm=best_off,
                                    rotation_deg=best_rot,
                                    limit_offset_nm=tol_nm,
                                    limit_rotation_deg=tol_deg,
                                    reason=f"{p_name} #{int(self.copy_number[j])} contact chance did not bind",
                                )
                            )
                            hz_node = brain.node(hz_chance_id) if hz_chance_id else None
                            hz_fail = hz_node.outputs[1] if (hz_node is not None and len(hz_node.outputs) > 1) else ""
                            if hz_fail:
                                self._advance_from_node(i, hz_fail, t_end, substep_t, hops=0)
                                agent_transitioned = True
                                break
                            continue

                        if not was_qualified:
                            p_name = self.cast[int(self.agent_types[j])].name
                            p_num = int(self.copy_number[j])
                            if best_off <= tol_nm and best_rot > tol_deg:
                                reason = f"{p_name} #{p_num} missed: rotation {best_rot:.0f} deg > {tol_deg:.0f} deg"
                            elif best_rot <= tol_deg and best_off > tol_nm:
                                reason = f"{p_name} #{p_num} missed: offset {best_off:.2f} nm > {tol_nm:.2f} nm"
                            else:
                                reason = (
                                    f"{p_name} #{p_num} missed: offset {best_off:.2f} nm > {tol_nm:.2f} nm, "
                                    f"rotation {best_rot:.0f} deg > {tol_deg:.0f} deg"
                                )
                            self.events.append(
                                EventRecord(
                                    frame=self.frame,
                                    substep_t=substep_t,
                                    kind="NEAR_MISS",
                                    agent=i,
                                    node_id=pnode.node_id,
                                    partner=j,
                                    offset_nm=best_off,
                                    rotation_deg=best_rot,
                                    limit_offset_nm=tol_nm,
                                    limit_rotation_deg=tol_deg,
                                    reason=reason,
                                )
                            )
                            if fail_id:
                                self._advance_from_node(i, fail_id, t_end, substep_t, hops=0)
                                agent_transitioned = True
                                break
                        continue

                    # Check qualification (first passage or ongoing hazard window)
                    if qualified_now and tracker.armed:
                        scored_qualified.append((offset_nm, j, offset_nm, rot_deg, matched_flipped))

                if agent_transitioned or not scored_qualified:
                    continue

                scored_qualified.sort(key=lambda item: (item[0], item[1]))
                for _, j, offset_nm, rot_deg, matched_flipped in scored_qualified:
                    key = (i, j, pnode.node_id)
                    tracker = self.encounters.get(key)
                    if tracker is None or not tracker.armed:
                        continue

                    if not tracker.qualified_this_contact:
                        tracker.qualified_this_contact = True
                        self.funnel[pnode.node_id]["oriented"] += 1

                    if use_hazard and pass_node is not None:
                        p_chance = min(1.0, max(0.0, float(pass_node.chance)))
                        t_ref = float(dock.ref_contact_ns)
                        if p_chance <= 0.0:
                            p_sub = 0.0
                        elif p_chance >= 1.0:
                            p_sub = 1.0
                        else:
                            p_sub = 1.0 - (1.0 - p_chance) ** (dt / t_ref)

                        tracker.hazard_attempted = True
                        tracker.chance_node_id = pass_node.node_id
                        if float(self.brain_rng.random()) < p_sub:
                            tracker.armed = False
                            tracker.hazard_attempted = False
                            ctx = {
                                "partner": j,
                                "dock_id": pnode.dock_id,
                                "flipped": matched_flipped,
                                "offset_nm": offset_nm,
                                "rotation_deg": rot_deg,
                                "prox_node_id": pnode.node_id,
                                "chance_node_id": pass_node.node_id,
                            }
                            next_id = pass_node.outputs[0] if len(pass_node.outputs) > 0 else ""
                            if next_id:
                                changed = self._advance_from_node(
                                    i, next_id, t_end, substep_t, hops=0, ctx=ctx
                                )
                                if changed:
                                    agent_transitioned = True
                                    break
                    else:
                        # First-passage one-shot evaluation; disarm until leaving 1.35 * tol
                        tracker.armed = False
                        ctx = {
                            "partner": j,
                            "dock_id": pnode.dock_id,
                            "flipped": matched_flipped,
                            "offset_nm": offset_nm,
                            "rotation_deg": rot_deg,
                            "prox_node_id": pnode.node_id,
                            "chance_node_id": "",
                        }
                        if pass_id:
                            changed = self._advance_from_node(
                                i, pass_id, t_end, substep_t, hops=0, ctx=ctx
                            )
                            if changed:
                                agent_transitioned = True
                                break

    # ------------------------------------------------------------------
    # Wait trigger evaluation
    # ------------------------------------------------------------------
    def _evaluate_waits(self, t_start: float, t_end: float) -> None:
        if not self._has_any_brain or self.n == 0:
            return
        due = np.flatnonzero(self.active & (self.wait_deadline_ns <= t_end + 1e-12))
        if due.size == 0:
            return
        if due.size > 1:
            due = due[self.brain_rng.permutation(due.size)]
        for raw_i in due:
            i = int(raw_i)
            if not self.active[i] or self.active_settle[i] is not None:
                continue
            hops = 0
            while (
                self.active[i]
                and self.active_settle[i] is None
                and self.wait_deadline_ns[i] <= t_end + 1e-12
            ):
                if hops >= MAX_HOPS_PER_SUBSTEP:
                    self._warn_once(
                        f"loop:{i}:{self.node_id[i]}",
                        f"Infinite zero-time loop detected at node '{self.node_id[i]}' "
                        f"(exceeded {MAX_HOPS_PER_SUBSTEP} hops in one substep); pausing.",
                    )
                    self.wait_deadline_ns[i] = math.inf
                    break
                t_fire = max(t_start, float(self.wait_deadline_ns[i]))
                frame_start_ns = (self.frame - 1) * self.ns_per_frame
                substep_t = min(1.0 - 1e-9, max(0.0, (t_fire - frame_start_ns) / self.ns_per_frame))
                win_id = self.wait_winner_node_id[i]
                self.wait_deadline_ns[i] = math.inf
                self.wait_winner_node_id[i] = ""

                brain = self.cast[int(self.agent_types[i])].brain
                wnode = brain.node(win_id) if (brain is not None and win_id) else None
                if wnode is None:
                    break
                self.events.append(
                    EventRecord(
                        frame=self.frame,
                        substep_t=substep_t,
                        kind="WAIT_WIN",
                        agent=i,
                        node_id=win_id,
                    )
                )
                next_id = wnode.outputs[0] if wnode.outputs else ""
                if not next_id:
                    break
                self._advance_from_node(i, next_id, t_fire, substep_t, hops=hops + 1)
                hops += 1

    # ------------------------------------------------------------------
    # Graph execution engine (all 8 node kinds)
    # ------------------------------------------------------------------
    def _advance_from_node(
        self,
        i: int,
        target_id: str,
        t_now: float,
        substep_t: float,
        hops: int = 0,
        ctx: Optional[Dict[str, object]] = None,
    ) -> bool:
        """Execute graph nodes starting at ``target_id`` until resting in a POSE or aborting.

        Returns True if agent ``i`` changed state / started settle / transitioned.
        """
        brain = self.cast[int(self.agent_types[i])].brain
        if brain is None or not target_id:
            return False

        cur_id = target_id
        local_ctx = dict(ctx) if ctx is not None else {}

        while cur_id:
            if hops >= MAX_HOPS_PER_SUBSTEP:
                self._warn_once(
                    f"loop:{i}:{cur_id}",
                    f"Infinite zero-time loop detected at node '{cur_id}' "
                    f"(exceeded {MAX_HOPS_PER_SUBSTEP} hops in one substep); pausing.",
                )
                return False
            hops += 1

            node = brain.node(cur_id)
            if node is None:
                return False

            if node.kind == NODE_BACK_TO:
                cur_id = node.target_node_id
                continue

            if node.kind == NODE_POSE:
                return self._enter_pose(i, node, t_now, substep_t, hops)

            if node.kind == NODE_CHANCE:
                p_chance = min(1.0, max(0.0, float(node.chance)))
                passed = float(self.brain_rng.random()) < p_chance
                if passed:
                    local_ctx["chance_node_id"] = node.node_id
                    cur_id = node.outputs[0] if len(node.outputs) > 0 else ""
                    continue
                else:
                    if node.node_id in self.funnel:
                        self.funnel[node.node_id]["failed_chance"] += 1
                    prox_id = str(local_ctx.get("prox_node_id", ""))
                    if prox_id and prox_id in self.funnel:
                        self.funnel[prox_id]["failed_chance"] += 1
                    partner = int(local_ctx.get("partner", -1))
                    self.events.append(
                        EventRecord(
                            frame=self.frame,
                            substep_t=substep_t,
                            kind="CHANCE_FAIL",
                            agent=i,
                            node_id=node.node_id,
                            partner=partner,
                            offset_nm=float(local_ctx.get("offset_nm", 0.0)),
                            rotation_deg=float(local_ctx.get("rotation_deg", 0.0)),
                            reason=f"Chance roll failed ({p_chance * 100.0:.0f}%)",
                        )
                    )
                    fail_id = node.outputs[1] if len(node.outputs) > 1 else ""
                    if fail_id:
                        cur_id = fail_id
                        continue
                    return False

            if node.kind == NODE_BIND:
                return self._execute_bind(i, node, t_now, substep_t, local_ctx)

            if node.kind == NODE_REACT:
                ok = self._execute_react(i, node, t_now, substep_t)
                if not ok:
                    return False
                cur_id = node.outputs[0] if node.outputs else ""
                continue

            if node.kind == NODE_RELEASE:
                self._execute_release(i, node, t_now, substep_t)
                cur_id = node.outputs[0] if node.outputs else ""
                continue

            if node.kind == NODE_WAIT:
                # Reached a Wait directly (unusual, arm it on current pose)
                if node.wait_physical_ns is not None:
                    dur_ns = float(node.wait_physical_ns)
                else:
                    dur_ns = float(node.wait_frames) * self.ns_per_frame
                if node.wait_mode == WAIT_FIXED or dur_ns <= 1e-12:
                    dt_w = max(0.0, dur_ns)
                else:
                    dt_w = float(self.brain_rng.exponential(dur_ns / math.log(2.0)))
                self.wait_deadline_ns[i] = t_now + dt_w
                self.wait_winner_node_id[i] = node.node_id
                return True

            if node.kind == NODE_PROXIMITY:
                return False

            return False

        return True

    def _enter_pose(self, i: int, pose_node, t_now: float, substep_t: float, hops: int) -> bool:
        new_pose = self._clamp_pose_index(i, pose_node.pose_index)
        old_pose = int(self.pose_index[i])
        t_idx = int(self.agent_types[i])
        blend_ns = self.sequence_durations[t_idx].get(
            pose_node.node_id, max(0.0, float(pose_node.blend_frames)) * self.ns_per_frame
        )

        # Build target relative transforms for held partners if specified on this complex pose
        target_rel_map: Dict[int, Tuple[np.ndarray, np.ndarray]] = {}
        if self.held_partners[i] and pose_node.complex_partners:
            hp_flip_by_type = {int(self.agent_types[hp.partner]): hp for hp in self.held_partners[i]}
            for p_type, rpos, rquat in pose_node.complex_partners:
                rp = np.asarray(rpos, dtype=np.float64)
                rq = qnorm(np.asarray(rquat, dtype=np.float64))
                hp = hp_flip_by_type.get(int(p_type))
                if hp is not None and hp.flipped and hp.dock_id in self.docks:
                    rq = qnorm(qmul(rq, self.docks[hp.dock_id].flip_quat))
                target_rel_map[int(p_type)] = (rp, rq)

        # If holding partner(s) and changing pose or partner geometry, sweep for clash beyond baseline!
        if self.held_partners[i] and (new_pose != old_pose or target_rel_map):
            ok, partner_clashed, reason = self._sweep_complex_pose_transition(
                i, old_pose, new_pose, target_rel_map
            )
            if not ok:
                self.events.append(
                    EventRecord(
                        frame=self.frame,
                        substep_t=substep_t,
                        kind="SETTLE_BLOCKED",
                        agent=i,
                        node_id=pose_node.node_id,
                        partner=self.held_partners[i][0].partner,
                        pose_index=new_pose,
                        reason=reason,
                    )
                )
                # Stay in current pose and re-arm its triggers so agent does not freeze
                brain = self.cast[t_idx].brain
                cur_pose = brain.node(self.node_id[i]) if (brain is not None and self.node_id[i]) else None
                if cur_pose is not None and cur_pose.kind == NODE_POSE:
                    self._arm_pose_triggers(i, cur_pose, t_now)
                return False

        # Commit transition into pose_node (preserve post-release hysteresis guards!)
        if self.node_id[i] != pose_node.node_id:
            self._clear_agent_encounters(i, keep_release_guards=True)
        self.node_id[i] = pose_node.node_id
        self.pose_index[i] = new_pose

        if blend_ns > 1e-12 and (new_pose != old_pose or target_rel_map or pose_node.sequence_group):
            self.pose_blend_from[i] = old_pose
            self.pose_blend_u[i] = 0.0
            self.pose_blend_start_ns[i] = t_now
            self.pose_blend_duration_ns[i] = blend_ns
            # Stage partner relative-transform blends if specified
            for hp in self.held_partners[i]:
                tp = int(self.agent_types[hp.partner])
                if tp in target_rel_map:
                    hp.blend_start_rel_pos = hp.rel_pos.copy()
                    hp.blend_start_rel_quat = hp.rel_quat.copy()
                    hp.blend_target_rel_pos, hp.blend_target_rel_quat = target_rel_map[tp]
        else:
            self.pose_blend_from[i] = -1
            self.pose_blend_u[i] = 1.0
            self.pose_blend_duration_ns[i] = 0.0
            if target_rel_map:
                rot_a = qmat(self.q[i])
                for hp in self.held_partners[i]:
                    tp = int(self.agent_types[hp.partner])
                    if tp in target_rel_map:
                        hp.rel_pos, hp.rel_quat = target_rel_map[tp]
                        p = hp.partner
                        self.pos[p] = self.pos[i] + rot_a @ hp.rel_pos
                        self.q[p] = qnorm(qmul(self.q[i], hp.rel_quat))
                        self._world_cache[p] = None
                        self.grid.insert(p, self.pos[p])

        self._world_cache[i] = None
        self.events.append(
            EventRecord(
                frame=self.frame,
                substep_t=substep_t,
                kind="POSE",
                agent=i,
                node_id=pose_node.node_id,
                pose_index=new_pose,
            )
        )
        self._arm_pose_triggers(i, pose_node, t_now)

        # If zero-duration blend and an immediate non-trigger outgoing edge exists, advance now
        if self.pose_blend_from[i] < 0:
            brain = self.cast[t_idx].brain
            if brain is not None:
                immediates = [
                    cid
                    for cid in pose_node.outputs
                    if cid
                    and brain.node(cid) is not None
                    and brain.node(cid).kind not in (NODE_WAIT, NODE_PROXIMITY)
                ]
                if immediates:
                    self.pending_immediate_fired[i] = True
                    self._advance_from_node(i, immediates[0], t_now, substep_t, hops=hops)
        return True

    def _compute_settle_plan(
        self,
        anchor: int,
        partner: int,
        bind_node,
        cdock: _CompiledDock,
        flipped: bool,
        dest_pose_idx: int,
        check_externals: bool = True,
    ) -> Tuple[bool, str, float, str, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Validate settle caps, duration, and swept clash (concurrent vs seat-then-close).

        Returns ``(ok, strategy, duration_ns, reason, rel_pos_0, rel_q_0, rel_pos_1, rel_q_1)``.
        """
        dp = _min_image_diff(self.pos[partner] - self.pos[anchor], self._box_for_wrap)
        rot_a = qmat(self.q[anchor])
        rel_pos_0 = rot_a.T @ dp
        rel_q_0 = qnorm(qmul(qconj(self.q[anchor]), self.q[partner]))

        if bind_node.settle_mode == SETTLE_HOLD:
            rel_pos_1 = rel_pos_0.copy()
            rel_q_1 = rel_q_0.copy()
            duration_ns = 0.0
            d_pos = 0.0
            d_rot_rad = 0.0
            d_rot_deg = 0.0
        else:
            rel_pos_1 = cdock.rel_pos.copy()
            rel_q_1 = cdock.rel_quat_flipped.copy() if flipped else cdock.rel_quat.copy()
            if float(np.dot(rel_q_0, rel_q_1)) < 0.0:
                rel_q_1 = -rel_q_1
            d_pos = float(np.linalg.norm(rel_pos_1 - rel_pos_0))
            d_rot_rad = qangle_rad(rel_q_0, rel_q_1)
            d_rot_deg = math.degrees(d_rot_rad)

            if bind_node.settle_mode == SETTLE_AUTO:
                if d_pos > float(bind_node.max_settle_nm) + 1e-9 or d_rot_deg > float(bind_node.max_settle_deg) + 1e-9:
                    reason = (
                        f"settle exceeds cap ({d_pos:.2f} nm / {d_rot_deg:.1f} deg; "
                        f"max {bind_node.max_settle_nm:.2f} nm / {bind_node.max_settle_deg:.1f} deg)"
                    )
                    return False, "", 0.0, reason, rel_pos_0, rel_q_0, rel_pos_1, rel_q_1

                # Velocity-capped physical settle duration in [SETTLE_MIN_FRAMES, SETTLE_MAX_FRAMES]
                ka = int(self.agent_types[anchor])
                kp = int(self.agent_types[partner])
                d_t_rel = (
                    (TRANSLATION / self.hydro_radius[ka]) * float(self.cast[ka].mobility)
                    + (TRANSLATION / self.hydro_radius[kp]) * float(self.cast[kp].mobility)
                )
                d_r_rel = (
                    (ROTATION / (self.hydro_radius[ka] ** 3))
                    * float(self.cast[ka].mobility)
                    * max(0.0, float(self.cast[ka].tumbling))
                    + (ROTATION / (self.hydro_radius[kp] ** 3))
                    * float(self.cast[kp].mobility)
                    * max(0.0, float(self.cast[kp].tumbling))
                )
                sigma_t_frame = math.sqrt(max(0.0, 6.0 * d_t_rel * self.ns_per_frame))
                sigma_r_frame = math.sqrt(max(0.0, 6.0 * d_r_rel * self.ns_per_frame))
                v_cap = max(0.05, SETTLE_SPEED_FACTOR * sigma_t_frame / self.ns_per_frame)
                w_cap = max(0.05, SETTLE_SPEED_FACTOR * sigma_r_frame / self.ns_per_frame)
                t_req = max(d_pos / v_cap, d_rot_rad / w_cap)
                frames_req = int(math.ceil(t_req / self.ns_per_frame)) if t_req > 0.0 else SETTLE_MIN_FRAMES
                frames_req = max(SETTLE_MIN_FRAMES, min(SETTLE_MAX_FRAMES, frames_req))
                duration_ns = float(frames_req) * self.ns_per_frame
            else:
                # SETTLE_FRAMES
                frames_req = max(0, int(bind_node.settle_frames))
                duration_ns = float(frames_req) * self.ns_per_frame

        pose_from = int(self.pose_index[anchor])
        sweep_samples = max(8, int(round(duration_ns / self.ns_per_frame)) * 2) if duration_ns > 0.0 else 4

        ok_conc, _, reason_conc = self._sweep_settle_path(
            anchor,
            partner,
            pose_from,
            dest_pose_idx,
            rel_pos_0,
            rel_q_0,
            rel_pos_1,
            rel_q_1,
            float(cdock.spec.baseline_overlap_nm),
            cdock.baseline_pair,
            strategy="CONCURRENT",
            samples=sweep_samples,
            check_externals=check_externals,
        )
        if ok_conc:
            return True, "CONCURRENT", duration_ns, "", rel_pos_0, rel_q_0, rel_pos_1, rel_q_1

        # Try seat-then-close fallback when concurrent closing clashes
        if pose_from != dest_pose_idx and bind_node.settle_mode != SETTLE_HOLD:
            ok_stc, _, reason_stc = self._sweep_settle_path(
                anchor,
                partner,
                pose_from,
                dest_pose_idx,
                rel_pos_0,
                rel_q_0,
                rel_pos_1,
                rel_q_1,
                float(cdock.spec.baseline_overlap_nm),
                cdock.baseline_pair,
                strategy="SEAT_THEN_CLOSE",
                samples=max(10, sweep_samples),
                check_externals=check_externals,
            )
            if ok_stc:
                return True, "SEAT_THEN_CLOSE", duration_ns, "", rel_pos_0, rel_q_0, rel_pos_1, rel_q_1
            reason_conc = reason_stc or reason_conc

        return False, "", 0.0, reason_conc, rel_pos_0, rel_q_0, rel_pos_1, rel_q_1

    def _execute_bind(
        self,
        i: int,
        bind_node,
        t_now: float,
        substep_t: float,
        ctx: Dict[str, object],
    ) -> bool:
        partner = int(ctx.get("partner", -1))
        dock_id = str(ctx.get("dock_id", ""))
        flipped = bool(ctx.get("flipped", False))
        offset_nm = float(ctx.get("offset_nm", 0.0))
        rot_deg = float(ctx.get("rotation_deg", 0.0))
        prox_id = str(ctx.get("prox_node_id", ""))
        chance_id = str(ctx.get("chance_node_id", ""))

        if partner < 0 or partner >= self.n or not self.active[partner]:
            return False
        # Automatic occupancy check: partner cannot already be bound or settling
        if (
            int(self.anchor_of[partner]) >= 0
            or int(self.settling_as_partner[partner]) >= 0
            or len(self.held_partners[partner]) > 0
            or self.active_settle[partner] is not None
        ):
            return False
        cdock = self.docks.get(dock_id)
        if cdock is None:
            return False

        brain = self.cast[int(self.agent_types[i])].brain
        dest_id = bind_node.outputs[0] if bind_node.outputs else ""
        dest_node = brain.node(dest_id) if (brain is not None and dest_id) else None
        dest_pose_idx = (
            self._clamp_pose_index(i, dest_node.pose_index)
            if (dest_node is not None and dest_node.kind == NODE_POSE)
            else int(self.pose_index[i])
        )

        ok, strategy, duration_ns, reason, rel_pos_0, rel_q_0, rel_pos_1, rel_q_1 = (
            self._compute_settle_plan(
                i, partner, bind_node, cdock, flipped, dest_pose_idx, check_externals=True
            )
        )
        if not ok:
            if prox_id and prox_id in self.funnel:
                self.funnel[prox_id]["blocked"] += 1
            if chance_id and chance_id in self.funnel:
                self.funnel[chance_id]["blocked"] += 1
            self.events.append(
                EventRecord(
                    frame=self.frame,
                    substep_t=substep_t,
                    kind="SETTLE_BLOCKED",
                    agent=i,
                    node_id=bind_node.node_id,
                    partner=partner,
                    offset_nm=offset_nm,
                    rotation_deg=rot_deg,
                    limit_offset_nm=float(cdock.spec.capture_offset_nm),
                    limit_rotation_deg=float(cdock.spec.capture_rotation_deg),
                    reason=f"blocked approach: {reason}",
                )
            )
            return False

        # Atomically claim partner and stop anchor's previous Pose wait timers
        self.wait_deadline_ns[i] = math.inf
        self.wait_winner_node_id[i] = ""
        self._clear_agent_encounters(i)

        # In periodic mode, bring partner into anchor's contiguous image
        if self.periodic:
            dp = _min_image_diff(self.pos[partner] - self.pos[i], self._box_for_wrap)
            self.pos[partner] = self.pos[i] + dp
            self._world_cache[partner] = None

        if prox_id and prox_id in self.funnel:
            self.funnel[prox_id]["bound"] += 1
        if chance_id and chance_id in self.funnel:
            self.funnel[chance_id]["bound"] += 1

        self.events.append(
            EventRecord(
                frame=self.frame,
                substep_t=substep_t,
                kind="BIND",
                agent=i,
                node_id=bind_node.node_id,
                partner=partner,
                pose_index=dest_pose_idx,
                offset_nm=offset_nm,
                rotation_deg=rot_deg,
                limit_offset_nm=float(cdock.spec.capture_offset_nm),
                limit_rotation_deg=float(cdock.spec.capture_rotation_deg),
            )
        )

        # Instant settle (SETTLE_HOLD or 0-frame SETTLE_FRAMES)
        if duration_ns <= 1e-12:
            hp = _HeldPartner(
                partner=partner,
                dock_id=dock_id,
                rel_pos=rel_pos_1.copy(),
                rel_quat=rel_q_1.copy(),
                flipped=flipped,
                baseline_overlap_nm=float(cdock.spec.baseline_overlap_nm),
                baseline_pair_overlap=cdock.baseline_pair,
            )
            self.held_partners[i].append(hp)
            self.anchor_of[partner] = i
            rot_a = qmat(self.q[i])
            self.pos[partner] = self.pos[i] + rot_a @ hp.rel_pos
            self.q[partner] = qnorm(qmul(self.q[i], hp.rel_quat))
            self._world_cache[partner] = None
            self.grid.insert(partner, self.pos[partner])

            old_pose = int(self.pose_index[i])
            self.pose_index[i] = dest_pose_idx
            self.pose_blend_from[i] = -1
            self.pose_blend_u[i] = 1.0
            if dest_pose_idx != old_pose:
                self._world_cache[i] = None

            if dest_node is not None and dest_node.kind == NODE_POSE:
                self.node_id[i] = dest_node.node_id
                self.events.append(
                    EventRecord(
                        frame=self.frame,
                        substep_t=substep_t,
                        kind="POSE",
                        agent=i,
                        node_id=dest_node.node_id,
                        partner=partner,
                        pose_index=dest_pose_idx,
                    )
                )
                self._arm_pose_triggers(i, dest_node, t_now)
            elif dest_id:
                self._advance_from_node(i, dest_id, t_now, substep_t, hops=1)
            return True

        # Start multi-frame guided settle (destination ES Wait timers arm ONLY upon completion!)
        self.settling_as_partner[partner] = i
        self.node_id[i] = bind_node.node_id
        self.pose_blend_from[i] = int(self.pose_index[i])
        self.pose_index[i] = dest_pose_idx
        self.pose_blend_u[i] = 0.0
        self.active_settle[i] = _ActiveSettle(
            partner=partner,
            dock_id=dock_id,
            bind_node_id=bind_node.node_id,
            dest_node_id=dest_id,
            prox_node_id=prox_id,
            chance_node_id=chance_id,
            start_ns=t_now,
            duration_ns=duration_ns,
            strategy=strategy,
            rel_pos_0=rel_pos_0,
            rel_quat_0=rel_q_0,
            rel_pos_1=rel_pos_1,
            rel_quat_1=rel_q_1,
            flipped=flipped,
            pose_from=int(self.pose_blend_from[i]),
            pose_to=dest_pose_idx,
            jitter_pos=np.zeros(3, dtype=np.float64),
            jitter_rot=np.zeros(3, dtype=np.float64),
            baseline_overlap_nm=float(cdock.spec.baseline_overlap_nm),
            baseline_pair_overlap=cdock.baseline_pair,
        )
        return True

    def _allocate_product_slot(self, out_type: int, reserved: set) -> int:
        """Pick an inactive pre-allocated instance of ``out_type`` (prefer never-used slots)."""
        fallback = -1
        for idx in range(self.n):
            if idx in reserved:
                continue
            if int(self.agent_types[idx]) != out_type or self.active[idx]:
                continue
            if not self.ever_activated[idx]:
                return idx
            if fallback < 0:
                fallback = idx
        return fallback

    def _execute_react(self, i: int, react_node, t_now: float, substep_t: float) -> bool:
        rspec: Optional[ReactSpec] = react_node.react
        if rspec is None:
            return True

        # 1. Match all required input partners currently held by anchor i
        matched_hps: List[_HeldPartner] = []
        used_partners: set = set()
        for req_type in rspec.input_types:
            found_hp = None
            for hp in self.held_partners[i]:
                if hp.partner in used_partners:
                    continue
                if int(self.agent_types[hp.partner]) == int(req_type):
                    found_hp = hp
                    break
            if found_hp is None:
                self._warn_once(
                    f"react_missing_in:{react_node.node_id}",
                    f"React node '{react_node.node_id}' missing required held partner type {req_type}.",
                )
                return False
            matched_hps.append(found_hp)
            used_partners.add(found_hp.partner)

        # 2. Pre-allocate ALL output slots atomically before consuming anything (mass conservation!)
        reserved: set = set()
        created_ids: List[int] = []
        for out_type in rspec.output_types:
            slot = self._allocate_product_slot(int(out_type), reserved)
            if slot < 0:
                cname = (
                    self.cast[int(out_type)].name
                    if 0 <= int(out_type) < len(self.cast)
                    else str(out_type)
                )
                self._warn_once(
                    f"react_pool:{out_type}",
                    f"Pre-allocated pool exhausted for React output '{cname}' — skipping reaction.",
                )
                return False
            reserved.add(slot)
            created_ids.append(slot)

        # Snapshot consumed transform as fallback inheritance for REACT_SPLIT
        ref_rel_pos = (
            matched_hps[0].rel_pos.copy()
            if matched_hps
            else np.zeros(3, dtype=np.float64)
        )
        ref_rel_quat = (
            matched_hps[0].rel_quat.copy()
            if matched_hps
            else _IDENTITY_QUAT.copy()
        )
        ref_dock_id = matched_hps[0].dock_id if matched_hps else ""
        ref_flipped = matched_hps[0].flipped if matched_hps else False
        ref_baseline = matched_hps[0].baseline_overlap_nm if matched_hps else 0.0

        # 3. Consume input partners
        consumed_ids: List[int] = []
        for hp in matched_hps:
            p = hp.partner
            consumed_ids.append(p)
            self.held_partners[i].remove(hp)
            self.anchor_of[p] = -1
            self.active[p] = False
            self.wait_deadline_ns[p] = math.inf
            self.wait_winner_node_id[p] = ""
            self._clear_agent_encounters(p)
            self.grid.remove(p)

        # 4. Activate output products attached to anchor i until NODE_RELEASE
        rot_a = qmat(self.q[i])
        wb_a = self._world_beads(i)
        rad_a = float(self.cast[int(self.agent_types[i])].bead_radius_nm)
        for out_k, prod in enumerate(created_ids):
            if out_k < len(rspec.output_rel_pos_nm) and out_k < len(rspec.output_rel_quat_wxyz):
                rpos = np.asarray(rspec.output_rel_pos_nm[out_k], dtype=np.float64)
                rquat = qnorm(np.asarray(rspec.output_rel_quat_wxyz[out_k], dtype=np.float64))
            elif out_k < len(rspec.output_rel_pos_nm):
                rpos = np.asarray(rspec.output_rel_pos_nm[out_k], dtype=np.float64)
                rquat = ref_rel_quat.copy()
            else:
                rpos = ref_rel_pos.copy()
                rquat = ref_rel_quat.copy()

            self.active[prod] = True
            self.ever_activated[prod] = True
            self.pose_index[prod] = 0
            self.pose_blend_from[prod] = -1
            self.pose_blend_u[prod] = 1.0
            self.pos[prod] = self.pos[i] + rot_a @ rpos
            self.q[prod] = qnorm(qmul(self.q[i], rquat))
            self._world_cache[prod] = None
            self.grid.insert(prod, self.pos[prod])
            self.anchor_of[prod] = i

            # Initialize product's brain if it has one
            p_brain = self.cast[int(self.agent_types[prod])].brain
            if p_brain is not None and p_brain.start_node_id:
                snode = p_brain.node(p_brain.start_node_id)
                if snode is not None and snode.kind == NODE_POSE:
                    self.node_id[prod] = snode.node_id
                    self._arm_pose_triggers(prod, snode, t_now)
            else:
                self.node_id[prod] = ""

            # Measure product-at-creation baseline so complex poses don't self-clash before release
            rad_prod = float(self.cast[int(self.agent_types[prod])].bead_radius_nm)
            creation_ov = _pair_excess_overlap(wb_a, rad_a, self._world_beads(prod), rad_prod, 0.0, None, None)
            prod_baseline = max(ref_baseline, creation_ov)

            self.held_partners[i].append(
                _HeldPartner(
                    partner=prod,
                    dock_id=ref_dock_id,
                    rel_pos=rpos,
                    rel_quat=rquat,
                    flipped=ref_flipped,
                    baseline_overlap_nm=prod_baseline,
                    baseline_pair_overlap=None,
                )
            )

        self.events.append(
            EventRecord(
                frame=self.frame,
                substep_t=substep_t,
                kind="REACT",
                agent=i,
                node_id=react_node.node_id,
                partner=consumed_ids[0] if consumed_ids else -1,
                created_agents=tuple(created_ids),
                consumed_agents=tuple(consumed_ids),
                reason=f"React ({rspec.mode}): {len(consumed_ids)} -> {len(created_ids)}",
            )
        )
        return True

    def _execute_release(self, i: int, release_node, t_now: float, substep_t: float) -> None:
        if not self.held_partners[i]:
            return
        to_release = list(self.held_partners[i]) if release_node.release_all else [self.held_partners[i][0]]
        brain_a = self.cast[int(self.agent_types[i])].brain

        for hp in to_release:
            p = hp.partner
            self.held_partners[i].remove(hp)
            self.anchor_of[p] = -1
            # Keep exact current world transform (wrap into box if periodic)
            if self.periodic:
                self.pos[p] = ((self.pos[p] + self.half) % self.box_size) - self.half
                self._world_cache[p] = None
            self.grid.insert(p, self.pos[p])

            # Disarm encounter pair on ALL matching proximity nodes until separated past 1.35 * tol
            # (prevents instant re-bind loops AND suppresses bogus near-miss logs on exit!)
            t_p = int(self.agent_types[p])
            if brain_a is not None:
                for nid, node in brain_a.nodes.items():
                    if node.kind != NODE_PROXIMITY:
                        continue
                    cdock = self.docks.get(node.dock_id)
                    if cdock is not None and cdock.spec.partner_type == t_p:
                        self.encounters[(i, p, nid)] = _EncounterState(
                            in_contact=True,
                            armed=False,
                            qualified_this_contact=True,
                            suppress_near_miss=True,
                        )

            self.events.append(
                EventRecord(
                    frame=self.frame,
                    substep_t=substep_t,
                    kind="RELEASE",
                    agent=i,
                    node_id=release_node.node_id,
                    partner=p,
                )
            )

    # ------------------------------------------------------------------
    # Stepping & full run loop
    # ------------------------------------------------------------------
    def step(self) -> None:
        """Advance simulation by exactly one frame (``ns_per_frame`` ns)."""
        self.frame += 1
        frame_start_ns = (self.frame - 1) * self.ns_per_frame
        n_sub = self._substeps
        dt = self.ns_per_frame / float(n_sub)

        for s in range(n_sub):
            t_start = frame_start_ns + s * dt
            t_end = frame_start_ns + (s + 1) * dt
            substep_t = min(1.0 - 1e-9, (s + 0.5) / float(n_sub))

            # 1. Brownian rigid-body diffusion for all active independent bodies
            order = self.motion_rng.permutation(self.n)
            for raw_i in order:
                i = int(raw_i)
                if not self.active[i]:
                    continue
                if int(self.anchor_of[i]) >= 0 or int(self.settling_as_partner[i]) >= 0:
                    continue
                members = self._body_members(i)
                self._move(members, dt)

            # 2. Advance live settles and conformational blends
            self._advance_blends_and_settles(t_end, dt, substep_t)

            # 3. Continuous geometric proximity & orientation evaluation
            self._evaluate_proximities(t_end, dt, substep_t)

            # 4. Continuous competing-rate Wait evaluation
            self._evaluate_waits(t_start, t_end)

        self.time_ns = self.frame * self.ns_per_frame

    def _snapshot(self) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, List[str]]:
        partner_of = np.full(self.n, -1, dtype=np.int32)
        for i in range(self.n):
            if not self.active[i]:
                continue
            if int(self.anchor_of[i]) >= 0:
                partner_of[i] = int(self.anchor_of[i])
            elif int(self.settling_as_partner[i]) >= 0:
                partner_of[i] = int(self.settling_as_partner[i])
            elif self.held_partners[i]:
                partner_of[i] = int(self.held_partners[i][0].partner)
            elif self.active_settle[i] is not None:
                partner_of[i] = int(self.active_settle[i].partner)

        return (
            self.pos.copy(),
            self.q.copy(),
            self.active.copy(),
            self.pose_index.copy(),
            self.pose_blend_from.copy(),
            self.pose_blend_u.astype(np.float32),
            partner_of,
            list(self.node_id),
        )

    def _ensure_hemisphere_continuity(self, rots: np.ndarray) -> np.ndarray:
        """Flip quaternion signs frame-to-frame so dot(q[f], q[f-1]) >= 0."""
        if rots.shape[0] <= 1 or rots.shape[1] == 0:
            return rots
        for f in range(1, rots.shape[0]):
            dots = np.sum(rots[f] * rots[f - 1], axis=1)
            neg = dots < 0.0
            if np.any(neg):
                rots[f, neg] = -rots[f, neg]
        return rots

    def _pack_result(
        self,
        snaps: Sequence[Tuple],
        events: List[EventRecord],
        skipped_frames: int,
        encounter_found: bool,
    ) -> SimResult:
        f_count = len(snaps)
        if self.n == 0:
            pos_arr = np.zeros((f_count, 0, 3), dtype=np.float64)
            rot_arr = np.zeros((f_count, 0, 4), dtype=np.float64)
            act_arr = np.zeros((f_count, 0), dtype=bool)
            pose_arr = np.zeros((f_count, 0), dtype=np.int32)
            bf_arr = np.full((f_count, 0), -1, dtype=np.int32)
            bu_arr = np.ones((f_count, 0), dtype=np.float32)
            part_arr = np.full((f_count, 0), -1, dtype=np.int32)
            node_ids = [[] for _ in range(f_count)]
        else:
            pos_arr = np.stack([s[0] for s in snaps], axis=0)
            rot_arr = self._ensure_hemisphere_continuity(np.stack([s[1] for s in snaps], axis=0))
            act_arr = np.stack([s[2] for s in snaps], axis=0)
            pose_arr = np.stack([s[3] for s in snaps], axis=0)
            bf_arr = np.stack([s[4] for s in snaps], axis=0)
            bu_arr = np.stack([s[5] for s in snaps], axis=0)
            part_arr = np.stack([s[6] for s in snaps], axis=0)
            node_ids = [s[7] for s in snaps]

        funnel_copy = {k: dict(v) for k, v in self.funnel.items()}
        return SimResult(
            position_nm=pos_arr,
            rotation_wxyz=rot_arr,
            active=act_arr,
            pose_index=pose_arr,
            pose_blend_from=bf_arr,
            pose_blend_u=bu_arr,
            partner_of=part_arr,
            node_ids=node_ids,
            agent_types=self.agent_types.copy(),
            events=events,
            skipped_frames=skipped_frames,
            encounter_found=encounter_found,
            warnings=list(self.warnings),
            substeps_per_frame=self._substeps,
            funnel=funnel_copy,
        )

    def run(self) -> SimResult:
        """Execute full simulation for ``config.frames`` frames (supporting ``skip_idle_wait``)."""
        frames = max(1, int(self.config.frames))

        if not self.config.skip_idle_wait:
            snaps = [self._snapshot()]
            for _ in range(frames - 1):
                self.step()
                snaps.append(self._snapshot())
            kept_events = [e for e in self.events if 0 <= e.frame < frames]
            return self._pack_result(snaps, kept_events, skipped_frames=0, encounter_found=True)

        # Unbiased Skip Idle Wait with bounded-memory ring buffer
        max_skip = max(0, int(self.config.max_skip_frames))
        lead_frac = min(0.95, max(0.0, float(self.config.skip_lead_fraction)))
        lead_frames = min(frames - 1, int(round(frames * lead_frac)))

        ring: deque = deque(maxlen=lead_frames + 1)
        first_snap = self._snapshot()
        ring.append((0, first_snap))
        fallback_head: List[Tuple] = [first_snap]
        fallback_funnel: Optional[Dict[str, Dict[str, int]]] = None

        hit_frame: Optional[int] = None
        seen_event_idx = 0
        while hit_frame is None and self.frame < max_skip:
            self.step()
            snap = self._snapshot()
            ring.append((self.frame, snap))
            if len(fallback_head) < frames:
                fallback_head.append(snap)
                if len(fallback_head) == frames:
                    fallback_funnel = {k: dict(v) for k, v in self.funnel.items()}
            while seen_event_idx < len(self.events):
                ev = self.events[seen_event_idx]
                seen_event_idx += 1
                if ev.kind in ("BIND", "CONTACT"):
                    hit_frame = ev.frame
                    break

        if hit_frame is None:
            # No encounter within max_skip_frames: preserve start of walk cleanly
            while len(fallback_head) < frames:
                self.step()
                fallback_head.append(self._snapshot())
            if fallback_funnel is not None:
                self.funnel = fallback_funnel
            kept_events = [e for e in self.events if 0 <= e.frame < frames]
            return self._pack_result(
                fallback_head[:frames],
                kept_events,
                skipped_frames=0,
                encounter_found=False,
            )

        start_frame = max(0, hit_frame - lead_frames)
        snaps = [s for f_idx, s in ring if f_idx >= start_frame]
        while len(snaps) < frames:
            self.step()
            snaps.append(self._snapshot())
        snaps = snaps[:frames]

        shifted_events: List[EventRecord] = []
        for e in self.events:
            new_f = e.frame - start_frame
            if 0 <= new_f < frames:
                shifted_events.append(
                    EventRecord(
                        frame=new_f,
                        substep_t=e.substep_t,
                        kind=e.kind,
                        agent=e.agent,
                        node_id=e.node_id,
                        partner=e.partner,
                        pose_index=e.pose_index,
                        offset_nm=e.offset_nm,
                        rotation_deg=e.rotation_deg,
                        limit_offset_nm=e.limit_offset_nm,
                        limit_rotation_deg=e.limit_rotation_deg,
                        reason=e.reason,
                        created_agents=e.created_agents,
                        consumed_agents=e.consumed_agents,
                    )
                )
        return self._pack_result(
            snaps, shifted_events, skipped_frames=start_frame, encounter_found=True
        )


# ---------------------------------------------------------------------------
# Diagnostic Helpers
# ---------------------------------------------------------------------------
def estimate_wait(
    config: SimConfig,
    trials: int = 12,
    max_frames: int = 1000,
) -> Dict[str, object]:
    """Fast Monte Carlo wait-time estimator across ``trials`` seeded runs.

    Stops each trial immediately upon its first ``BIND`` (or ``CONTACT`` when no
    ``BIND`` nodes exist in any cast brain).
    """
    n_trials = max(1, int(trials))
    limit = max(1, int(max_frames))

    has_bind_node = any(
        cast.brain is not None and any(n.kind == NODE_BIND for n in cast.brain.nodes.values())
        for cast in config.cast
    )
    target_kinds = ("BIND",) if has_bind_node else ("BIND", "CONTACT")

    wait_frames: List[Optional[int]] = []
    contact_frames: List[Optional[int]] = []
    bind_hits = 0
    contact_hits = 0

    for t in range(n_trials):
        trial_cfg = SimConfig(
            cast=config.cast,
            box=config.box,
            docks=config.docks,
            frames=limit,
            ns_per_frame=config.ns_per_frame,
            seed=int(config.seed) + t * 997 + 17,
            skip_idle_wait=False,
            max_substep_budget=config.max_substep_budget,
        )
        sim = Simulation(trial_cfg)
        first_contact: Optional[int] = None
        first_target: Optional[int] = None
        ev_idx = 0
        for _ in range(limit):
            sim.step()
            while ev_idx < len(sim.events):
                ev = sim.events[ev_idx]
                ev_idx += 1
                if ev.kind == "CONTACT" and first_contact is None:
                    first_contact = ev.frame
                if ev.kind in target_kinds and first_target is None:
                    first_target = ev.frame
            if first_target is not None:
                break

        if first_contact is not None:
            contact_hits += 1
        if first_target is not None:
            bind_hits += 1
        wait_frames.append(first_target)
        contact_frames.append(first_contact)

    hit_vals = [w for w in wait_frames if w is not None]
    contact_vals = [c for c in contact_frames if c is not None]
    hits = len(hit_vals)
    hit_fraction = hits / float(n_trials)
    median_frames = float(np.median(hit_vals)) if hit_vals else None
    median_ns = median_frames * float(config.ns_per_frame) if median_frames is not None else None
    median_contact = float(np.median(contact_vals)) if contact_vals else None

    if median_frames is not None and median_ns is not None:
        label = "bound" if has_bind_node else "met"
        msg = (
            f"Median wait ~{median_frames:.0f} frames ({median_ns:.1f} ns); "
            f"{hits}/{n_trials} trials {label} within {limit} frames"
        )
    else:
        msg = f"0/{n_trials} trials met within {limit} frames"

    return {
        "trials": n_trials,
        "max_frames": limit,
        "hits": hits,
        "hit_fraction": hit_fraction,
        "bind_hits": bind_hits,
        "contact_hits": contact_hits,
        "median_wait_frames": median_frames,
        "median_wait_ns": median_ns,
        "median_contact_frames": median_contact,
        "wait_frames_per_trial": wait_frames,
        "message": msg,
    }


def probe_settle_feasibility(
    config: SimConfig,
    dock_id: str,
    samples: int = 200,
) -> float:
    """Estimate fraction of accepted dock approaches whose settle succeeds cleanly.

    Samples ``samples`` sterically valid approaching transforms inside ``dock_id``'s
    ``(capture_offset_nm, capture_rotation_deg)`` window and runs the exact
    engine settle cap + swept clash check (concurrent + seat-then-close).
    """
    if dock_id not in config.docks:
        raise KeyError(f"Unknown dock_id: {dock_id}")
    dock = config.docks[dock_id]
    cdock = _compile_dock(dock_id, dock)
    n_samples = max(1, int(samples))

    # Locate the matching PROXIMITY -> (CHANCE?) -> BIND -> POSE chain in anchor's brain
    anchor_cast = config.cast[dock.anchor_type]
    partner_cast = config.cast[dock.partner_type]

    pose_from = 0
    pose_to = 0
    bind_node = None
    if anchor_cast.brain is not None:
        brain = anchor_cast.brain
        for pnode in brain.nodes.values():
            if pnode.kind != NODE_POSE:
                continue
            for cid in pnode.outputs:
                child = brain.node(cid) if cid else None
                if child is None or child.kind != NODE_PROXIMITY or child.dock_id != dock_id:
                    continue
                pose_from = max(0, pnode.pose_index)
                nxt = brain.node(child.outputs[0]) if child.outputs else None
                if nxt is not None and nxt.kind == NODE_CHANCE:
                    nxt = brain.node(nxt.outputs[0]) if nxt.outputs else None
                if nxt is not None and nxt.kind == NODE_BIND:
                    bind_node = nxt
                    dest = brain.node(nxt.outputs[0]) if nxt.outputs else None
                    if dest is not None and dest.kind == NODE_POSE:
                        pose_to = max(0, dest.pose_index)
                    break
            if bind_node is not None:
                break

    if bind_node is None:
        # Synthetic default BIND node for standalone dock checks
        from .spec import NodeSpec

        bind_node = NodeSpec(
            node_id="_probe_bind",
            kind=NODE_BIND,
            settle_mode=SETTLE_AUTO,
            settle_frames=6,
            max_settle_nm=1.0,
            max_settle_deg=65.0,
        )
        if len(anchor_cast.beads_per_pose) > 1:
            pose_to = 1

    # Build a minimal isolated 2-agent simulation (1 anchor, 1 partner) in a spacious box
    norm_a = _normalize_beads(anchor_cast.beads_per_pose)
    norm_p = _normalize_beads(partner_cast.beads_per_pose)
    big_box = max(
        40.0,
        6.0 * (
            max(_pose_extent(b, anchor_cast.bead_radius_nm) for b in norm_a)
            + max(_pose_extent(b, partner_cast.bead_radius_nm) for b in norm_p)
            + float(np.linalg.norm(cdock.rel_pos))
            + float(dock.capture_offset_nm)
        ),
    )
    iso_a = CastSpec(
        name=anchor_cast.name,
        puppet_id=anchor_cast.puppet_id,
        count=1,
        max_instances=1,
        pose_uids=anchor_cast.pose_uids,
        beads_per_pose=anchor_cast.beads_per_pose,
        bead_radius_nm=anchor_cast.bead_radius_nm,
        hydro_radius_nm=anchor_cast.hydro_radius_nm,
        mobility=anchor_cast.mobility,
        tumbling=anchor_cast.tumbling,
        brain=None,
    )
    iso_p = CastSpec(
        name=partner_cast.name,
        puppet_id=partner_cast.puppet_id,
        count=1,
        max_instances=1,
        pose_uids=partner_cast.pose_uids,
        beads_per_pose=partner_cast.beads_per_pose,
        bead_radius_nm=partner_cast.bead_radius_nm,
        hydro_radius_nm=partner_cast.hydro_radius_nm,
        mobility=partner_cast.mobility,
        tumbling=partner_cast.tumbling,
        brain=None,
    )
    iso_dock = DockSpec(
        pose_uid=dock.pose_uid,
        anchor_type=0,
        partner_type=1,
        partner_slot=dock.partner_slot,
        rel_pos_nm=dock.rel_pos_nm,
        rel_quat_wxyz=dock.rel_quat_wxyz,
        patch_anchor_nm=dock.patch_anchor_nm,
        patch_partner_nm=dock.patch_partner_nm,
        capture_offset_nm=dock.capture_offset_nm,
        capture_rotation_deg=dock.capture_rotation_deg,
        two_fold_symmetry=dock.two_fold_symmetry,
        ref_contact_ns=dock.ref_contact_ns,
        baseline_overlap_nm=dock.baseline_overlap_nm,
        baseline_pair_overlap=dock.baseline_pair_overlap,
    )
    iso_cfg = SimConfig(
        cast=(iso_a, iso_p),
        box=BoxSpec(size_nm=(big_box, big_box, big_box), wall_mode=WALL_BOUNCE),
        docks={dock_id: iso_dock},
        frames=2,
        ns_per_frame=config.ns_per_frame,
        seed=config.seed,
        max_substep_budget=config.max_substep_budget,
    )
    sim = Simulation(iso_cfg)
    iso_cdock = sim.docks[dock_id]

    # Fix anchor at origin in pose_from
    pose_from = sim._clamp_pose_index(0, pose_from)
    pose_to = sim._clamp_pose_index(0, pose_to)
    sim.pos[0] = np.zeros(3, dtype=np.float64)
    sim.q[0] = _IDENTITY_QUAT.copy()
    sim.pose_index[0] = pose_from
    sim.pose_blend_from[0] = -1
    sim.pose_blend_u[0] = 1.0
    sim._world_cache[0] = None

    wb_a0 = sim._world_beads(0)
    rad_a = float(iso_a.bead_radius_nm)
    rad_p = float(iso_p.bead_radius_nm)
    lb_p = sim._local_beads(1)

    rng = np.random.default_rng(int(config.seed) ^ 0x5E771E)
    tol_nm = max(0.0, float(dock.capture_offset_nm))
    tol_rad = math.radians(max(0.0, float(dock.capture_rotation_deg)))

    tested = 0
    succeeded = 0
    max_proposals = n_samples * 12

    for _ in range(max_proposals):
        if tested >= n_samples:
            break
        flipped = bool(dock.two_fold_symmetry and rng.random() < 0.5)
        base_q = iso_cdock.rel_quat_flipped if flipped else iso_cdock.rel_quat
        target_patch = (
            iso_cdock.patch_target_local_flipped if flipped else iso_cdock.patch_target_local
        )

        # Random 3D rotation error uniformly in [0, tol_rad]
        axis = rng.normal(size=3)
        an = float(np.linalg.norm(axis))
        axis = axis / an if an > 1e-12 else np.array([0.0, 0.0, 1.0], dtype=np.float64)
        ang = float(rng.uniform(0.0, tol_rad))
        q_p = qnorm(qmul(qaxis_angle(axis, ang), base_q))

        # Random interface patch offset inside ball of radius tol_nm
        u_dir = rng.normal(size=3)
        un = float(np.linalg.norm(u_dir))
        u_dir = u_dir / un if un > 1e-12 else np.array([0.0, 0.0, 1.0], dtype=np.float64)
        r_off = tol_nm * (float(rng.random()) ** (1.0 / 3.0))
        patch_world = target_patch + r_off * u_dir
        pos_p = patch_world - qrot(q_p, iso_cdock.patch_partner)

        # Reject sterically unreachable starting poses that deeply penetrate anchor before settle
        wb_p0 = pos_p + lb_p @ qmat(q_p).T
        ov0 = _pair_excess_overlap(
            wb_a0,
            rad_a,
            wb_p0,
            rad_p,
            float(dock.baseline_overlap_nm),
            iso_cdock.baseline_pair,
            None,
        )
        if ov0 > CLASH_EPS_NM:
            continue

        tested += 1
        sim.pos[1] = pos_p
        sim.q[1] = q_p
        sim._world_cache[1] = None

        ok, _, _, _, _, _, _, _ = sim._compute_settle_plan(
            0, 1, bind_node, iso_cdock, flipped, pose_to, check_externals=False
        )
        if ok:
            succeeded += 1

    if tested == 0:
        return 0.0
    return float(succeeded) / float(tested)
