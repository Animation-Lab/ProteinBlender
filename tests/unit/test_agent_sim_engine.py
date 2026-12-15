"""Exhaustive pure-NumPy, bpy-free unit tests for proteinblender.agent_sim.engine.

Works both standalone via ``pytest --noconftest tests/unit/test_agent_sim_engine.py``
(zero ``bpy`` installed) and inside Blender's test runner via ``tests/run_tests.py``.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import math
from pathlib import Path
import sys
import types
from typing import Dict, Tuple

import numpy as np
import pytest


# ---------------------------------------------------------------------------
# Dual-mode loader (standalone bpy-free Python OR inside Blender)
# ---------------------------------------------------------------------------
_REPO_ROOT = Path(__file__).resolve().parents[2]
_AGENT_SIM_DIR = _REPO_ROOT / "proteinblender" / "agent_sim"


def _load_agent_sim_modules():
    """Import ``spec`` and ``engine`` cleanly without requiring ``bpy``."""
    if importlib.util.find_spec("bpy") is not None:
        spec_mod = importlib.import_module("proteinblender.agent_sim.spec")
        engine_mod = importlib.import_module("proteinblender.agent_sim.engine")
        return spec_mod, engine_mod

    # Standalone bpy-free environment: expose lightweight namespace packages so
    # relative imports inside engine.py resolve without executing proteinblender/__init__.py.
    if "proteinblender" not in sys.modules:
        pb_pkg = types.ModuleType("proteinblender")
        pb_pkg.__path__ = [str(_REPO_ROOT / "proteinblender")]
        sys.modules["proteinblender"] = pb_pkg
    if "proteinblender.agent_sim" not in sys.modules:
        as_pkg = types.ModuleType("proteinblender.agent_sim")
        as_pkg.__path__ = [str(_AGENT_SIM_DIR)]
        sys.modules["proteinblender.agent_sim"] = as_pkg

    if "proteinblender.agent_sim.spec" not in sys.modules:
        s_spec = importlib.util.spec_from_file_location(
            "proteinblender.agent_sim.spec", _AGENT_SIM_DIR / "spec.py"
        )
        s_mod = importlib.util.module_from_spec(s_spec)
        sys.modules["proteinblender.agent_sim.spec"] = s_mod
        s_spec.loader.exec_module(s_mod)
    else:
        s_mod = sys.modules["proteinblender.agent_sim.spec"]

    if "proteinblender.agent_sim.engine" not in sys.modules:
        e_spec = importlib.util.spec_from_file_location(
            "proteinblender.agent_sim.engine", _AGENT_SIM_DIR / "engine.py"
        )
        e_mod = importlib.util.module_from_spec(e_spec)
        sys.modules["proteinblender.agent_sim.engine"] = e_mod
        e_spec.loader.exec_module(e_mod)
    else:
        e_mod = sys.modules["proteinblender.agent_sim.engine"]

    return s_mod, e_mod


S, E = _load_agent_sim_modules()


# ---------------------------------------------------------------------------
# Compact synthetic builders
# ---------------------------------------------------------------------------
def _sphere_cast(
    name: str,
    count: int = 1,
    *,
    max_instances: int | None = None,
    radius: float = 1.0,
    hydro_radius: float = 2.0,
    mobility: float = 1.0,
    tumbling: float = 1.0,
    brain=None,
    poses: int = 1,
    beads_per_pose=None,
) -> S.CastSpec:
    if beads_per_pose is None:
        beads_per_pose = tuple(np.zeros((1, 3), dtype=np.float64) for _ in range(poses))
    return S.CastSpec(
        name=name,
        puppet_id=f"puppet_{name}",
        count=count,
        max_instances=count if max_instances is None else max_instances,
        pose_uids=tuple(f"{name}_pose_{k}" for k in range(len(beads_per_pose))),
        beads_per_pose=beads_per_pose,
        bead_radius_nm=radius,
        hydro_radius_nm=hydro_radius,
        mobility=mobility,
        tumbling=tumbling,
        brain=brain,
    )


def _place_two_agents(
    sim: E.Simulation,
    pos0: Tuple[float, float, float],
    q0: Tuple[float, float, float, float],
    pos1: Tuple[float, float, float],
    q1: Tuple[float, float, float, float],
) -> None:
    """Deterministically position agent 0 and agent 1 and refresh spatial grid."""
    sim.pos[0] = np.asarray(pos0, dtype=np.float64)
    sim.q[0] = E.qnorm(np.asarray(q0, dtype=np.float64))
    sim.pos[1] = np.asarray(pos1, dtype=np.float64)
    sim.q[1] = E.qnorm(np.asarray(q1, dtype=np.float64))
    sim._world_cache[0] = None
    sim._world_cache[1] = None
    sim.grid.insert(0, sim.pos[0])
    sim.grid.insert(1, sim.pos[1])


# ===========================================================================
# 1. Pure bpy-free & Repository Contract Checks
# ===========================================================================
@pytest.mark.unit
def test_engine_and_spec_are_strictly_bpy_free_and_contract_clean():
    """No bpy imports and no non-trivial `is`/`is not` comparisons in engine.py."""
    for fname in ("spec.py", "engine.py"):
        src = (_AGENT_SIM_DIR / fname).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=fname)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name != "bpy" and not alias.name.startswith("bpy.")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert mod != "bpy" and not mod.startswith("bpy.")
            elif isinstance(node, ast.Compare):
                for op, comp in zip(node.ops, node.comparators):
                    if isinstance(op, (ast.Is, ast.IsNot)):
                        left_trivial = isinstance(node.left, ast.Constant) and node.left.value in (None, True, False)
                        right_trivial = isinstance(comp, ast.Constant) and comp.value in (None, True, False)
                        assert left_trivial or right_trivial, (
                            f"{fname}:{node.lineno} uses non-trivial identity comparison"
                        )


# ===========================================================================
# 2. Quaternion & Geometry Math
# ===========================================================================
@pytest.mark.unit
def test_quaternion_helpers_composition_and_slerp():
    q1 = E.qaxis_angle(np.array([1.0, 0.0, 0.0]), math.pi / 2.0)
    q2 = E.qaxis_angle(np.array([0.0, 0.0, 1.0]), math.pi / 3.0)
    q12 = E.qmul(q1, q2)
    assert np.allclose(E.qmat(q12), E.qmat(q1) @ E.qmat(q2), atol=1e-12)
    assert E.qangle_rad(q1, q1) == pytest.approx(0.0, abs=1e-12)
    assert E.qangle_rad(q1, -q1) == pytest.approx(0.0, abs=1e-12)
    assert E.qangle_rad(np.array([1.0, 0.0, 0.0, 0.0]), q1) == pytest.approx(math.pi / 2.0, abs=1e-12)
    # Midpoint slerp has half the angle
    q_mid = E.qslerp(np.array([1.0, 0.0, 0.0, 0.0]), q1, 0.5)
    assert E.qangle_rad(np.array([1.0, 0.0, 0.0, 0.0]), q_mid) == pytest.approx(math.pi / 4.0, abs=1e-12)
    # Opposite hemisphere slerp still takes shortest arc
    q_mid_neg = E.qslerp(np.array([1.0, 0.0, 0.0, 0.0]), -q1, 0.5)
    assert E.qangle_rad(q_mid, q_mid_neg) == pytest.approx(0.0, abs=1e-12)


# ===========================================================================
# 3. Stokes-Einstein Diffusion Physics (MSD, Zero Drift, Rotation, Mobility)
# ===========================================================================
@pytest.mark.unit
def test_free_diffusion_msd_6Dt_and_zero_drift():
    """Ensemble MSD matches 6*D_t*t within 15% and mean displacement has ~zero drift."""
    r_nm = 2.0
    ns_per_frame = 0.5
    frames = 41  # 40 intervals -> t = 20 ns
    d_t = E.TRANSLATION / r_nm
    t_total = (frames - 1) * ns_per_frame
    expected_msd = 6.0 * d_t * t_total

    # Run ensemble of independent non-colliding particles in a huge box
    disps = []
    for seed in range(1, 26):
        cfg = S.SimConfig(
            cast=(_sphere_cast("P", count=16, radius=0.2, hydro_radius=r_nm, mobility=1.0),),
            box=S.BoxSpec(size_nm=(400.0, 400.0, 400.0), wall_mode=S.WALL_BOUNCE),
            frames=frames,
            ns_per_frame=ns_per_frame,
            seed=seed,
        )
        res = E.Simulation(cfg).run()
        # Keep particles that stayed well away from walls (virtually all in 400 nm box)
        d = res.position_nm[-1] - res.position_nm[0]
        disps.append(d)

    all_d = np.concatenate(disps, axis=0)  # 400 trajectories
    measured_msd = float(np.mean(np.sum(all_d ** 2, axis=1)))
    assert abs(measured_msd - expected_msd) / expected_msd < 0.15, (
        f"MSD {measured_msd:.3f} differed from 6Dt={expected_msd:.3f} by >15%"
    )

    # Zero drift check: mean per axis within 4 standard errors
    se = math.sqrt(expected_msd / 3.0 / len(all_d))
    mean_disp = np.mean(all_d, axis=0)
    assert np.all(np.abs(mean_disp) < 4.0 * se), f"Non-zero drift detected: {mean_disp}"


@pytest.mark.unit
def test_rotational_diffusion_autocorrelation_decay():
    """Unit vector autocorrelation <u(t).u(0)> decays as exp(-2 * D_r * t)."""
    r_nm = 1.5
    tumbling = 1.5
    ns_per_frame = 0.5
    frames = 21  # t = 10 ns
    d_r = (E.ROTATION / (r_nm ** 3)) * tumbling
    t_total = (frames - 1) * ns_per_frame
    expected_corr = math.exp(-2.0 * d_r * t_total)

    dots = []
    u_local = np.array([0.0, 0.0, 1.0])
    for seed in range(100, 125):
        cfg = S.SimConfig(
            cast=(
                _sphere_cast(
                    "R", count=20, radius=0.2, hydro_radius=r_nm, mobility=1.0, tumbling=tumbling
                ),
            ),
            box=S.BoxSpec(size_nm=(300.0, 300.0, 300.0), wall_mode=S.WALL_BOUNCE),
            frames=frames,
            ns_per_frame=ns_per_frame,
            seed=seed,
        )
        res = E.Simulation(cfg).run()
        for k in range(20):
            u0 = E.qrot(res.rotation_wxyz[0, k], u_local)
            ut = E.qrot(res.rotation_wxyz[-1, k], u_local)
            dots.append(float(np.dot(u0, ut)))

    measured_corr = float(np.mean(dots))
    assert abs(measured_corr - expected_corr) < 0.08, (
        f"Rotational correlation {measured_corr:.3f} != exp(-2 D_r t)={expected_corr:.3f}"
    )


@pytest.mark.unit
def test_mobility_zero_anchored_and_tumbling_zero():
    cfg = S.SimConfig(
        cast=(
            _sphere_cast("Anchored", count=2, radius=1.0, hydro_radius=2.0, mobility=0.0, tumbling=1.0),
            _sphere_cast("NoTumble", count=2, radius=1.0, hydro_radius=2.0, mobility=1.0, tumbling=0.0),
        ),
        box=S.BoxSpec(size_nm=(40.0, 40.0, 40.0), wall_mode=S.WALL_BOUNCE),
        frames=30,
        ns_per_frame=0.5,
        seed=7,
    )
    res = E.Simulation(cfg).run()
    # Anchored copies never move or rotate
    for idx in (0, 1):
        assert np.allclose(res.position_nm[:, idx], res.position_nm[0, idx], atol=1e-12)
        assert np.allclose(res.rotation_wxyz[:, idx], res.rotation_wxyz[0, idx], atol=1e-12)
    # NoTumble copies translate but do not rotate
    for idx in (2, 3):
        disp = np.linalg.norm(res.position_nm[-1, idx] - res.position_nm[0, idx])
        assert disp > 0.1
        assert np.allclose(res.rotation_wxyz[:, idx], res.rotation_wxyz[0, idx], atol=1e-12)


@pytest.mark.unit
def test_separate_rng_streams_and_determinism():
    """Tweaking a brain Wait parameter preserves identical free trajectories & placement."""
    def _make_cfg(half_life: float):
        brain = S.BrainSpec(
            name="B",
            start_node_id="p0",
            nodes={
                "p0": S.NodeSpec(node_id="p0", kind=S.NODE_POSE, pose_index=0, outputs=("w0",)),
                "w0": S.NodeSpec(
                    node_id="w0", kind=S.NODE_WAIT, wait_mode=S.WAIT_HALF_LIFE,
                    wait_frames=half_life, outputs=("p1",)
                ),
                "p1": S.NodeSpec(node_id="p1", kind=S.NODE_POSE, pose_index=1, blend_frames=0, outputs=("b0",)),
                "b0": S.NodeSpec(node_id="b0", kind=S.NODE_BACK_TO, target_node_id="p0"),
            },
        )
        # Same bead geometry in pose 0 and pose 1 so motion is unaffected by state switches
        same_beads = (np.zeros((1, 3)), np.zeros((1, 3)))
        return S.SimConfig(
            cast=(_sphere_cast("A", count=5, radius=1.0, hydro_radius=2.0, brain=brain, beads_per_pose=same_beads),),
            box=S.BoxSpec(size_nm=(40.0, 40.0, 40.0), wall_mode=S.WALL_BOUNCE),
            frames=40,
            ns_per_frame=0.5,
            seed=42,
        )

    r1 = E.Simulation(_make_cfg(5.0)).run()
    r1_repeat = E.Simulation(_make_cfg(5.0)).run()
    r2 = E.Simulation(_make_cfg(50.0)).run()

    # Exact determinism
    assert np.array_equal(r1.position_nm, r1_repeat.position_nm)
    assert np.array_equal(r1.rotation_wxyz, r1_repeat.rotation_wxyz)
    assert np.array_equal(r1.pose_index, r1_repeat.pose_index)
    assert r1.events == r1_repeat.events

    # Tweaking brain Wait half-life preserves bit-identical free Brownian motion!
    assert np.array_equal(r1.position_nm, r2.position_nm)
    assert np.array_equal(r1.rotation_wxyz, r2.rotation_wxyz)
    # While brain transitions actually differ
    assert len(r1.events) != len(r2.events)


# ===========================================================================
# 4. Adaptive Substepping (No Silent MAX_SUBSTEPS=12 Cap!)
# ===========================================================================
@pytest.mark.unit
def test_adaptive_substeps_exceeds_old_cap_and_warns_at_budget():
    dock = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="L",
        rel_pos_nm=(0.0, 0.0, 2.5),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5),
        patch_partner_nm=(0.0, 0.0, -1.0),
        capture_offset_nm=0.18,  # step_limit = 0.06 nm
    )
    brain = S.BrainSpec(
        name="E",
        start_node_id="p0",
        nodes={
            "p0": S.NodeSpec(node_id="p0", kind=S.NODE_POSE, pose_index=0, outputs=("pr",)),
            "pr": S.NodeSpec(node_id="pr", kind=S.NODE_PROXIMITY, dock_id="d1", outputs=("", "")),
        },
    )
    # Fast small ligand (R = 0.6 nm) with ns_per_frame = 0.5 -> needs >> 12 substeps!
    cfg_ok = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=1.5, hydro_radius=2.5, brain=brain),
            _sphere_cast("L", count=1, radius=0.5, hydro_radius=0.6),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d1": dock},
        frames=5,
        ns_per_frame=0.5,
        seed=1,
        max_substep_budget=500,
    )
    res_ok = E.Simulation(cfg_ok).run()
    assert res_ok.substeps_per_frame > 12, "Must NOT be silently capped at 12"
    assert res_ok.warnings == []

    # Tight budget triggers explicit cap + warning
    cfg_cap = S.SimConfig(
        cast=cfg_ok.cast,
        box=cfg_ok.box,
        docks=cfg_ok.docks,
        frames=5,
        ns_per_frame=0.5,
        seed=1,
        max_substep_budget=15,
    )
    res_cap = E.Simulation(cfg_cap).run()
    assert res_cap.substeps_per_frame == 15
    assert len(res_cap.warnings) == 1
    assert "max_substep_budget" in res_cap.warnings[0]


# ===========================================================================
# 5. Non-Uniform Box, WALL_BOUNCE, WALL_WRAP, Spatial Grid & Placement
# ===========================================================================
@pytest.mark.unit
def test_non_uniform_box_wall_bounce_and_multi_bead_exclusion():
    rod = np.array([[-1.5, 0.0, 0.0], [0.0, 0.0, 0.0], [1.5, 0.0, 0.0]], dtype=np.float64)
    rad = 0.8
    box_size = (26.0, 14.0, 8.0)
    half = np.array(box_size) * 0.5
    cfg = S.SimConfig(
        cast=(_sphere_cast("Rod", count=8, radius=rad, hydro_radius=1.8, beads_per_pose=(rod,)),),
        box=S.BoxSpec(size_nm=box_size, wall_mode=S.WALL_BOUNCE),
        frames=40,
        ns_per_frame=0.5,
        seed=9,
    )
    res = E.Simulation(cfg).run()
    # Every bead of every rod must remain strictly inside [-L/2 + rad, +L/2 - rad] and non-overlapping
    for f in range(res.position_nm.shape[0]):
        world_beads = []
        for i in range(8):
            wb = res.position_nm[f, i] + rod @ E.qmat(res.rotation_wxyz[f, i]).T
            assert np.all(np.abs(wb) <= half - rad + 1e-6), f"Wall violation at frame {f}, agent {i}"
            world_beads.append(wb)
        for i in range(8):
            for j in range(i + 1, 8):
                ov = E._pair_excess_overlap(world_beads[i], rad, world_beads[j], rad)
                assert ov < 1e-5, f"Bead overlap {ov:.4f} nm at frame {f} between {i} and {j}"


@pytest.mark.unit
def test_wall_wrap_periodic_wrapping_and_cross_boundary_collision():
    box_size = (12.0, 10.0, 8.0)
    half = np.array(box_size) * 0.5
    cfg = S.SimConfig(
        cast=(_sphere_cast("W", count=6, radius=1.0, hydro_radius=1.2, mobility=2.0),),
        box=S.BoxSpec(size_nm=box_size, wall_mode=S.WALL_WRAP),
        frames=60,
        ns_per_frame=1.0,
        seed=13,
    )
    sim = E.Simulation(cfg)
    # Place agent 0 right near +X edge and agent 1 right across -X edge so minimum-image gap is 0.4 nm
    sim.pos[0] = np.array([5.8, 0.0, 0.0])
    sim.pos[1] = np.array([-5.8, 0.0, 0.0])
    # Move other agents away
    for k in range(2, 6):
        sim.pos[k] = np.array([0.0, -3.5 + k * 1.5, 2.5 if k % 2 else -2.5])
    for k in range(6):
        sim._world_cache[k] = None
        sim.grid.insert(k, sim.pos[k])

    # Confirm initial minimum-image overlap (distance across periodic wall is 0.4 < 2.0)
    assert sim._depth([0]) > 1.5

    # Now run a normal valid periodic simulation and verify coordinates stay in [-half, half)
    # and periodic minimum-image excluded volume holds everywhere!
    res = E.Simulation(cfg).run()
    assert np.all(res.position_nm >= -half - 1e-9)
    assert np.all(res.position_nm <= half + 1e-9)
    # Verify actual wrap jumps occurred on at least one axis
    diffs = np.abs(np.diff(res.position_nm, axis=0))
    assert np.any(diffs > 3.0), "Expected periodic boundary crossing during long fast walk"
    # Verify no minimum-image bead overlap on any frame
    box_arr = np.array(box_size)
    for f in range(res.position_nm.shape[0]):
        for i in range(6):
            for j in range(i + 1, 6):
                dp = E._min_image_diff(res.position_nm[f, j] - res.position_nm[f, i], box_arr)
                assert float(np.linalg.norm(dp)) >= 2.0 - 1e-5


@pytest.mark.unit
def test_spatial_grid_scaling_60_agents_and_zero_agents():
    # Zero agents edge case
    empty_cfg = S.SimConfig(
        cast=(),
        box=S.BoxSpec(size_nm=(20.0, 20.0, 20.0)),
        frames=5,
        seed=1,
    )
    pos, rot, ok, msg, vol, mol, fill = E.preview_initial_placement(empty_cfg)
    assert ok and pos.shape == (0, 3) and rot.shape == (0, 4) and fill == 0.0
    empty_res = E.Simulation(empty_cfg).run()
    assert empty_res.position_nm.shape == (5, 0, 3)

    # 60 active agents in a box: fast & non-overlapping
    cfg = S.SimConfig(
        cast=(_sphere_cast("Crowd", count=60, radius=1.0, hydro_radius=1.5),),
        box=S.BoxSpec(size_nm=(36.0, 36.0, 36.0), wall_mode=S.WALL_BOUNCE),
        frames=20,
        ns_per_frame=0.5,
        seed=5,
    )
    res = E.Simulation(cfg).run()
    assert res.position_nm.shape == (20, 60, 3)
    # Check pairwise distance matrix on last frame
    p = res.position_nm[-1]
    dmat = np.linalg.norm(p[:, None, :] - p[None, :, :], axis=2) + np.eye(60) * 100.0
    assert float(dmat.min()) >= 2.0 - 1e-5


@pytest.mark.unit
def test_preview_initial_placement_molarity_fill_and_overflow_error():
    cfg_ok = S.SimConfig(
        cast=(
            _sphere_cast("Enzyme", count=4, radius=1.5, hydro_radius=2.0),
            _sphere_cast("DNA", count=20, radius=1.0, hydro_radius=2.0),
        ),
        box=S.BoxSpec(size_nm=(24.0, 24.0, 24.0)),
        frames=5,
        seed=77,
    )
    pos, rot, ok, msg, vol, mol, fill = E.preview_initial_placement(cfg_ok)
    assert ok
    assert vol == pytest.approx(24.0 ** 3)
    assert pos.shape == (24, 3) and rot.shape == (24, 4)
    # Check exact molarity formula: 24 molecules / (6.02214076e-4 * 13824) ~ 2.88 mM
    expected_dna_mM = 20.0 / (6.02214076e-4 * 24.0 ** 3)
    assert mol["DNA"] == pytest.approx(expected_dna_mM, rel=1e-6)
    expected_fill = 24.0 * (4.0 / 3.0) * math.pi * (2.0 ** 3) / (24.0 ** 3)
    assert fill == pytest.approx(expected_fill, rel=1e-6)
    assert "24 agents" in msg

    # Simulation Frame 0 matches preview_initial_placement bit-for-bit!
    sim = E.Simulation(cfg_ok)
    assert np.array_equal(sim.pos, pos)
    assert np.array_equal(sim.q, rot)

    # Tiny box fails gracefully in preview and raises ValueError in Simulation
    cfg_small = S.SimConfig(
        cast=(_sphere_cast("Huge", count=10, radius=3.0, hydro_radius=3.0),),
        box=S.BoxSpec(size_nm=(7.0, 7.0, 7.0)),
        frames=5,
        seed=1,
    )
    _, _, ok_small, msg_small, _, _, _ = E.preview_initial_placement(cfg_small)
    assert not ok_small
    assert "too small" in msg_small.lower()
    with pytest.raises(ValueError, match="too small"):
        E.Simulation(cfg_small)


# ===========================================================================
# 6. Event-Driven Brain: Competing-Rate Wait, Gillespie Equivalence, Loops
# ===========================================================================
@pytest.mark.unit
def test_wait_fixed_and_physical_ns_override():
    brain = S.BrainSpec(
        name="Fixed",
        start_node_id="p0",
        nodes={
            "p0": S.NodeSpec(node_id="p0", kind=S.NODE_POSE, pose_index=0, outputs=("w_fix",)),
            "w_fix": S.NodeSpec(
                node_id="w_fix", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED,
                wait_frames=12.0, outputs=("p1",)
            ),
            "p1": S.NodeSpec(node_id="p1", kind=S.NODE_POSE, pose_index=1, blend_frames=0, outputs=("w_ns",)),
            "w_ns": S.NodeSpec(
                node_id="w_ns", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED,
                wait_frames=999.0, wait_physical_ns=4.0, outputs=("p2",)
            ),
            "p2": S.NodeSpec(node_id="p2", kind=S.NODE_POSE, pose_index=2, blend_frames=0),
        },
    )
    cfg = S.SimConfig(
        cast=(_sphere_cast("T", count=1, mobility=0.0, brain=brain, poses=3),),
        box=S.BoxSpec(size_nm=(20.0, 20.0, 20.0)),
        frames=30,
        ns_per_frame=0.5,  # 4.0 ns == 8 frames -> p2 at frame 12 + 8 = 20!
        seed=1,
    )
    res = E.Simulation(cfg).run()
    pose_evs = [(e.frame, e.node_id) for e in res.events if e.kind == "POSE"]
    assert pose_evs == [(12, "p1"), (20, "p2")]
    assert res.pose_index[11, 0] == 0
    assert res.pose_index[12, 0] == 1
    assert res.pose_index[19, 0] == 1
    assert res.pose_index[20, 0] == 2


@pytest.mark.unit
def test_random_wait_uniform_inclusive_frames_and_seed():
    """Every integer in 30..40 is equally likely, even at a fractional entry time."""
    cfg = S.SimConfig(cast=(_sphere_cast("A"),), box=S.BoxSpec(size_nm=(20, 20, 20)),
                      ns_per_frame=0.25, seed=15)
    wait = S.NodeSpec("w", S.NODE_WAIT, wait_mode=S.WAIT_RANDOM,
                      wait_min_frames=30, wait_max_frames=40)
    sim = E.Simulation(cfg)
    deadlines = np.array([sim._sample_wait_deadline(wait, 0.125) for _ in range(55_000)])
    delays, counts = np.unique((deadlines - 0.125) / 0.25, return_counts=True)
    np.testing.assert_array_equal(delays, np.arange(30, 41))
    # 5,000 expected per bucket, standard deviation below 68.
    assert np.all(np.abs(counts - 5000) < 400), counts
    repeat = E.Simulation(cfg)
    assert np.array_equal(deadlines[:100], [repeat._sample_wait_deadline(wait, 0.125)
                                            for _ in range(100)])
    np.testing.assert_array_equal(sim.motion_rng.random(20), repeat.motion_rng.random(20))


@pytest.mark.unit
def test_random_wait_equal_bounds_and_invalid_ranges():
    cfg = S.SimConfig(cast=(_sphere_cast("A"),), box=S.BoxSpec(size_nm=(20, 20, 20)),
                      ns_per_frame=0.5)
    sim = E.Simulation(cfg)
    wait = S.NodeSpec("w", S.NODE_WAIT, wait_mode=S.WAIT_RANDOM,
                      wait_min_frames=4, wait_max_frames=4)
    assert sim._sample_wait_deadline(wait, 1.25) == 3.25
    for lo, hi in [(0, 2), (7, 3), (1.5, 4), (1, 3.75)]:
        with pytest.raises(ValueError, match="Random"):
            sim._sample_wait_deadline(S.NodeSpec("w", S.NODE_WAIT, wait_mode=S.WAIT_RANDOM,
                                                 wait_min_frames=lo, wait_max_frames=hi), 0)


@pytest.mark.unit
def test_random_wait_never_slips_past_max_on_a_fractional_clock():
    """A one-frame range must fire on every frame, even after hundreds of loops."""
    brain = S.BrainSpec("Loop", "p", {
        "p": S.NodeSpec("p", S.NODE_POSE, pose_index=0, blend_frames=0, outputs=("w",)),
        "w": S.NodeSpec("w", S.NODE_WAIT, wait_mode=S.WAIT_RANDOM, wait_max_frames=1,
                        outputs=("p",)),
    })
    cfg = S.SimConfig(cast=(_sphere_cast("A", mobility=0, tumbling=0, brain=brain),),
                      box=S.BoxSpec(size_nm=(20, 20, 20)), ns_per_frame=42.3, frames=500)
    events = E.Simulation(cfg).run().events
    assert [e.frame for e in events if e.kind == "WAIT_WIN"] == list(range(1, 500))


@pytest.mark.unit
def test_gillespie_competing_rates_equals_wait_then_chance():
    """Racing half-lives h/p and h/(1-p) equals Wait(h) -> Chance(p) in time & split."""
    h = 10.0
    p = 0.30
    n_agents = 300
    frames = 120

    # Model A: Wait(h) -> Chance(p) -> Commit / Unbind
    brain_a = S.BrainSpec(
        name="WaitChance",
        start_node_id="es",
        nodes={
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0, outputs=("w",)),
            "w": S.NodeSpec(
                node_id="w", kind=S.NODE_WAIT, wait_mode=S.WAIT_HALF_LIFE,
                wait_frames=h, outputs=("ch",)
            ),
            "ch": S.NodeSpec(node_id="ch", kind=S.NODE_CHANCE, chance=p, outputs=("commit", "unbind")),
            "commit": S.NodeSpec(node_id="commit", kind=S.NODE_POSE, pose_index=1, blend_frames=0),
            "unbind": S.NodeSpec(node_id="unbind", kind=S.NODE_POSE, pose_index=2, blend_frames=0),
        },
    )

    # Model B: Two racing Wait nodes with h1 = h / p (Commit) and h2 = h / (1 - p) (Unbind)
    brain_b = S.BrainSpec(
        name="CompetingWaits",
        start_node_id="es",
        nodes={
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0, outputs=("w_commit", "w_unbind")),
            "w_commit": S.NodeSpec(
                node_id="w_commit", kind=S.NODE_WAIT, wait_mode=S.WAIT_HALF_LIFE,
                wait_frames=h / p, outputs=("commit",)
            ),
            "w_unbind": S.NodeSpec(
                node_id="w_unbind", kind=S.NODE_WAIT, wait_mode=S.WAIT_HALF_LIFE,
                wait_frames=h / (1.0 - p), outputs=("unbind",)
            ),
            "commit": S.NodeSpec(node_id="commit", kind=S.NODE_POSE, pose_index=1, blend_frames=0),
            "unbind": S.NodeSpec(node_id="unbind", kind=S.NODE_POSE, pose_index=2, blend_frames=0),
        },
    )

    def _run_model(brain, seed):
        cfg = S.SimConfig(
            cast=(_sphere_cast("E", count=n_agents, radius=0.1, hydro_radius=1.0, mobility=0.0, brain=brain, poses=3),),
            box=S.BoxSpec(size_nm=(80.0, 80.0, 80.0)),
            frames=frames,
            ns_per_frame=1.0,
            seed=seed,
        )
        res = E.Simulation(cfg).run()
        exit_times = []
        commits = 0
        total = 0
        for e in res.events:
            if e.kind == "POSE" and e.node_id in ("commit", "unbind"):
                exit_times.append((e.frame - 1) + e.substep_t)
                total += 1
                if e.node_id == "commit":
                    commits += 1
        return np.array(exit_times), commits / max(1, total)

    times_a, frac_a = _run_model(brain_a, seed=101)
    times_b, frac_b = _run_model(brain_b, seed=202)

    expected_mean = h / math.log(2.0)  # 14.427 frames (NOT 10.0!)
    assert abs(float(np.mean(times_a)) - expected_mean) / expected_mean < 0.15
    assert abs(float(np.mean(times_b)) - expected_mean) / expected_mean < 0.15
    assert abs(frac_a - p) < 0.06
    assert abs(frac_b - p) < 0.06
    assert abs(frac_a - frac_b) < 0.08


@pytest.mark.unit
def test_back_to_cycle_zero_time_loop_guard_and_sequence_group():
    # 1. Pathological zero-time loop does NOT hang and logs warning
    loop_brain = S.BrainSpec(
        name="Loop",
        start_node_id="p0",
        nodes={
            "p0": S.NodeSpec(node_id="p0", kind=S.NODE_POSE, pose_index=0, blend_frames=0, outputs=("bt",)),
            "bt": S.NodeSpec(node_id="bt", kind=S.NODE_BACK_TO, target_node_id="p0"),
        },
    )
    cfg_loop = S.SimConfig(
        cast=(_sphere_cast("L", count=1, mobility=0.0, brain=loop_brain),),
        box=S.BoxSpec(size_nm=(20.0, 20.0, 20.0)),
        frames=5,
        seed=1,
    )
    # Trigger immediate transition on frame 1 via zero fixed wait into loop
    loop_brain2 = S.BrainSpec(
        name="Loop2",
        start_node_id="p0",
        nodes={
            "p0": S.NodeSpec(node_id="p0", kind=S.NODE_POSE, pose_index=0, blend_frames=0, outputs=("w0",)),
            "w0": S.NodeSpec(node_id="w0", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=0.0, outputs=("bt",)),
            "bt": S.NodeSpec(node_id="bt", kind=S.NODE_BACK_TO, target_node_id="p0"),
        },
    )
    cfg_loop2 = S.SimConfig(
        cast=(_sphere_cast("L", count=1, mobility=0.0, brain=loop_brain2),),
        box=S.BoxSpec(size_nm=(20.0, 20.0, 20.0)),
        frames=3,
        seed=1,
    )
    res_loop = E.Simulation(cfg_loop2).run()
    assert any("loop" in w.lower() for w in res_loop.warnings)

    # 2. Shared sequence_group duration: TS1 -> TS2 -> TS3 shares 30 frames total!
    seq_brain = S.BrainSpec(
        name="Seq",
        start_node_id="es",
        nodes={
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0, outputs=("w0",)),
            "w0": S.NodeSpec(node_id="w0", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=2.0, outputs=("ts1",)),
            "ts1": S.NodeSpec(
                node_id="ts1", kind=S.NODE_POSE, pose_index=1, blend_frames=20,
                sequence_group="commit", sequence_total_frames=30, outputs=("ts2",)
            ),
            "ts2": S.NodeSpec(
                node_id="ts2", kind=S.NODE_POSE, pose_index=2, blend_frames=20,
                sequence_group="commit", sequence_total_frames=30, outputs=("ts3",)
            ),
            "ts3": S.NodeSpec(
                node_id="ts3", kind=S.NODE_POSE, pose_index=3, blend_frames=20,
                sequence_group="commit", sequence_total_frames=30, outputs=("ep",)
            ),
            "ep": S.NodeSpec(node_id="ep", kind=S.NODE_POSE, pose_index=4, blend_frames=0),
        },
    )
    cfg_seq = S.SimConfig(
        cast=(_sphere_cast("Seq", count=1, mobility=0.0, brain=seq_brain, poses=5),),
        box=S.BoxSpec(size_nm=(20.0, 20.0, 20.0)),
        frames=45,
        ns_per_frame=1.0,
        seed=1,
    )
    res_seq = E.Simulation(cfg_seq).run()
    pose_frames = {e.node_id: e.frame for e in res_seq.events if e.kind == "POSE"}
    assert pose_frames["ts1"] == 2
    assert pose_frames["ts2"] == 12
    assert pose_frames["ts3"] == 22
    assert pose_frames["ep"] == 32  # exact 30 frames for TS1+TS2+TS3!


# ===========================================================================
# 7. Proximity: Twist, 2-Fold Symmetry, Tail-First Reorientation & Hysteresis
# ===========================================================================
@pytest.mark.unit
def test_proximity_checks_twist_and_two_fold_symmetry():
    """Twist around contact normal is enforced; 2-fold symmetry accepts 180-deg flip."""
    def _make_sim(two_fold: bool):
        dock = S.DockSpec(
            pose_uid="es",
            anchor_type=0,
            partner_type=1,
            partner_slot="DNA",
            rel_pos_nm=(0.0, 0.0, 3.0),
            rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
            patch_anchor_nm=(0.0, 0.0, 1.5),
            patch_partner_nm=(0.0, 0.0, -1.5),
            capture_offset_nm=0.5,
            capture_rotation_deg=45.0,
            two_fold_symmetry=two_fold,
        )
        brain = S.BrainSpec(
            name="E",
            start_node_id="free",
            nodes={
                "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
                "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
                "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
                "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0),
            },
        )
        cfg = S.SimConfig(
            cast=(
                _sphere_cast("E", count=1, radius=1.2, hydro_radius=2.0, mobility=0.0, brain=brain),
                _sphere_cast("DNA", count=1, radius=1.2, hydro_radius=2.0, mobility=0.0),
            ),
            box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
            docks={"d": dock},
            frames=3,
            ns_per_frame=0.5,
            seed=1,
        )
        return E.Simulation(cfg)

    # 1. Twist by 90 deg around Z (interface normal!) must FAIL even though faces align!
    sim_twist = _make_sim(two_fold=False)
    q_twist90 = E.qaxis_angle(np.array([0.0, 0.0, 1.0]), math.radians(90.0))
    _place_two_agents(sim_twist, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.0), tuple(q_twist90))
    sim_twist.step()
    assert not any(e.kind == "BIND" for e in sim_twist.events)
    assert sim_twist.funnel["prox"]["contacts"] == 1
    assert sim_twist.funnel["prox"]["oriented"] == 0

    # 2. 180-deg flip about Z fails when two_fold_symmetry=False
    sim_no2 = _make_sim(two_fold=False)
    q_flip180 = E.qaxis_angle(np.array([0.0, 0.0, 1.0]), math.pi)
    _place_two_agents(sim_no2, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.0), tuple(q_flip180))
    sim_no2.step()
    assert not any(e.kind == "BIND" for e in sim_no2.events)

    # 3. 180-deg flip about Z SUCCEEDS when two_fold_symmetry=True!
    sim_yes2 = _make_sim(two_fold=True)
    _place_two_agents(sim_yes2, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.0), tuple(q_flip180))
    sim_yes2.step()
    assert any(e.kind == "BIND" for e in sim_yes2.events)
    assert sim_yes2.funnel["prox"]["bound"] == 1


@pytest.mark.unit
def test_tail_first_bump_rotates_into_alignment_without_separating():
    """Wrong-angle contact tumbles into alignment while still touching and IMMEDIATELY qualifies."""
    dock = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="S",
        rel_pos_nm=(0.0, 0.0, 3.0),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5),
        patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.55,
        capture_rotation_deg=45.0,
    )
    brain = S.BrainSpec(
        name="E",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0),
        },
    )
    cfg = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=1.2, hydro_radius=2.0, mobility=0.0, brain=brain),
            _sphere_cast("S", count=1, radius=1.2, hydro_radius=2.0, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock},
        frames=5,
        ns_per_frame=0.5,
        seed=1,
    )
    sim = E.Simulation(cfg)
    # Start right at the interface patch (offset = 0.0 nm) with wrong twist 75 deg > 45 deg
    q_wrong = E.qaxis_angle(np.array([0.0, 0.0, 1.0]), math.radians(75.0))
    _place_two_agents(sim, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.0), tuple(q_wrong))
    sim.step()
    assert sim.funnel["prox"]["contacts"] == 1
    assert sim.funnel["prox"]["bound"] == 0
    assert not any(e.kind == "NEAR_MISS" for e in sim.events)

    # Rotate in place (WITHOUT ever separating!) to 25 deg <= 45 deg
    q_good = E.qaxis_angle(np.array([0.0, 0.0, 1.0]), math.radians(25.0))
    sim.q[1] = q_good
    sim._world_cache[1] = None
    sim.step()
    assert sim.funnel["prox"]["contacts"] == 1  # still the same contact episode!
    assert sim.funnel["prox"]["oriented"] == 1
    assert sim.funnel["prox"]["bound"] == 1
    assert sim.anchor_of[1] == 0


@pytest.mark.unit
def test_near_miss_plain_english_reason_hysteresis_and_unwired_fail_preserves_wait():
    """Exiting wrong-angle contact logs plain-English NEAR_MISS and does not reset Wait when Fail unwired."""
    dock = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="DNA",
        rel_pos_nm=(0.0, 0.0, 3.0),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5),
        patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.55,
        capture_rotation_deg=45.0,
    )
    brain_unwired = S.BrainSpec(
        name="E",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox", "w")),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=1),
            "w": S.NodeSpec(node_id="w", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=5.0, outputs=("alt",)),
            "alt": S.NodeSpec(node_id="alt", kind=S.NODE_POSE, pose_index=1, blend_frames=0),
        },
    )
    cfg = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=1.2, hydro_radius=2.0, mobility=0.0, brain=brain_unwired, poses=2),
            _sphere_cast("DNA", count=1, radius=1.2, hydro_radius=2.0, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock},
        frames=8,
        ns_per_frame=1.0,
        seed=1,
    )
    sim = E.Simulation(cfg)
    initial_deadline = float(sim.wait_deadline_ns[0])

    # Frame 1: wrong-angle contact (73 deg > 45 deg)
    q73 = E.qaxis_angle(np.array([0.0, 0.0, 1.0]), math.radians(73.0))
    _place_two_agents(sim, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.0), tuple(q73))
    sim.step()
    assert not any(e.kind == "NEAR_MISS" for e in sim.events)

    # Frame 2: still inside hysteresis shell (offset = 0.65 <= 1.35 * 0.55 = 0.7425) -> no NEAR_MISS yet!
    _place_two_agents(sim, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.65), tuple(q73))
    sim.step()
    assert not any(e.kind == "NEAR_MISS" for e in sim.events)

    # Frame 3: exit past outer hysteresis shell (offset = 1.5 > 0.7425) -> ONE NEAR_MISS!
    _place_two_agents(sim, (0, 0, 0), (1, 0, 0, 0), (0, 0, 4.5), tuple(q73))
    sim.step()
    near_misses = [e for e in sim.events if e.kind == "NEAR_MISS"]
    assert len(near_misses) == 1
    assert "DNA #1 missed" in near_misses[0].reason
    assert "rotation 73 deg > 45 deg" in near_misses[0].reason
    # Unwired Fail MUST NOT reset the Pose's Wait deadline!
    assert sim.wait_deadline_ns[0] == pytest.approx(initial_deadline)

    # Wait expires on exact Frame 5 as scheduled!
    sim.step()  # frame 4
    assert sim.node_id[0] == "free"
    sim.step()  # frame 5
    assert sim.node_id[0] == "alt"

    # Now test WITH Fail wired: fires once on exit past outer shell
    brain_wired = S.BrainSpec(
        name="E_wired",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "missed_pose")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=1),
            "missed_pose": S.NodeSpec(node_id="missed_pose", kind=S.NODE_POSE, pose_index=1, blend_frames=0),
        },
    )
    cfg_w = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=1.2, hydro_radius=2.0, mobility=0.0, brain=brain_wired, poses=2),
            _sphere_cast("DNA", count=1, radius=1.2, hydro_radius=2.0, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock},
        frames=5,
        ns_per_frame=1.0,
        seed=1,
    )
    sim_w = E.Simulation(cfg_w)
    _place_two_agents(sim_w, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.0), tuple(q73))
    sim_w.step()
    assert sim_w.node_id[0] == "free"
    _place_two_agents(sim_w, (0, 0, 0), (1, 0, 0, 0), (0, 0, 4.5), tuple(q73))
    sim_w.step()
    assert sim_w.node_id[0] == "missed_pose"


# ===========================================================================
# 8. Substep Invariance of CheckChance Contact Hazard
# ===========================================================================
@pytest.mark.unit
def test_check_chance_contact_hazard_is_substep_invariant():
    """Adding a fast small bystander (20x+ more substeps/frame) leaves bind probability invariant."""
    p_target = 0.50
    t_ref = 1.0
    n_pairs = 500  # 500 isolated pairs in one run -> fast AND tiny binomial SE (~0.022)

    def _run_batch(add_fast_bystander: bool, seed: int) -> Tuple[float, int]:
        dock = S.DockSpec(
            pose_uid="es",
            anchor_type=0,
            partner_type=1,
            partner_slot="S",
            rel_pos_nm=(0.0, 0.0, 3.0),
            rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
            patch_anchor_nm=(0.0, 0.0, 1.5),
            patch_partner_nm=(0.0, 0.0, -1.5),
            capture_offset_nm=0.50,
            capture_rotation_deg=45.0,
            ref_contact_ns=t_ref,
        )
        brain = S.BrainSpec(
            name="E",
            start_node_id="free",
            nodes={
                "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
                "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("ch", "")),
                "ch": S.NodeSpec(
                    node_id="ch", kind=S.NODE_CHANCE, chance=p_target,
                    use_contact_hazard=True, outputs=("bind", "")
                ),
                "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
                "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0),
            },
        )
        cast = [
            _sphere_cast("E", count=n_pairs, radius=0.8, hydro_radius=2.0, mobility=0.0, brain=brain),
            _sphere_cast("S", count=n_pairs, radius=0.8, hydro_radius=2.0, mobility=0.0),
        ]
        if add_fast_bystander:
            # Tiny fast ligand forces ~25x more substeps per frame!
            cast.append(_sphere_cast("Tiny", count=1, radius=0.3, hydro_radius=0.8, mobility=1.0))

        cfg = S.SimConfig(
            cast=tuple(cast),
            box=S.BoxSpec(size_nm=(260.0, 260.0, 260.0)),
            docks={"d": dock},
            frames=2,
            ns_per_frame=1.0,  # 1 frame == exact 1.0 ns == t_ref!
            seed=seed,
            max_substep_budget=500,
        )
        sim = E.Simulation(cfg)
        # Arrange 500 completely isolated anchor-substrate pairs on a 10x10x5 lattice (spacing 16 nm)
        idx = 0
        for ix in range(10):
            for iy in range(10):
                for iz in range(5):
                    base = np.array([-72.0 + ix * 16.0, -72.0 + iy * 16.0, -40.0 + iz * 16.0])
                    e_i = idx
                    s_i = n_pairs + idx
                    sim.pos[e_i] = base
                    sim.q[e_i] = np.array([1.0, 0.0, 0.0, 0.0])
                    sim.pos[s_i] = base + np.array([0.0, 0.0, 3.0])
                    sim.q[s_i] = np.array([1.0, 0.0, 0.0, 0.0])
                    sim._world_cache[e_i] = None
                    sim._world_cache[s_i] = None
                    sim.grid.insert(e_i, sim.pos[e_i])
                    sim.grid.insert(s_i, sim.pos[s_i])
                    idx += 1
        if add_fast_bystander:
            tiny_i = 2 * n_pairs
            sim.pos[tiny_i] = np.array([115.0, 115.0, 115.0])
            sim._world_cache[tiny_i] = None
            sim.grid.insert(tiny_i, sim.pos[tiny_i])

        sim.step()  # exactly 1.0 ns spent inside qualified window
        bound = int(np.sum(sim.anchor_of[n_pairs:2 * n_pairs] >= 0))
        return bound / float(n_pairs), sim.substeps()

    rate_low, sub_low = _run_batch(add_fast_bystander=False, seed=101)
    rate_high, sub_high = _run_batch(add_fast_bystander=True, seed=202)
    assert sub_low == 1
    assert sub_high >= 20, f"Expected high substep count with fast ligand, got {sub_high}"
    assert abs(rate_low - p_target) < 0.07
    assert abs(rate_high - p_target) < 0.07
    assert abs(rate_low - rate_high) < 0.08

    # Also check ref_contact_ns <= 0: exact once-per-qualified-entry roll (not re-rolled per substep)
    dock_once = S.DockSpec(
        pose_uid="es", anchor_type=0, partner_type=1, partner_slot="S",
        rel_pos_nm=(0.0, 0.0, 3.0), rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5), patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.50, capture_rotation_deg=45.0, ref_contact_ns=0.0,
    )
    brain_once = S.BrainSpec(
        name="E_once", start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("ch", "")),
            "ch": S.NodeSpec(node_id="ch", kind=S.NODE_CHANCE, chance=0.0, use_contact_hazard=True, outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0),
        },
    )
    cfg_once = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0, brain=brain_once),
            _sphere_cast("S", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0),
            _sphere_cast("Tiny", count=1, radius=0.3, hydro_radius=0.8, mobility=1.0),
        ),
        box=S.BoxSpec(size_nm=(40.0, 40.0, 40.0)),
        docks={"d": dock_once},
        frames=4,
        ns_per_frame=1.0,
        seed=3,
    )
    sim_once = E.Simulation(cfg_once)
    _place_two_agents(sim_once, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.0), (1, 0, 0, 0))
    sim_once.pos[2] = np.array([15.0, 15.0, 15.0])
    sim_once._world_cache[2] = None
    sim_once.grid.insert(2, sim_once.pos[2])
    sim_once.step()
    sim_once.step()
    # Even across ~60+ substeps, ref_contact_ns <= 0 rolls ONLY ONCE per entry!
    assert sim_once.funnel["ch"]["failed_chance"] == 1
    assert sim_once.funnel["prox"]["failed_chance"] == 1


# ===========================================================================
# 9. Bind, Automatic Occupancy, Settle Modes, Clash Detection & Seat-Then-Close
# ===========================================================================
@pytest.mark.unit
def test_automatic_occupancy_prevents_double_claim():
    """Two anchors simultaneously touching one free substrate: only ONE can claim it."""
    dock = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="S",
        rel_pos_nm=(0.0, 0.0, 3.0),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5),
        patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.6,
        capture_rotation_deg=180.0,
    )
    brain = S.BrainSpec(
        name="E",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_FRAMES, settle_frames=4, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0),
        },
    )
    cfg = S.SimConfig(
        cast=(
            _sphere_cast("E", count=2, radius=1.0, hydro_radius=2.0, mobility=0.0, brain=brain),
            _sphere_cast("S", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock},
        frames=8,
        ns_per_frame=0.5,
        seed=3,
    )
    sim = E.Simulation(cfg)
    # Place E0 at (0,0,-3) facing +Z and E1 at (0,0,+3) rotated 180 around X (facing -Z),
    # both pointing directly at S at (0,0,0)!
    sim.pos[0] = np.array([0.0, 0.0, -3.0])
    sim.q[0] = np.array([1.0, 0.0, 0.0, 0.0])
    sim.pos[1] = np.array([0.0, 0.0, 3.0])
    sim.q[1] = E.qaxis_angle(np.array([1.0, 0.0, 0.0]), math.pi)
    sim.pos[2] = np.array([0.0, 0.0, 0.0])
    sim.q[2] = np.array([1.0, 0.0, 0.0, 0.0])
    for idx in range(3):
        sim._world_cache[idx] = None
        sim.grid.insert(idx, sim.pos[idx])

    for _ in range(6):
        sim.step()
    bind_evs = [e for e in sim.events if e.kind == "BIND"]
    assert len(bind_evs) == 1
    assert sim.anchor_of[2] in (0, 1)
    loser = 1 - int(sim.anchor_of[2])
    assert sim.node_id[loser] == "free"
    assert len(sim.held_partners[loser]) == 0


@pytest.mark.unit
def test_settle_modes_rmsd_shared_blend_and_es_timer_after_settle():
    """Verify SETTLE_HOLD, SETTLE_FRAMES, SETTLE_AUTO caps/RMSD, and ES timer arming after settle."""
    open_beads = np.array([[0.0, 0.0, 0.0], [1.5, 0.0, 0.0]], dtype=np.float64)
    closed_beads = np.array([[0.0, 0.0, 0.0], [1.2, 0.0, 0.4]], dtype=np.float64)

    dock = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="S",
        rel_pos_nm=(0.0, 0.0, 3.0),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5),
        patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.60,
        capture_rotation_deg=45.0,
    )

    def _run_settle(mode: str, settle_frames: int = 6, max_nm: float = 1.0, max_deg: float = 65.0,
                    init_pos=(0.0, 0.0, 3.45), init_deg: float = 30.0):
        brain = S.BrainSpec(
            name="E",
            start_node_id="free",
            nodes={
                "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
                "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
                "bind": S.NodeSpec(
                    node_id="bind", kind=S.NODE_BIND, settle_mode=mode,
                    settle_frames=settle_frames, max_settle_nm=max_nm, max_settle_deg=max_deg,
                    outputs=("es",)
                ),
                "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=1, outputs=("w_es",),
                                 pose_uid="es", color_uid="active", color_frames=4),
                "w_es": S.NodeSpec(node_id="w_es", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=5.0, outputs=("rel",)),
                "rel": S.NodeSpec(node_id="rel", kind=S.NODE_RELEASE, outputs=("done",)),
                "done": S.NodeSpec(node_id="done", kind=S.NODE_POSE, pose_index=0, blend_frames=0,
                                   pose_uid="free", color_uid="inactive"),
            },
        )
        cfg = S.SimConfig(
            cast=(
                _sphere_cast("E", count=1, radius=0.8, hydro_radius=2.0, mobility=0.0, brain=brain,
                             beads_per_pose=(open_beads, closed_beads)),
                _sphere_cast("S", count=1, radius=0.8, hydro_radius=2.0, mobility=0.0),
            ),
            box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
            docks={"d": dock},
            frames=25,
            ns_per_frame=0.5,
            seed=11,
        )
        sim = E.Simulation(cfg)
        q_init = E.qaxis_angle(np.array([0.0, 0.0, 1.0]), math.radians(init_deg))
        _place_two_agents(sim, (0, 0, 0), (1, 0, 0, 0), init_pos, tuple(q_init))
        snaps = [sim._snapshot()]
        for _ in range(20):
            sim.step()
            snaps.append(sim._snapshot())
        return sim, sim._pack_result(snaps, list(sim.events), 0, True)

    # 1. SETTLE_HOLD locks exact initial relative transform (0.45 nm offset preserved)
    _, res_hold = _run_settle(S.SETTLE_HOLD)
    assert np.allclose(res_hold.position_nm[2, 1], [0.0, 0.0, 3.45], atol=1e-6)
    rel_evs_hold = [e.frame for e in res_hold.events if e.kind == "RELEASE"]
    assert rel_evs_hold == [6]  # Bind at frame 1 + 0 settle + 5 fixed wait = frame 6

    # 2. SETTLE_FRAMES (6 frames): shared blend_u rises monotonically, lands at exact (0,0,3.0) with <0.01 nm error,
    #    and ES fixed wait (5 frames) fires ONLY AFTER settle finishes (1 + 6 + 5 = frame 12)!
    _, res_fr = _run_settle(S.SETTLE_FRAMES, settle_frames=6)
    es_enter = [e.frame for e in res_fr.events if e.kind == "POSE" and e.node_id == "es"]
    rel_fr = [e.frame for e in res_fr.events if e.kind == "RELEASE"]
    assert es_enter == [7]   # frame 1 bind + 6 settle frames = frame 7
    assert rel_fr == [12]    # frame 7 ES entry + 5 wait frames = frame 12!
    # Color goes to the held partner only while it belongs to this complex.
    active = S.ColorChange(7, "es", "active", 4)
    assert res_fr.color_changes == {0: [active, S.ColorChange(12, "free", "inactive", 0)],
                                    1: [active]}
    # Check shared blend_u progressed smoothly during settle frames 2..6
    us = [float(res_fr.pose_blend_u[f, 0]) for f in range(2, 7)]
    assert all(0.0 < u < 1.0 for u in us)
    assert us == sorted(us)
    # Check settled partner landed at exact dock position & orientation (< 1e-6 nm error!)
    err_nm = float(np.linalg.norm(res_fr.position_nm[7, 1] - np.array([0.0, 0.0, 3.0])))
    err_deg = math.degrees(E.qangle_rad(res_fr.rotation_wxyz[7, 1], np.array([1.0, 0.0, 0.0, 0.0])))
    assert err_nm < 1e-6
    assert err_deg < 1e-4

    # 3. SETTLE_AUTO: duration clamped to [2, 12], exact landing at dock
    _, res_auto = _run_settle(S.SETTLE_AUTO, max_nm=1.0, max_deg=65.0)
    es_auto = [e.frame for e in res_auto.events if e.kind == "POSE" and e.node_id == "es"]
    assert len(es_auto) == 1
    settle_len = es_auto[0] - 1
    assert 2 <= settle_len <= 12
    assert float(np.linalg.norm(res_auto.position_nm[es_auto[0], 1] - np.array([0.0, 0.0, 3.0]))) < 1e-6

    # 4. SETTLE_AUTO rejects when residual exceeds max_settle_nm / max_settle_deg!
    _, res_cap = _run_settle(S.SETTLE_AUTO, max_nm=0.20, max_deg=65.0, init_pos=(0.0, 0.0, 3.45))
    assert not any(e.kind == "BIND" for e in res_cap.events)
    assert any(e.kind == "SETTLE_BLOCKED" for e in res_cap.events)
    assert res_cap.funnel["prox"]["blocked"] == 1
    assert res_cap.color_changes == {}


@pytest.mark.unit
def test_jaw_closure_clash_vs_baseline_overlap_and_seat_then_close():
    """Fixes prototype _depth() blind spot: catches jaw clashes, respects crystal baseline, & uses seat-then-close."""
    # Enzyme has 2 beads: base at (0,0,0) and a hinged jaw bead.
    # Partner sits at (0, 0, 2.0) when docked (bead radius 0.6 each -> sum radii = 1.2).
    rad = 0.6

    # Case A: Baseline crystal overlap allowed (jaw sits 0.95 nm from partner -> raw overlap 0.25 nm)
    open_beads = np.array([[0.0, 0.0, 0.0], [2.2, 0.0, 2.0]], dtype=np.float64)
    crystal_closed = np.array([[0.0, 0.0, 0.0], [0.95, 0.0, 2.0]], dtype=np.float64)
    # Clashing jaw drives straight through partner at (0, 0, 2.0) -> raw overlap 1.10 nm!
    clash_closed = np.array([[0.0, 0.0, 0.0], [0.10, 0.0, 2.0]], dtype=np.float64)

    def _test_case(closed_beads, baseline_nm, baseline_pair, init_partner_pos, settle_frames=6):
        dock = S.DockSpec(
            pose_uid="es",
            anchor_type=0,
            partner_type=1,
            partner_slot="DNA",
            rel_pos_nm=(0.0, 0.0, 2.0),
            rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
            patch_anchor_nm=(0.0, 0.0, 1.0),
            patch_partner_nm=(0.0, 0.0, -1.0),
            capture_offset_nm=1.2,
            capture_rotation_deg=45.0,
            baseline_overlap_nm=baseline_nm,
            baseline_pair_overlap=baseline_pair,
        )
        brain = S.BrainSpec(
            name="E",
            start_node_id="free",
            nodes={
                "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
                "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
                "bind": S.NodeSpec(
                    node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_FRAMES,
                    settle_frames=settle_frames, outputs=("es",)
                ),
                "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=1),
            },
        )
        cfg = S.SimConfig(
            cast=(
                _sphere_cast("E", count=1, radius=rad, hydro_radius=2.0, mobility=0.0, brain=brain,
                             beads_per_pose=(open_beads, closed_beads)),
                _sphere_cast("DNA", count=1, radius=rad, hydro_radius=1.5, mobility=0.0),
            ),
            box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
            docks={"d": dock},
            frames=12,
            ns_per_frame=0.5,
            seed=1,
        )
        sim = E.Simulation(cfg)
        _place_two_agents(sim, (0, 0, 0), (1, 0, 0, 0), init_partner_pos, (1, 0, 0, 0))
        for _ in range(10):
            sim.step()
        return sim

    # 1. Valid crystal overlap <= baseline_overlap_nm SUCCEEDS!
    sim_crystal = _test_case(crystal_closed, baseline_nm=0.26, baseline_pair=None, init_partner_pos=(0.0, 0.0, 2.2))
    assert sim_crystal.anchor_of[1] == 0
    assert sim_crystal.funnel["prox"]["bound"] == 1

    # 2. Jaw penetrating DNA beyond baseline (1.10 nm > 0.26 nm) is BLOCKED!
    sim_clash = _test_case(clash_closed, baseline_nm=0.26, baseline_pair=None, init_partner_pos=(0.0, 0.0, 2.2))
    assert sim_clash.anchor_of[1] == -1
    assert sim_clash.funnel["prox"]["blocked"] == 1
    assert any(e.kind == "SETTLE_BLOCKED" for e in sim_clash.events)

    # 3. Per-pair baseline_pair_overlap precision:
    #    Allow 0.40 nm on base bead pair (0, 0) but 0.0 nm on jaw bead pair (1, 0).
    #    crystal_closed has jaw overlap 0.25 nm on (1, 0) -> MUST be caught even though scalar max is 0.40!
    pair_mat = np.array([[0.40], [0.0]], dtype=np.float64)
    sim_pair = _test_case(crystal_closed, baseline_nm=0.40, baseline_pair=pair_mat, init_partner_pos=(0.0, 0.0, 2.2))
    assert sim_pair.anchor_of[1] == -1
    assert any(e.kind == "SETTLE_BLOCKED" for e in sim_pair.events)

    # 4. Seat-then-close rescues a concurrent clash!
    #    Jaw swings from open (0, 0, 4.0) to closed (0, 0, 3.25) — behind the docked partner at (0, 0, 2.0)
    #    (distance at docked = 1.25 > 1.20 -> zero overlap when seated!).
    #    Partner starts at (0, 0, 2.95) (offset = 0.95 <= 1.2).
    #    At u = 0.5 concurrent: partner is at z = 2.475, jaw is at z = 3.625 -> dist 1.15 < 1.20 (CONCURRENT CLASH!).
    #    Wait: make the clash unmistakable: jaw starts at (2.0, 0, 3.1) and closes to (0, 0, 3.25) while
    #    partner approaches from (0.8, 0, 2.8) to (0, 0, 2.0)!
    #    At u = 0.5 concurrent: jaw is at (1.0, 0, 3.175), partner is at (0.4, 0, 2.4) -> dist = 0.98 < 1.20 (CLASH!)
    #    With seat-then-close:
    #      Phase A (jaw stays at (2.0, 0, 3.1)): partner moves (0.8, 0, 2.8) -> (0, 0, 2.0), min dist to jaw = 1.237 > 1.20 (CLEAR!)
    #      Phase B (partner seated at (0, 0, 2.0)): jaw moves (2.0, 0, 3.1) -> (0, 0, 3.25), min dist to partner = 1.25 > 1.20 (CLEAR!)
    open_stc = np.array([[0.0, 0.0, 0.0], [2.0, 0.0, 3.1]], dtype=np.float64)
    closed_stc = np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 3.25]], dtype=np.float64)
    dock_stc = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="DNA",
        rel_pos_nm=(0.0, 0.0, 2.0),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.0),
        patch_partner_nm=(0.0, 0.0, -1.0),
        capture_offset_nm=1.3,
        capture_rotation_deg=45.0,
        baseline_overlap_nm=0.0,
    )
    brain_stc = S.BrainSpec(
        name="E_stc",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(
                node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_FRAMES,
                settle_frames=6, max_settle_nm=1.5, outputs=("es",),
            ),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=1),
        },
    )
    cfg_stc = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=rad, hydro_radius=2.0, mobility=0.0, brain=brain_stc,
                         beads_per_pose=(open_stc, closed_stc)),
            _sphere_cast("DNA", count=1, radius=rad, hydro_radius=1.5, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock_stc},
        frames=12,
        ns_per_frame=0.5,
        seed=1,
    )
    sim_stc = E.Simulation(cfg_stc)
    _place_two_agents(sim_stc, (0, 0, 0), (1, 0, 0, 0), (0.8, 0.0, 2.8), (1, 0, 0, 0))
    # Verify concurrent path actually clashes while seat-then-close succeeds!
    ok_c, _, _ = sim_stc._sweep_settle_path(
        0, 1, 0, 1, np.array([0.8, 0.0, 2.8]), np.array([1.0, 0.0, 0.0, 0.0]),
        np.array([0.0, 0.0, 2.0]), np.array([1.0, 0.0, 0.0, 0.0]), 0.0, None, "CONCURRENT", samples=12
    )
    assert not ok_c, "Expected concurrent path to clash"
    sim_stc.step()
    assert sim_stc.active_settle[0] is not None
    assert sim_stc.active_settle[0].strategy == "SEAT_THEN_CLOSE"
    for _ in range(8):
        sim_stc.step()
    assert sim_stc.anchor_of[1] == 0
    assert sim_stc.node_id[0] == "es"


@pytest.mark.unit
def test_bound_complex_pose_transition_catches_partner_clash_and_complex_diffuses_rigidly():
    """Bound complex pose transition ES->BAD_TS catches jaw-through-partner clash; rigid diffusion uses min mobility."""
    rad = 0.6
    es_beads = np.array([[0.0, 0.0, 0.0], [2.0, 0.0, 2.0]], dtype=np.float64)
    bad_ts_beads = np.array([[0.0, 0.0, 0.0], [0.05, 0.0, 2.0]], dtype=np.float64)  # clips right into partner!

    dock = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="DNA",
        rel_pos_nm=(0.0, 0.0, 2.0),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.0),
        patch_partner_nm=(0.0, 0.0, -1.0),
        capture_offset_nm=0.6,
        capture_rotation_deg=45.0,
        baseline_overlap_nm=0.0,
    )
    brain = S.BrainSpec(
        name="E",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0, outputs=("w",)),
            "w": S.NodeSpec(node_id="w", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=3.0, outputs=("bad_ts",)),
            "bad_ts": S.NodeSpec(node_id="bad_ts", kind=S.NODE_POSE, pose_index=1, blend_frames=4),
        },
    )
    # Anchor is immobile (mobility=0.0), partner is mobile (mobility=1.0) -> bound complex must stay stationary!
    cfg = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=rad, hydro_radius=2.0, mobility=0.0, brain=brain,
                         beads_per_pose=(es_beads, bad_ts_beads)),
            _sphere_cast("DNA", count=1, radius=rad, hydro_radius=1.5, mobility=1.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock},
        frames=10,
        ns_per_frame=0.5,
        seed=4,
    )
    sim = E.Simulation(cfg)
    _place_two_agents(sim, (0, 0, 0), (1, 0, 0, 0), (0, 0, 2.0), (1, 0, 0, 0))
    sim.step()
    assert sim.anchor_of[1] == 0
    pos_after_bind = sim.pos[1].copy()
    for _ in range(5):
        sim.step()
    # Min mobility = 0.0 -> bound partner stays locked at anchor!
    assert np.allclose(sim.pos[1], pos_after_bind, atol=1e-9)
    # Transition into bad_ts MUST be blocked with SETTLE_BLOCKED, keeping anchor in ES!
    assert sim.node_id[0] == "es"
    assert any(e.kind == "SETTLE_BLOCKED" and e.node_id == "bad_ts" for e in sim.events)


# ===========================================================================
# 10. React (Split 1->2, Swap 1->1, Swap 2->1) & Release Hysteresis
# ===========================================================================
@pytest.mark.unit
def test_react_split_1_to_2_cleavage_conservation_and_independent_diffusion():
    """EcoRV-style S -> P1 + P2 cleavage preserves mass and releases two independent fragments."""
    dock = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="DNA",
        rel_pos_nm=(0.0, 0.0, 3.0),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5),
        patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.6,
        capture_rotation_deg=45.0,
    )
    react_split = S.ReactSpec(
        mode=S.REACT_SPLIT,
        input_types=(1,),
        output_types=(2, 3),
        output_rel_pos_nm=((-1.5, 0.0, 3.0), (1.5, 0.0, 3.0)),
        output_rel_quat_wxyz=((1.0, 0.0, 0.0, 0.0), (1.0, 0.0, 0.0, 0.0)),
    )
    brain = S.BrainSpec(
        name="EcoRV",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0, outputs=("w_cat",)),
            "w_cat": S.NodeSpec(node_id="w_cat", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=3.0, outputs=("cleave",)),
            "cleave": S.NodeSpec(node_id="cleave", kind=S.NODE_REACT, react=react_split, outputs=("ep",)),
            "ep": S.NodeSpec(node_id="ep", kind=S.NODE_POSE, pose_index=0, outputs=("w_rel",)),
            "w_rel": S.NodeSpec(node_id="w_rel", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=3.0, outputs=("release",)),
            "release": S.NodeSpec(node_id="release", kind=S.NODE_RELEASE, release_all=True, outputs=("bt",)),
            "bt": S.NodeSpec(node_id="bt", kind=S.NODE_BACK_TO, target_node_id="free"),
        },
    )
    cfg = S.SimConfig(
        cast=(
            _sphere_cast("EcoRV", count=1, radius=1.2, hydro_radius=2.5, mobility=0.0, brain=brain),
            _sphere_cast("DNA", count=1, radius=1.0, hydro_radius=2.0, mobility=1.0),
            _sphere_cast("P1", count=0, max_instances=2, radius=0.7, hydro_radius=1.2, mobility=1.0),
            _sphere_cast("P2", count=0, max_instances=2, radius=0.7, hydro_radius=1.2, mobility=1.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock},
        frames=25,
        ns_per_frame=0.5,
        seed=8,
    )
    sim = E.Simulation(cfg)
    _place_two_agents(sim, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.0), (1, 0, 0, 0))
    snaps = [sim._snapshot()]
    for _ in range(24):
        sim.step()
        snaps.append(sim._snapshot())
    res = sim._pack_result(snaps, list(sim.events), 0, True)

    # Check exact REACT event
    react_evs = [e for e in res.events if e.kind == "REACT"]
    assert len(react_evs) == 1
    assert react_evs[0].consumed_agents == (1,)
    assert len(react_evs[0].created_agents) == 2
    p1_idx, p2_idx = react_evs[0].created_agents
    assert res.agent_types[p1_idx] == 2 and res.agent_types[p2_idx] == 3

    # Check exact mass conservation on EVERY frame: active_DNA + (active_P1 + active_P2)/2 == 1
    dna_mask = res.agent_types == 1
    p1_mask = res.agent_types == 2
    p2_mask = res.agent_types == 3
    for f in range(res.active.shape[0]):
        n_dna = int(res.active[f, dna_mask].sum())
        n_p1 = int(res.active[f, p1_mask].sum())
        n_p2 = int(res.active[f, p2_mask].sum())
        assert n_p1 == n_p2
        assert n_dna + n_p1 == 1

    # While in EP (frames 4..6), P1 and P2 stay attached to EcoRV at exact relative positions
    f_ep = react_evs[0].frame + 1
    assert res.partner_of[f_ep, p1_idx] == 0
    assert res.partner_of[f_ep, p2_idx] == 0
    assert np.allclose(res.position_nm[f_ep, p1_idx], [-1.5, 0.0, 3.0], atol=1e-6)
    assert np.allclose(res.position_nm[f_ep, p2_idx], [1.5, 0.0, 3.0], atol=1e-6)

    # After release, both P1 and P2 diffuse independently!
    rel_evs = [e for e in res.events if e.kind == "RELEASE"]
    assert len(rel_evs) == 2
    assert res.partner_of[-1, p1_idx] == -1
    assert res.partner_of[-1, p2_idx] == -1
    disp_p1 = float(np.linalg.norm(res.position_nm[-1, p1_idx] - res.position_nm[f_ep, p1_idx]))
    disp_p2 = float(np.linalg.norm(res.position_nm[-1, p2_idx] - res.position_nm[f_ep, p2_idx]))
    assert disp_p1 > 0.2 and disp_p2 > 0.2


@pytest.mark.unit
def test_react_swap_1_to_1_and_2_to_1_synthesis_and_pool_exhaustion():
    """Verify 1->1 Swap (GTP->GDP), 2->1 Synthesis (A+B->C), and pool exhaustion safety."""
    # --- Part A: 1->1 Swap (GTP -> GDP) + pool exhaustion on 2nd substrate ---
    dock_gtp = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="GTP",
        rel_pos_nm=(0.0, 0.0, 2.5),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.25),
        patch_partner_nm=(0.0, 0.0, -1.25),
        capture_offset_nm=0.6,
        capture_rotation_deg=180.0,
    )
    swap_1_1 = S.ReactSpec(
        mode=S.REACT_SWAP,
        input_types=(1,),
        output_types=(2,),
        output_rel_pos_nm=((0.0, 0.0, 2.5),),
        output_rel_quat_wxyz=((1.0, 0.0, 0.0, 0.0),),
    )
    brain_swap = S.BrainSpec(
        name="GTPase",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0, outputs=("w",)),
            "w": S.NodeSpec(node_id="w", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=2.0, outputs=("react",)),
            "react": S.NodeSpec(node_id="react", kind=S.NODE_REACT, react=swap_1_1, outputs=("rel",)),
            "rel": S.NodeSpec(node_id="rel", kind=S.NODE_RELEASE, outputs=("bt",)),
            "bt": S.NodeSpec(node_id="bt", kind=S.NODE_BACK_TO, target_node_id="free"),
        },
    )
    # Only 1 pre-allocated GDP slot for 2 GTPs -> 1st converts cleanly, 2nd triggers warning & preserves mass!
    cfg_swap = S.SimConfig(
        cast=(
            _sphere_cast("G", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0, brain=brain_swap),
            _sphere_cast("GTP", count=2, radius=0.8, hydro_radius=1.0, mobility=0.0),
            _sphere_cast("GDP", count=0, max_instances=1, radius=0.8, hydro_radius=1.0, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock_gtp},
        frames=10,
        ns_per_frame=0.5,
        seed=2,
    )
    sim = E.Simulation(cfg_swap)
    sim.pos[0] = np.array([0.0, 0.0, 0.0])
    sim.q[0] = np.array([1.0, 0.0, 0.0, 0.0])
    sim.pos[1] = np.array([0.0, 0.0, 2.5])  # GTP #1 right at site
    sim.q[1] = np.array([1.0, 0.0, 0.0, 0.0])
    sim.pos[2] = np.array([10.0, 0.0, 0.0])  # GTP #2 away initially
    sim.q[2] = np.array([1.0, 0.0, 0.0, 0.0])
    for k in range(3):
        sim._world_cache[k] = None
        sim.grid.insert(k, sim.pos[k])

    for _ in range(4):
        sim.step()
    assert not sim.active[1] and sim.active[3]  # GTP #1 -> GDP #1!
    assert int(sim.active[[1, 2, 3]].sum()) == 2

    # Move GDP #1 away and put GTP #2 at site -> pool exhausted, mass STILL conserved!
    sim.pos[3] = np.array([-10.0, 0.0, 0.0])
    sim.pos[2] = np.array([0.0, 0.0, 2.5])
    sim.q[2] = np.array([1.0, 0.0, 0.0, 0.0])
    for k in (2, 3):
        sim._world_cache[k] = None
        sim.grid.insert(k, sim.pos[k])
    for _ in range(4):
        sim.step()
    assert sim.active[2]  # NOT destroyed when pool exhausted!
    assert any("exhausted" in w.lower() for w in sim.warnings)

    # --- Part B: 2->1 Synthesis (A + B -> C) ---
    dock_a = S.DockSpec(
        pose_uid="ea", anchor_type=0, partner_type=1, partner_slot="A",
        rel_pos_nm=(-2.5, 0.0, 0.0), rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(-1.25, 0.0, 0.0), patch_partner_nm=(1.25, 0.0, 0.0),
        capture_offset_nm=0.6, capture_rotation_deg=180.0,
    )
    dock_b = S.DockSpec(
        pose_uid="eab", anchor_type=0, partner_type=2, partner_slot="B",
        rel_pos_nm=(2.5, 0.0, 0.0), rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(1.25, 0.0, 0.0), patch_partner_nm=(-1.25, 0.0, 0.0),
        capture_offset_nm=0.6, capture_rotation_deg=180.0,
    )
    synth = S.ReactSpec(
        mode=S.REACT_SWAP,
        input_types=(1, 2),
        output_types=(3,),
        output_rel_pos_nm=((0.0, 0.0, 2.5),),
        output_rel_quat_wxyz=((1.0, 0.0, 0.0, 0.0),),
    )
    brain_syn = S.BrainSpec(
        name="Synth",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("pa",)),
            "pa": S.NodeSpec(node_id="pa", kind=S.NODE_PROXIMITY, dock_id="da", outputs=("ba", "")),
            "ba": S.NodeSpec(node_id="ba", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("ea",)),
            "ea": S.NodeSpec(node_id="ea", kind=S.NODE_POSE, pose_index=0, outputs=("pb",)),
            "pb": S.NodeSpec(node_id="pb", kind=S.NODE_PROXIMITY, dock_id="db", outputs=("bb", "")),
            "bb": S.NodeSpec(node_id="bb", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("eab",)),
            "eab": S.NodeSpec(node_id="eab", kind=S.NODE_POSE, pose_index=0, outputs=("w",)),
            "w": S.NodeSpec(node_id="w", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=2.0, outputs=("rx",)),
            "rx": S.NodeSpec(node_id="rx", kind=S.NODE_REACT, react=synth, outputs=("rel",)),
            "rel": S.NodeSpec(node_id="rel", kind=S.NODE_RELEASE, outputs=("done",)),
            "done": S.NodeSpec(node_id="done", kind=S.NODE_POSE, pose_index=0),
        },
    )
    cfg_syn = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0, brain=brain_syn),
            _sphere_cast("A", count=1, radius=0.8, hydro_radius=1.0, mobility=0.0),
            _sphere_cast("B", count=1, radius=0.8, hydro_radius=1.0, mobility=0.0),
            _sphere_cast("C", count=0, max_instances=1, radius=0.9, hydro_radius=1.2, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"da": dock_a, "db": dock_b},
        frames=10,
        ns_per_frame=0.5,
        seed=5,
    )
    sim_syn = E.Simulation(cfg_syn)
    sim_syn.pos[0] = np.array([0.0, 0.0, 0.0])
    sim_syn.q[0] = np.array([1.0, 0.0, 0.0, 0.0])
    sim_syn.pos[1] = np.array([-2.5, 0.0, 0.0])
    sim_syn.q[1] = np.array([1.0, 0.0, 0.0, 0.0])
    sim_syn.pos[2] = np.array([2.5, 0.0, 0.0])
    sim_syn.q[2] = np.array([1.0, 0.0, 0.0, 0.0])
    for k in range(3):
        sim_syn._world_cache[k] = None
        sim_syn.grid.insert(k, sim_syn.pos[k])

    for _ in range(6):
        sim_syn.step()
    assert not sim_syn.active[1] and not sim_syn.active[2] and sim_syn.active[3]
    rx_evs = [e for e in sim_syn.events if e.kind == "REACT"]
    assert len(rx_evs) == 1
    assert rx_evs[0].consumed_agents == (1, 2)
    assert rx_evs[0].created_agents == (3,)


@pytest.mark.unit
def test_release_prevents_instant_rebind_until_past_hysteresis_and_no_spurious_near_miss():
    dock = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="S",
        rel_pos_nm=(0.0, 0.0, 3.0),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5),
        patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.55,
        capture_rotation_deg=45.0,
    )
    brain = S.BrainSpec(
        name="E",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0, outputs=("w",)),
            "w": S.NodeSpec(node_id="w", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=2.0, outputs=("rel",)),
            "rel": S.NodeSpec(node_id="rel", kind=S.NODE_RELEASE, outputs=("bt",)),
            "bt": S.NodeSpec(node_id="bt", kind=S.NODE_BACK_TO, target_node_id="free"),
        },
    )
    cfg = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=1.2, hydro_radius=2.0, mobility=0.0, brain=brain),
            _sphere_cast("S", count=1, radius=1.2, hydro_radius=2.0, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock},
        frames=12,
        ns_per_frame=0.5,
        seed=1,
    )
    sim = E.Simulation(cfg)
    _place_two_agents(sim, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.0), (1, 0, 0, 0))
    sim.step()  # frame 1: binds
    sim.step()  # frame 2
    sim.step()  # frame 3: releases -> back to free, partner still at (0, 0, 3.0)!
    assert sim.anchor_of[1] == -1
    assert sim.node_id[0] == "free"

    # Stay at exact dock for 2 more frames -> MUST NOT instantly re-bind!
    sim.step()
    sim.step()
    assert sim.anchor_of[1] == -1
    assert sum(1 for e in sim.events if e.kind == "BIND") == 1

    # Move partner past hysteresis shell (1.35 * 0.55 = 0.7425 -> offset 1.2) -> re-arms WITHOUT spurious NEAR_MISS!
    _place_two_agents(sim, (0, 0, 0), (1, 0, 0, 0), (0, 0, 4.2), (1, 0, 0, 0))
    sim.step()
    assert not any(e.kind == "NEAR_MISS" for e in sim.events)

    # Return to dock -> NOW cleanly binds a second time!
    _place_two_agents(sim, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.0), (1, 0, 0, 0))
    sim.step()
    assert sim.anchor_of[1] == 0
    assert sum(1 for e in sim.events if e.kind == "BIND") == 2


# ===========================================================================
# 11. Skip Idle Wait
# ===========================================================================
@pytest.mark.unit
def test_skip_idle_wait_finds_encounter_and_handles_no_encounter():
    dock = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="S",
        rel_pos_nm=(0.0, 0.0, 2.5),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.25),
        patch_partner_nm=(0.0, 0.0, -1.25),
        capture_offset_nm=1.0,
        capture_rotation_deg=180.0,
    )
    brain = S.BrainSpec(
        name="E",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",),
                               pose_uid="free", color_uid="idle", color_frames=12),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0,
                             pose_uid="es", color_uid="active", color_frames=8),
        },
    )
    # 1. Encounter happens cleanly after idle diffusion -> skipped_frames > 0 & lead-in preserved!
    cfg_hit = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=1.0, hydro_radius=1.5, mobility=1.5, brain=brain),
            _sphere_cast("S", count=1, radius=1.0, hydro_radius=1.5, mobility=1.5),
        ),
        box=S.BoxSpec(size_nm=(16.0, 16.0, 16.0), wall_mode=S.WALL_BOUNCE),
        docks={"d": dock},
        frames=30,
        ns_per_frame=1.0,
        seed=23,
        skip_idle_wait=True,
        max_skip_frames=2000,
        skip_lead_fraction=0.30,
    )
    res_hit = E.Simulation(cfg_hit).run()
    assert res_hit.encounter_found is True
    assert res_hit.position_nm.shape == (30, 2, 3)
    hit_evs = [e for e in res_hit.events if e.kind == "BIND"]
    assert len(hit_evs) >= 1
    first_f = min(e.frame for e in hit_evs)
    # If skipped_frames > 0, first BIND event must sit right at lead_frames = round(30 * 0.30) = 9
    if res_hit.skipped_frames > 0:
        assert first_f == 9
    # The starting color survives the trim, and the fade remains aligned
    # with the visible pose event, even though both nodes use pose index 0.
    entered = next(e.frame for e in res_hit.events if e.kind == "POSE" and e.node_id == "es")
    assert res_hit.color_changes[0] == [
        S.ColorChange(-res_hit.skipped_frames, "free", "idle", 0),
        S.ColorChange(entered, "es", "active", 8),
    ]

    # 2. Impossible encounter (mobility = 0.0 in spacious box) -> preserves Frame 0 walk, encounter_found=False
    cfg_miss = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=1.0, hydro_radius=1.5, mobility=0.0, brain=brain),
            _sphere_cast("S", count=1, radius=1.0, hydro_radius=1.5, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(40.0, 40.0, 40.0)),
        docks={"d": dock},
        frames=15,
        ns_per_frame=0.5,
        seed=99,
        skip_idle_wait=True,
        max_skip_frames=20,
    )
    res_miss = E.Simulation(cfg_miss).run()
    assert res_miss.encounter_found is False
    assert res_miss.skipped_frames == 0
    assert res_miss.position_nm.shape == (15, 2, 3)
    assert res_miss.color_changes == {0: [S.ColorChange(0, "free", "idle", 0)]}


# ===========================================================================
# 12. Diagnostics Helpers: estimate_wait & probe_settle_feasibility
# ===========================================================================
@pytest.mark.unit
def test_estimate_wait_and_probe_settle_feasibility():
    dock_clean = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="S",
        rel_pos_nm=(0.0, 0.0, 2.5),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.25),
        patch_partner_nm=(0.0, 0.0, -1.25),
        capture_offset_nm=1.2,
        capture_rotation_deg=120.0,
        baseline_overlap_nm=0.0,
    )
    brain_clean = S.BrainSpec(
        name="E",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="clean", outputs=("bind", "")),
            "bind": S.NodeSpec(
                node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_AUTO,
                max_settle_nm=4.0, max_settle_deg=130.0, outputs=("es",)
            ),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0),
        },
    )
    cfg = S.SimConfig(
        cast=(
            _sphere_cast("E", count=2, radius=1.0, hydro_radius=1.5, mobility=2.0, brain=brain_clean),
            _sphere_cast("S", count=4, radius=1.0, hydro_radius=1.5, mobility=2.0),
        ),
        box=S.BoxSpec(size_nm=(12.0, 12.0, 12.0)),
        docks={"clean": dock_clean},
        frames=40,
        ns_per_frame=1.0,
        seed=7,
    )

    est = E.estimate_wait(cfg, trials=6, max_frames=300)
    assert est["trials"] == 6
    assert est["hit_fraction"] > 0.5
    assert est["median_wait_frames"] is not None and est["median_wait_frames"] > 0
    assert est["median_wait_ns"] == pytest.approx(est["median_wait_frames"] * cfg.ns_per_frame)

    # Probe clean dock feasibility -> near 1.0!
    feas_clean = E.probe_settle_feasibility(cfg, "clean", samples=60)
    assert feas_clean > 0.90

    # Probe impossible clashing jaw dock -> 0.0!
    open_b = np.array([[0.0, 0.0, 0.0], [2.5, 0.0, 2.5]], dtype=np.float64)
    clash_b = np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 2.5]], dtype=np.float64)
    brain_bad = S.BrainSpec(
        name="E_bad",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="bad", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_AUTO, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=1),
        },
    )
    cfg_bad = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=1.0, hydro_radius=2.0, brain=brain_bad,
                         beads_per_pose=(open_b, clash_b)),
            _sphere_cast("S", count=1, radius=1.0, hydro_radius=1.5),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"bad": dock_clean},
        frames=10,
        seed=7,
    )
    feas_bad = E.probe_settle_feasibility(cfg_bad, "bad", samples=40)
    assert feas_bad == 0.0

    with pytest.raises(KeyError):
        E.probe_settle_feasibility(cfg_bad, "nonexistent", samples=10)


# ===========================================================================
# 13. Additional Physics, Periodic Docking, Symmetry Continuity & Fairness
# ===========================================================================
@pytest.mark.unit
def test_complex_rigid_body_msd_uses_combined_volume_radius():
    """Bound dimer diffuses with combined sphere radius R_c = (R1^3 + R2^3)^(1/3)."""
    r1 = 1.5
    r2 = 1.5
    r_complex = (r1 ** 3 + r2 ** 3) ** (1.0 / 3.0)
    ns_per_frame = 0.5
    frames = 31  # 30 intervals -> 15 ns
    t_total = (frames - 1) * ns_per_frame
    expected_msd = 6.0 * (E.TRANSLATION / r_complex) * t_total

    dock = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="B",
        rel_pos_nm=(0.0, 0.0, 2.0),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.0),
        patch_partner_nm=(0.0, 0.0, -1.0),
        capture_offset_nm=0.6,
        capture_rotation_deg=180.0,
    )
    brain = S.BrainSpec(
        name="A",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0),
        },
    )
    disps = []
    for seed in range(1, 121):
        cfg = S.SimConfig(
            cast=(
                _sphere_cast("A", count=1, radius=0.4, hydro_radius=r1, mobility=1.0, brain=brain),
                _sphere_cast("B", count=1, radius=0.4, hydro_radius=r2, mobility=1.0),
            ),
            box=S.BoxSpec(size_nm=(300.0, 300.0, 300.0)),
            docks={"d": dock},
            frames=frames + 1,
            ns_per_frame=ns_per_frame,
            seed=seed,
        )
        sim = E.Simulation(cfg)
        _place_two_agents(sim, (0, 0, 0), (1, 0, 0, 0), (0, 0, 2.0), (1, 0, 0, 0))
        sim.step()  # bind immediately on frame 1
        assert sim.anchor_of[1] == 0
        bound_dist = float(np.linalg.norm(sim.pos[1] - sim.pos[0]))
        com0 = 0.5 * (sim.pos[0] + sim.pos[1])
        for _ in range(frames - 1):
            sim.step()
        com1 = 0.5 * (sim.pos[0] + sim.pos[1])
        # Rigid body distance preserved exactly across all subsequent diffusing steps!
        assert float(np.linalg.norm(sim.pos[1] - sim.pos[0])) == pytest.approx(bound_dist, abs=1e-9)
        disps.append(com1 - com0)

    measured_msd = float(np.mean(np.sum(np.array(disps) ** 2, axis=1)))
    assert abs(measured_msd - expected_msd) / expected_msd < 0.20


@pytest.mark.unit
def test_two_fold_symmetry_settles_gently_and_preserves_flip_through_complex_poses():
    """Flipped 2-fold partner settles gently (no 180-deg spin) and stays flipped in TS pose."""
    dock = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="DNA",
        rel_pos_nm=(0.0, 0.0, 3.0),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5),
        patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.6,
        capture_rotation_deg=45.0,
        two_fold_symmetry=True,
    )
    brain = S.BrainSpec(
        name="EcoRV",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_FRAMES, settle_frames=4, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0, outputs=("w",)),
            "w": S.NodeSpec(node_id="w", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=2.0, outputs=("ts",)),
            "ts": S.NodeSpec(
                node_id="ts", kind=S.NODE_POSE, pose_index=0, blend_frames=2,
                complex_partners=((1, (0.0, 0.0, 2.8), (1.0, 0.0, 0.0, 0.0)),),
            ),
        },
    )
    cfg = S.SimConfig(
        cast=(
            _sphere_cast("EcoRV", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0, brain=brain),
            _sphere_cast("DNA", count=1, radius=1.0, hydro_radius=1.5, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock},
        frames=15,
        ns_per_frame=0.5,
        seed=1,
    )
    sim = E.Simulation(cfg)
    # Place DNA rotated 165 deg around Z (only 15 deg from the 180-deg symmetric dock!)
    q_165 = E.qaxis_angle(np.array([0.0, 0.0, 1.0]), math.radians(165.0))
    q_180 = E.qaxis_angle(np.array([0.0, 0.0, 1.0]), math.pi)
    _place_two_agents(sim, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.0), tuple(q_165))

    max_step_deg = 0.0
    prev_q = sim.q[1].copy()
    for _ in range(12):
        sim.step()
        step_deg = math.degrees(E.qangle_rad(prev_q, sim.q[1]))
        max_step_deg = max(max_step_deg, step_deg)
        prev_q = sim.q[1].copy()

    # Must NEVER violently spin 180 deg; lands at 180-deg flipped orientation and moves to z=2.8 in TS!
    assert max_step_deg < 20.0
    assert math.degrees(E.qangle_rad(sim.q[1], q_180)) < 1e-3
    assert np.allclose(sim.pos[1], [0.0, 0.0, 2.8], atol=1e-6)


@pytest.mark.unit
def test_wall_wrap_periodic_boundary_docking_and_settle():
    """Anchor and partner separated across a periodic WALL_WRAP boundary dock cleanly."""
    dock = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="S",
        rel_pos_nm=(0.0, 0.0, 3.0),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5),
        patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.55,
        capture_rotation_deg=45.0,
    )
    brain = S.BrainSpec(
        name="E",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_FRAMES, settle_frames=3, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0),
        },
    )
    cfg = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0, brain=brain),
            _sphere_cast("S", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(20.0, 20.0, 20.0), wall_mode=S.WALL_WRAP),
        docks={"d": dock},
        frames=8,
        ns_per_frame=0.5,
        seed=1,
    )
    sim = E.Simulation(cfg)
    # Anchor at z = +8.5, partner at z = -8.4 -> across Lz=20 wrap, partner is at z = +11.6 (rel z = +3.1, offset = 0.1 nm!)
    _place_two_agents(sim, (0, 0, 8.5), (1, 0, 0, 0), (0, 0, -8.4), (1, 0, 0, 0))
    for _ in range(5):
        sim.step()
    assert sim.anchor_of[1] == 0
    assert sim.node_id[0] == "es"
    assert np.allclose(sim.pos[1] - sim.pos[0], [0.0, 0.0, 3.0], atol=1e-6)


@pytest.mark.unit
def test_settle_auto_speed_cap_and_worst_case_rmsd_gate():
    """Owner veto gate: worst-case capture settles <= 1.5 free RMS steps/frame and < 0.1 nm RMSD."""
    dock = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="S",
        rel_pos_nm=(0.0, 0.0, 3.0),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5),
        patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.55,
        capture_rotation_deg=45.0,
    )
    brain = S.BrainSpec(
        name="E",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(
                node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_AUTO,
                max_settle_nm=1.5, max_settle_deg=65.0, outputs=("es",)
            ),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0),
        },
    )
    r_e, r_s, dt_f = 2.5, 2.0, 0.5
    cfg = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=1.0, hydro_radius=r_e, mobility=0.0, brain=brain),
            _sphere_cast("S", count=1, radius=1.0, hydro_radius=r_s, mobility=1.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock},
        frames=20,
        ns_per_frame=dt_f,
        seed=5,
    )
    sim = E.Simulation(cfg)
    # Start right near worst accepted capture boundary (offset=0.50 nm, twist=42 deg)
    q_42 = E.qaxis_angle(np.array([0.0, 0.0, 1.0]), math.radians(42.0))
    _place_two_agents(sim, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.50), tuple(q_42))
    # Freeze free diffusion step on frame 0 by triggering bind on first substep, then record per-frame steps
    positions = [sim.pos[1].copy()]
    for _ in range(15):
        sim.step()
        positions.append(sim.pos[1].copy())
    assert sim.anchor_of[1] == 0
    assert sim.node_id[0] == "es"
    # Final residual error << 0.1 nm
    final_err = float(np.linalg.norm(sim.pos[1] - np.array([0.0, 0.0, 3.0])))
    assert final_err < 0.01
    # Per-frame settle steps must not exceed 1.5 free RMS steps/frame
    free_rms = math.sqrt(6.0 * (E.TRANSLATION / r_s) * dt_f)
    frame_steps = [float(np.linalg.norm(positions[k + 1] - positions[k])) for k in range(len(positions) - 1)]
    assert max(frame_steps) <= 1.5 * free_rms + 1e-6


@pytest.mark.unit
def test_equal_fixed_waits_have_no_rule_index_tie_bias():
    """Two identical WAIT_FIXED edges break ties ~50/50 without rule-index bias."""
    brain = S.BrainSpec(
        name="Tie",
        start_node_id="p0",
        nodes={
            "p0": S.NodeSpec(node_id="p0", kind=S.NODE_POSE, pose_index=0, outputs=("wa", "wb")),
            "wa": S.NodeSpec(node_id="wa", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=2.0, outputs=("pa",)),
            "wb": S.NodeSpec(node_id="wb", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=2.0, outputs=("pb",)),
            "pa": S.NodeSpec(node_id="pa", kind=S.NODE_POSE, pose_index=1, blend_frames=0),
            "pb": S.NodeSpec(node_id="pb", kind=S.NODE_POSE, pose_index=2, blend_frames=0),
        },
    )
    cfg = S.SimConfig(
        cast=(_sphere_cast("T", count=200, radius=0.1, hydro_radius=1.0, mobility=0.0, brain=brain, poses=3),),
        box=S.BoxSpec(size_nm=(80.0, 80.0, 80.0)),
        frames=5,
        ns_per_frame=1.0,
        seed=19,
    )
    res = E.Simulation(cfg).run()
    wins_a = int(np.sum(res.pose_index[-1] == 1))
    wins_b = int(np.sum(res.pose_index[-1] == 2))
    assert wins_a + wins_b == 200
    assert 70 <= wins_a <= 130, f"Tie-break bias detected: {wins_a} vs {wins_b}"


# ===========================================================================
# 14. Red-Team P0 / P1 / P2 Regression Tests (Fixes 1–10)
# ===========================================================================
@pytest.mark.unit
def test_react_split_live_transform_and_pose_continuity():
    """Fix 1: REACT_SPLIT composes substrate-relative offsets with live held substrate & preserves pose."""
    # --- Part A: SETTLE_HOLD (0.45 nm off, 30 deg twisted) + non-zero substrate pose ---
    dock = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="DNA",
        rel_pos_nm=(0.0, 0.0, 3.0),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5),
        patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.60,
        capture_rotation_deg=45.0,
    )
    sub_rel_p1 = (-1.2, 0.2, 0.0)
    sub_rel_p2 = (1.2, -0.2, 0.0)
    sub_q_p1 = tuple(E.qaxis_angle(np.array([0.0, 1.0, 0.0]), math.radians(10.0)))
    sub_q_p2 = tuple(E.qaxis_angle(np.array([0.0, 1.0, 0.0]), math.radians(-10.0)))

    # Intentionally bogus precomputed EP destination transforms to verify they are NOT used!
    react_split = S.ReactSpec(
        mode=S.REACT_SPLIT,
        input_types=(1,),
        output_types=(2, 3),
        output_rel_pos_nm=((9.0, 9.0, 9.0), (-9.0, -9.0, -9.0)),
        output_rel_quat_wxyz=((1.0, 0.0, 0.0, 0.0), (1.0, 0.0, 0.0, 0.0)),
        output_sub_rel_pos_nm=(sub_rel_p1, sub_rel_p2),
        output_sub_rel_quat_wxyz=(sub_q_p1, sub_q_p2),
    )
    brain = S.BrainSpec(
        name="EcoRV",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0, outputs=("w",)),
            "w": S.NodeSpec(node_id="w", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=2.0, outputs=("rx",)),
            "rx": S.NodeSpec(node_id="rx", kind=S.NODE_REACT, react=react_split, outputs=("ep",)),
            "ep": S.NodeSpec(node_id="ep", kind=S.NODE_POSE, pose_index=0),
        },
    )
    # Substrate & products share 2 poses; substrate starts in pose 1!
    sub_brain = S.BrainSpec(
        name="DNA_b",
        start_node_id="bent",
        nodes={"bent": S.NodeSpec(node_id="bent", kind=S.NODE_POSE, pose_index=1,
                                  pose_uid="bent", color_uid="original")},
    )
    two_poses = (np.zeros((1, 3), dtype=np.float64), np.array([[0.1, 0.0, 0.0]], dtype=np.float64))
    cfg = S.SimConfig(
        cast=(
            _sphere_cast("EcoRV", count=1, radius=1.0, hydro_radius=2.5, mobility=0.0, brain=brain),
            S.CastSpec(
                name="DNA", puppet_id="p_DNA", count=1, max_instances=1,
                pose_uids=("straight", "bent"), beads_per_pose=two_poses,
                bead_radius_nm=0.8, hydro_radius_nm=2.0, mobility=0.0, brain=sub_brain,
            ),
            S.CastSpec(
                name="P1", puppet_id="p_P1", count=0, max_instances=1,
                pose_uids=("straight", "bent"), beads_per_pose=two_poses,
                bead_radius_nm=0.5, hydro_radius_nm=1.2, mobility=0.0, is_derived_product=True,
            ),
            S.CastSpec(
                name="P2", puppet_id="p_P2", count=0, max_instances=1,
                pose_uids=("straight", "bent"), beads_per_pose=two_poses,
                bead_radius_nm=0.5, hydro_radius_nm=1.2, mobility=0.0, is_derived_product=True,
            ),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock},
        frames=8,
        ns_per_frame=0.5,
        seed=3,
    )
    sim = E.Simulation(cfg)
    # Place anchor rotated slightly and substrate held 0.45 nm off & 30 deg twisted!
    q_a = E.qaxis_angle(np.array([0.0, 1.0, 0.0]), math.radians(20.0))
    pos_a = np.array([1.0, -0.5, 0.25], dtype=np.float64)
    q_twist = E.qaxis_angle(np.array([0.0, 0.0, 1.0]), math.radians(30.0))
    rel_pos_hold = np.array([0.0, 0.0, 3.45], dtype=np.float64)
    pos_sub = pos_a + E.qrot(q_a, rel_pos_hold)
    q_sub = E.qnorm(E.qmul(q_a, q_twist))
    _place_two_agents(sim, tuple(pos_a), tuple(q_a), tuple(pos_sub), tuple(q_sub))

    for _ in range(4):
        sim.step()
    rx_evs = [e for e in sim.events if e.kind == "REACT"]
    assert len(rx_evs) == 1
    p1_idx, p2_idx = rx_evs[0].created_agents

    # Exact continuity (< 1e-6 nm) relative to the live held substrate!
    exp_p1_pos = pos_sub + E.qrot(q_sub, np.array(sub_rel_p1))
    exp_p2_pos = pos_sub + E.qrot(q_sub, np.array(sub_rel_p2))
    exp_p1_q = E.qnorm(E.qmul(q_sub, np.array(sub_q_p1)))
    exp_p2_q = E.qnorm(E.qmul(q_sub, np.array(sub_q_p2)))
    assert float(np.linalg.norm(sim.pos[p1_idx] - exp_p1_pos)) < 1e-6
    assert float(np.linalg.norm(sim.pos[p2_idx] - exp_p2_pos)) < 1e-6
    assert math.degrees(E.qangle_rad(sim.q[p1_idx], exp_p1_q)) < 1e-4
    assert math.degrees(E.qangle_rad(sim.q[p2_idx], exp_p2_q)) < 1e-4
    # Conformation / pose continuity preserved (pose 1, NOT reset to 0!)
    assert int(sim.pose_index[p1_idx]) == 1
    assert int(sim.pose_index[p2_idx]) == 1
    assert sim.color_changes[p1_idx] == sim.color_changes[p2_idx] == [
        S.ColorChange(0, "bent", "original", 0)]
    assert sim.color_changes[p1_idx] is not sim.color_changes[p2_idx]

    # --- Part B: Flipped 2-fold capture -> P1 and P2 swap with < 1e-6 nm discontinuity ---
    dock_2f = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="DNA",
        rel_pos_nm=(0.0, 0.0, 3.0),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5),
        patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.60,
        capture_rotation_deg=45.0,
        two_fold_symmetry=True,
    )
    brain_2f = S.BrainSpec(
        name="EcoRV_2f",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_FRAMES, settle_frames=2, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0, outputs=("w",)),
            "w": S.NodeSpec(node_id="w", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=2.0, outputs=("rx",)),
            "rx": S.NodeSpec(node_id="rx", kind=S.NODE_REACT, react=react_split, outputs=("ep",)),
            "ep": S.NodeSpec(node_id="ep", kind=S.NODE_POSE, pose_index=0),
        },
    )
    cfg_2f = S.SimConfig(
        cast=(
            _sphere_cast("EcoRV", count=1, radius=1.0, hydro_radius=2.5, mobility=0.0, brain=brain_2f),
            _sphere_cast("DNA", count=1, radius=0.8, hydro_radius=2.0, mobility=0.0),
            _sphere_cast("P1", count=0, max_instances=1, radius=0.5, hydro_radius=1.2, mobility=0.0),
            _sphere_cast("P2", count=0, max_instances=1, radius=0.5, hydro_radius=1.2, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock_2f},
        frames=10,
        ns_per_frame=0.5,
        seed=5,
    )
    sim_2f = E.Simulation(cfg_2f)
    q_180z = E.qaxis_angle(np.array([0.0, 0.0, 1.0]), math.pi)
    _place_two_agents(sim_2f, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.0), tuple(q_180z))
    for _ in range(7):
        sim_2f.step()
    rx_2f = [e for e in sim_2f.events if e.kind == "REACT"]
    assert len(rx_2f) == 1
    p1_2f, p2_2f = rx_2f[0].created_agents
    # Under 180 deg Z flip, (-1.2, 0.2, 0) maps to (+1.2, -0.2, 0) + (0, 0, 3.0)!
    exp_2f_p1 = np.array([0.0, 0.0, 3.0]) + E.qrot(q_180z, np.array(sub_rel_p1))
    exp_2f_p2 = np.array([0.0, 0.0, 3.0]) + E.qrot(q_180z, np.array(sub_rel_p2))
    assert float(np.linalg.norm(sim_2f.pos[p1_2f] - exp_2f_p1)) < 1e-6
    assert float(np.linalg.norm(sim_2f.pos[p2_2f] - exp_2f_p2)) < 1e-6


@pytest.mark.unit
def test_complex_pose_transition_uses_per_pair_baseline_overlap():
    """Fix 2: ES -> TS -> EP sweeps against max(from_baseline, to_baseline) from complex_pair_baselines_nm."""
    rad = 0.6
    # Partner sits at (0, 0, 2.0), sum of radii = 1.2 nm.
    # ES jaw at x=1.15 -> dist=1.15 -> raw overlap = 0.05 nm
    # TS jaw clamps tighter to x=0.95 -> dist=0.95 -> raw overlap = 0.25 nm!
    # EP jaw opens to x=1.16 -> dist=1.16 -> raw overlap = 0.04 nm
    # BAD_TS jaw clips to x=0.50 -> dist=0.50 -> raw overlap = 0.70 nm (> 0.26!)
    es_beads = np.array([[0.0, 0.0, 0.0], [1.15, 0.0, 2.0]], dtype=np.float64)
    ts_beads = np.array([[0.0, 0.0, 0.0], [0.95, 0.0, 2.0]], dtype=np.float64)
    ep_beads = np.array([[0.0, 0.0, 0.0], [1.16, 0.0, 2.0]], dtype=np.float64)
    bad_ts_beads = np.array([[0.0, 0.0, 0.0], [0.50, 0.0, 2.0]], dtype=np.float64)

    es_pair_mat = np.array([[0.0], [0.05]], dtype=np.float64)
    dock = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="DNA",
        rel_pos_nm=(0.0, 0.0, 2.0),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.0),
        patch_partner_nm=(0.0, 0.0, -1.0),
        capture_offset_nm=0.6,
        capture_rotation_deg=45.0,
        baseline_overlap_nm=0.05,
        baseline_pair_overlap=es_pair_mat,
    )
    brain_ok = S.BrainSpec(
        name="E",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
            "es": S.NodeSpec(
                node_id="es", kind=S.NODE_POSE, pose_index=0,
                complex_pair_baselines_nm=((1, 0.05),), outputs=("w1",),
            ),
            "w1": S.NodeSpec(node_id="w1", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=2.0, outputs=("ts",)),
            "ts": S.NodeSpec(
                node_id="ts", kind=S.NODE_POSE, pose_index=1, blend_frames=3,
                complex_pair_baselines_nm=((1, 0.26),), outputs=("ep",),
            ),
            "ep": S.NodeSpec(
                node_id="ep", kind=S.NODE_POSE, pose_index=2, blend_frames=2,
                complex_pair_baselines_nm=((1, 0.05),),
            ),
        },
    )
    cfg_ok = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=rad, hydro_radius=2.0, mobility=0.0, brain=brain_ok,
                         beads_per_pose=(es_beads, ts_beads, ep_beads)),
            _sphere_cast("DNA", count=1, radius=rad, hydro_radius=1.5, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock},
        frames=15,
        ns_per_frame=0.5,
        seed=1,
    )
    sim_ok = E.Simulation(cfg_ok)
    _place_two_agents(sim_ok, (0, 0, 0), (1, 0, 0, 0), (0, 0, 2.0), (1, 0, 0, 0))
    for _ in range(12):
        sim_ok.step()
    assert sim_ok.node_id[0] == "ep"
    assert not any(e.kind == "SETTLE_BLOCKED" for e in sim_ok.events)

    # Rogue pose exceeding TS's own baseline (0.70 > 0.26) MUST STILL be blocked!
    brain_bad = S.BrainSpec(
        name="E_bad",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0, outputs=("w1",)),
            "w1": S.NodeSpec(node_id="w1", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=2.0, outputs=("bad_ts",)),
            "bad_ts": S.NodeSpec(
                node_id="bad_ts", kind=S.NODE_POSE, pose_index=1, blend_frames=2,
                complex_pair_baselines_nm=((1, 0.26),),
            ),
        },
    )
    cfg_bad = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=rad, hydro_radius=2.0, mobility=0.0, brain=brain_bad,
                         beads_per_pose=(es_beads, bad_ts_beads)),
            _sphere_cast("DNA", count=1, radius=rad, hydro_radius=1.5, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock},
        frames=10,
        ns_per_frame=0.5,
        seed=1,
    )
    sim_bad = E.Simulation(cfg_bad)
    _place_two_agents(sim_bad, (0, 0, 0), (1, 0, 0, 0), (0, 0, 2.0), (1, 0, 0, 0))
    for _ in range(6):
        sim_bad.step()
    assert sim_bad.node_id[0] == "es"
    assert any(e.kind == "SETTLE_BLOCKED" and e.node_id == "bad_ts" for e in sim_bad.events)


@pytest.mark.unit
def test_immediate_pose_children_and_unhandled_chance_fail_rearm():
    """Fix 3: Start->Pose, Bind->ES->immediate child, and Fixed Wait->Chance(0%) unwired Fail rearm."""
    # --- Part A: Start -> Pose -> Pose (immediate children from Start!) ---
    brain_start = S.BrainSpec(
        name="StartImm",
        start_node_id="p0",
        nodes={
            "p0": S.NodeSpec(node_id="p0", kind=S.NODE_POSE, pose_index=0, blend_frames=0, outputs=("p1",)),
            "p1": S.NodeSpec(node_id="p1", kind=S.NODE_POSE, pose_index=1, blend_frames=2, outputs=("p2",)),
            "p2": S.NodeSpec(node_id="p2", kind=S.NODE_POSE, pose_index=2, blend_frames=0),
        },
    )
    cfg_start = S.SimConfig(
        cast=(_sphere_cast("A", count=1, mobility=0.0, brain=brain_start, poses=3),),
        box=S.BoxSpec(size_nm=(20.0, 20.0, 20.0)),
        frames=6,
        ns_per_frame=1.0,
        seed=1,
    )
    res_start = E.Simulation(cfg_start).run()
    assert res_start.node_ids[-1][0] == "p2"
    assert int(res_start.pose_index[-1, 0]) == 2

    # --- Part B: Bind -> ES -> immediate Release (both SETTLE_FRAMES and SETTLE_HOLD) ---
    dock = S.DockSpec(
        pose_uid="es", anchor_type=0, partner_type=1, partner_slot="S",
        rel_pos_nm=(0.0, 0.0, 3.0), rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5), patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.6, capture_rotation_deg=45.0,
    )
    for mode, s_frames in ((S.SETTLE_FRAMES, 3), (S.SETTLE_HOLD, 0)):
        brain_b = S.BrainSpec(
            name="BindImm",
            start_node_id="free",
            nodes={
                "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
                "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
                "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=mode, settle_frames=s_frames, outputs=("es",)),
                "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0, outputs=("rel",)),
                "rel": S.NodeSpec(node_id="rel", kind=S.NODE_RELEASE, outputs=("done",)),
                "done": S.NodeSpec(node_id="done", kind=S.NODE_POSE, pose_index=1, blend_frames=0),
            },
        )
        cfg_b = S.SimConfig(
            cast=(
                _sphere_cast("E", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0, brain=brain_b, poses=2),
                _sphere_cast("S", count=1, radius=1.0, hydro_radius=1.5, mobility=0.0),
            ),
            box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
            docks={"d": dock},
            frames=8,
            ns_per_frame=0.5,
            seed=1,
        )
        sim_b = E.Simulation(cfg_b)
        _place_two_agents(sim_b, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.0), (1, 0, 0, 0))
        for _ in range(6):
            sim_b.step()
        assert sim_b.node_id[0] == "done", f"Immediate child after Bind ({mode}) stalled!"
        assert any(e.kind == "RELEASE" for e in sim_b.events)
        assert sim_b.anchor_of[1] == -1

    # --- Part C: Fixed Wait -> Chance(0%) unwired Fail rearms while preserving competing Wait ---
    brain_rearm = S.BrainSpec(
        name="Rearm",
        start_node_id="p0",
        nodes={
            "p0": S.NodeSpec(node_id="p0", kind=S.NODE_POSE, pose_index=0, outputs=("w_short", "w_long")),
            "w_short": S.NodeSpec(
                node_id="w_short", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED,
                wait_frames=3.0, outputs=("ch0",),
            ),
            "ch0": S.NodeSpec(node_id="ch0", kind=S.NODE_CHANCE, chance=0.0, outputs=("never", "")),
            "never": S.NodeSpec(node_id="never", kind=S.NODE_POSE, pose_index=2, blend_frames=0),
            "w_long": S.NodeSpec(
                node_id="w_long", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED,
                wait_frames=10.0, outputs=("done",),
            ),
            "done": S.NodeSpec(node_id="done", kind=S.NODE_POSE, pose_index=1, blend_frames=0),
        },
    )
    cfg_rearm = S.SimConfig(
        cast=(_sphere_cast("A", count=1, mobility=0.0, brain=brain_rearm, poses=3),),
        box=S.BoxSpec(size_nm=(20.0, 20.0, 20.0)),
        frames=14,
        ns_per_frame=1.0,
        seed=1,
    )
    res_rearm = E.Simulation(cfg_rearm).run()
    ch_fails = [e.frame for e in res_rearm.events if e.kind == "CHANCE_FAIL"]
    assert ch_fails == [3, 6, 9], f"Expected rearmed Chance(0%) fails at [3, 6, 9], got {ch_fails}"
    done_evs = [e.frame for e in res_rearm.events if e.kind == "POSE" and e.node_id == "done"]
    assert done_evs == [10], f"Competing wait must still fire at exact frame 10, got {done_evs}"


@pytest.mark.unit
def test_occupied_agents_cannot_bind_and_complex_partner_articulation():
    """Fix 4: Held/settling partners cannot initiate captures; dock & complex poses articulate partners."""
    # --- Part A: Held agent B (with active Proximity brain) cannot bind C ---
    dock_ab = S.DockSpec(
        pose_uid="ab", anchor_type=0, partner_type=1, partner_slot="B",
        rel_pos_nm=(0.0, 0.0, 3.0), rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5), patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.6, capture_rotation_deg=180.0,
    )
    dock_bc = S.DockSpec(
        pose_uid="bc", anchor_type=1, partner_type=2, partner_slot="C",
        rel_pos_nm=(0.0, 0.0, 3.0), rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5), patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.6, capture_rotation_deg=180.0,
    )
    brain_a = S.BrainSpec(
        name="A", start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("p",)),
            "p": S.NodeSpec(node_id="p", kind=S.NODE_PROXIMITY, dock_id="ab", outputs=("b", "")),
            "b": S.NodeSpec(node_id="b", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("held",)),
            "held": S.NodeSpec(node_id="held", kind=S.NODE_POSE, pose_index=0),
        },
    )
    brain_b = S.BrainSpec(
        name="B", start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("p",)),
            "p": S.NodeSpec(node_id="p", kind=S.NODE_PROXIMITY, dock_id="bc", outputs=("b", "")),
            "b": S.NodeSpec(node_id="b", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("held",)),
            "held": S.NodeSpec(node_id="held", kind=S.NODE_POSE, pose_index=0),
        },
    )
    cfg_occ = S.SimConfig(
        cast=(
            _sphere_cast("A", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0, brain=brain_a),
            _sphere_cast("B", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0, brain=brain_b),
            _sphere_cast("C", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"ab": dock_ab, "bc": dock_bc},
        frames=8,
        ns_per_frame=0.5,
        seed=2,
    )
    sim_occ = E.Simulation(cfg_occ)
    # First put A and B in dock range, C far away -> A binds B on frame 1
    sim_occ.pos[0] = np.array([0.0, 0.0, 0.0])
    sim_occ.q[0] = np.array([1.0, 0.0, 0.0, 0.0])
    sim_occ.pos[1] = np.array([0.0, 0.0, 3.0])
    sim_occ.q[1] = np.array([1.0, 0.0, 0.0, 0.0])
    sim_occ.pos[2] = np.array([12.0, 0.0, 0.0])
    sim_occ.q[2] = np.array([1.0, 0.0, 0.0, 0.0])
    for k in range(3):
        sim_occ._world_cache[k] = None
        sim_occ.grid.insert(k, sim_occ.pos[k])
    sim_occ.step()
    assert sim_occ.anchor_of[1] == 0

    # Now place C directly in B's capture site -> B is already held by A so B MUST NOT bind C!
    sim_occ.pos[2] = np.array([0.0, 0.0, 6.0])
    sim_occ._world_cache[2] = None
    sim_occ.grid.insert(2, sim_occ.pos[2])
    for _ in range(4):
        sim_occ.step()
    assert sim_occ.anchor_of[2] == -1
    assert len(sim_occ.held_partners[1]) == 0

    # Also verify B cannot bind C while B is actively SETTLING as A's partner!
    brain_a_settle = S.BrainSpec(
        name="A_st", start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("p",)),
            "p": S.NodeSpec(node_id="p", kind=S.NODE_PROXIMITY, dock_id="ab", outputs=("b", "")),
            "b": S.NodeSpec(node_id="b", kind=S.NODE_BIND, settle_mode=S.SETTLE_FRAMES, settle_frames=5, outputs=("held",)),
            "held": S.NodeSpec(node_id="held", kind=S.NODE_POSE, pose_index=0),
        },
    )
    cfg_st = S.SimConfig(
        cast=(
            _sphere_cast("A", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0, brain=brain_a_settle),
            _sphere_cast("B", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0, brain=brain_b),
            _sphere_cast("C", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"ab": dock_ab, "bc": dock_bc},
        frames=8, ns_per_frame=0.5, seed=2,
    )
    sim_st = E.Simulation(cfg_st)
    sim_st.pos[0] = np.array([0.0, 0.0, 0.0])
    sim_st.pos[1] = np.array([0.0, 0.0, 3.3])
    sim_st.pos[2] = np.array([12.0, 0.0, 0.0])
    for k in range(3):
        sim_st.q[k] = np.array([1.0, 0.0, 0.0, 0.0])
        sim_st._world_cache[k] = None
        sim_st.grid.insert(k, sim_st.pos[k])
    sim_st.step()  # frame 1: A starts settling B (settling_as_partner[1] == 0)
    assert sim_st.settling_as_partner[1] == 0
    sim_st.pos[2] = np.array([0.0, 0.0, 6.2])
    sim_st._world_cache[2] = None
    sim_st.grid.insert(2, sim_st.pos[2])
    for _ in range(3):
        sim_st.step()
    assert sim_st.anchor_of[2] == -1
    assert len(sim_st.held_partners[1]) == 0

    # --- Part B: Partner articulates via dock.partner_pose_index and node.complex_partner_poses ---
    dock_art = S.DockSpec(
        pose_uid="es", anchor_type=0, partner_type=1, partner_slot="S",
        rel_pos_nm=(0.0, 0.0, 3.0), rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5), patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.6, capture_rotation_deg=45.0,
        partner_pose_index=1,
    )
    brain_art = S.BrainSpec(
        name="E_art",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("prox",)),
            "prox": S.NodeSpec(node_id="prox", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("bind", "")),
            "bind": S.NodeSpec(node_id="bind", kind=S.NODE_BIND, settle_mode=S.SETTLE_FRAMES, settle_frames=4, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=1, outputs=("w1",)),
            "w1": S.NodeSpec(node_id="w1", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=2.0, outputs=("ts",)),
            "ts": S.NodeSpec(
                node_id="ts", kind=S.NODE_POSE, pose_index=1, blend_frames=4,
                complex_partner_poses=((1, 2),), outputs=("ep",),
            ),
            "ep": S.NodeSpec(
                node_id="ep", kind=S.NODE_POSE, pose_index=0, blend_frames=0,
                complex_partner_poses=((1, 0),),
            ),
        },
    )
    cfg_art = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=0.8, hydro_radius=2.0, mobility=0.0, brain=brain_art, poses=2),
            _sphere_cast("S", count=1, radius=0.8, hydro_radius=1.5, mobility=0.0, poses=3),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock_art},
        frames=18,
        ns_per_frame=0.5,
        seed=1,
    )
    sim_art = E.Simulation(cfg_art)
    _place_two_agents(sim_art, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.2), (1, 0, 0, 0))
    snaps = [sim_art._snapshot()]
    for _ in range(15):
        sim_art.step()
        snaps.append(sim_art._snapshot())
    res_art = sim_art._pack_result(snaps, list(sim_art.events), 0, True)

    # Bind at frame 1, 4-frame settle -> ES at frame 5: partner reached pose 1!
    assert int(res_art.pose_index[5, 1]) == 1
    assert int(res_art.pose_blend_from[5, 1]) == -1
    # During TS blend (frames 8..10), partner blends 1 -> 2 and arrives at pose 2 -> immediate EP pose 0!
    assert any(int(res_art.pose_index[f, 1]) == 2 and int(res_art.pose_blend_from[f, 1]) == 1 for f in range(7, 12))
    assert int(res_art.pose_index[-1, 1]) == 0


@pytest.mark.unit
def test_initial_placement_uses_authored_start_pose():
    """Fix 5: preview_initial_placement and Simulation.__init__ pack using Start pose beads & extents."""
    tiny_pose0 = np.array([[0.0, 0.0, 0.0]], dtype=np.float64)
    huge_start_pose1 = np.array([[-4.0, 0.0, 0.0], [0.0, 0.0, 0.0], [4.0, 0.0, 0.0]], dtype=np.float64)
    rad = 0.5  # Start pose span = 8.0 + 2*0.5 = 9.0 nm!
    brain = S.BrainSpec(
        name="Start1",
        start_node_id="s1",
        nodes={"s1": S.NodeSpec(node_id="s1", kind=S.NODE_POSE, pose_index=1, is_start=True)},
    )
    cast = _sphere_cast(
        "Rod", count=1, radius=rad, hydro_radius=2.0, mobility=0.0,
        brain=brain, beads_per_pose=(tiny_pose0, huge_start_pose1),
    )

    # 5 nm box fits pose 0 (diameter 1 nm), MUST REJECT Start pose 1 (length 9 nm > diagonal 6.93 nm)!
    cfg_too_small = S.SimConfig(
        cast=(cast,),
        box=S.BoxSpec(size_nm=(5.0, 5.0, 5.0), wall_mode=S.WALL_BOUNCE),
        frames=3,
        seed=1,
    )
    prev_small = E.preview_initial_placement(cfg_too_small)
    assert not prev_small[2], "Preview must reject box too small for Start pose 1"
    with pytest.raises(ValueError, match="too small"):
        E.Simulation(cfg_too_small)

    # 11 nm box fits Start pose 1 with strict zero wall penetration and zero neighbor overlap!
    cast_two = _sphere_cast(
        "Rod", count=2, radius=rad, hydro_radius=2.0, mobility=0.0,
        brain=brain, beads_per_pose=(tiny_pose0, huge_start_pose1),
    )
    cfg_fit = S.SimConfig(
        cast=(cast_two,),
        box=S.BoxSpec(size_nm=(11.0, 11.0, 11.0), wall_mode=S.WALL_BOUNCE),
        frames=3,
        seed=4,
    )
    pos, rot, ok, _, _, _, _ = E.preview_initial_placement(cfg_fit)
    assert ok
    half = np.array([5.5, 5.5, 5.5])
    wb_list = []
    for k in range(2):
        wb = pos[k] + huge_start_pose1 @ E.qmat(rot[k]).T
        assert np.all(np.abs(wb) <= half - rad + 1e-6), "Preview violated wall for Start pose 1"
        wb_list.append(wb)
    assert E._pair_excess_overlap(wb_list[0], rad, wb_list[1], rad) < 1e-5

    sim_fit = E.Simulation(cfg_fit)
    assert sim_fit._depth([0]) < 1e-6
    assert sim_fit._depth([1]) < 1e-6


@pytest.mark.unit
def test_articulated_slerp_arc_sweep_unbound_pose_sweep_and_interrupted_blend():
    """Fix 6: Rigid-member slerp arc beads, unbound pose sweep, and smooth interrupted blends."""
    # --- Part A: Arc vs chord steric sweep + unbound pose sweep ---
    # Member 0 is base at origin; Member 1 hinges at origin with bead at (0, 0, 4.0).
    # Pose 0: quat = identity -> bead at (0, 0, 4.0)
    # Pose 1: quat = 120 deg around X -> bead at (0, -4*sin(120), 4*cos(120)) = (0, -3.4641, -2.0)
    # At u = 0.5:
    #   Slerp arc (60 deg around X): bead at (0, -3.4641, +2.0) (radius 4.0 nm)
    #   Linear chord midpoint:        bead at (0, -1.7320, +1.0) (radius 2.0 nm)
    q0 = np.array([[1.0, 0.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0]], dtype=np.float64)
    q120 = E.qaxis_angle(np.array([1.0, 0.0, 0.0]), math.radians(120.0))
    q1 = np.array([[1.0, 0.0, 0.0, 0.0], q120], dtype=np.float64)
    locs = np.zeros((2, 3), dtype=np.float64)
    bead_m_idx = np.array([0, 1], dtype=np.int32)
    m_local = np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 4.0]], dtype=np.float64)
    beads_p0 = np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 4.0]], dtype=np.float64)
    beads_p1 = np.array([[0.0, 0.0, 0.0], E.qrot(q120, np.array([0.0, 0.0, 4.0]))], dtype=np.float64)

    brain_hinge = S.BrainSpec(
        name="Hinge",
        start_node_id="open",
        nodes={
            "open": S.NodeSpec(node_id="open", kind=S.NODE_POSE, pose_index=0, outputs=("w",)),
            "w": S.NodeSpec(node_id="w", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=2.0, outputs=("closed",)),
            "closed": S.NodeSpec(node_id="closed", kind=S.NODE_POSE, pose_index=1, blend_frames=6),
        },
    )
    hinge_cast = S.CastSpec(
        name="Hinge", puppet_id="p_Hinge", count=1, max_instances=1,
        pose_uids=("open", "closed"), beads_per_pose=(beads_p0, beads_p1),
        bead_radius_nm=0.6, hydro_radius_nm=2.5, mobility=0.0, brain=brain_hinge,
        bead_member_index=bead_m_idx, member_local_beads=m_local,
        member_pose_loc_nm=(locs, locs), member_pose_quat_wxyz=(q0, q1),
    )
    cfg_arc = S.SimConfig(
        cast=(
            hinge_cast,
            _sphere_cast("Blocker", count=1, radius=0.6, hydro_radius=1.0, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        frames=10,
        ns_per_frame=0.5,
        seed=1,
    )
    sim_arc = E.Simulation(cfg_arc)
    # Place blocker RIGHT on the slerp arc at u=0.5 (0, -3.4641, 2.0), > 1.9 nm from chord!
    arc_mid = E.qrot(E.qaxis_angle(np.array([1.0, 0.0, 0.0]), math.radians(60.0)), np.array([0.0, 0.0, 4.0]))
    _place_two_agents(sim_arc, (0, 0, 0), (1, 0, 0, 0), tuple(arc_mid), (1, 0, 0, 0))
    # Verify _local_beads at u=0.5 hits exact arc_mid (not chord!)
    mid_beads = sim_arc._local_beads(0, pose_idx=1, blend_from=0, blend_u=0.5)
    assert float(np.linalg.norm(mid_beads[1] - arc_mid)) < 1e-6

    for _ in range(5):
        sim_arc.step()
    # Unbound pose transition MUST be blocked by the bystander on the slerp arc!
    assert sim_arc.node_id[0] == "open"
    assert any(e.kind == "SETTLE_BLOCKED" and e.node_id == "closed" for e in sim_arc.events)

    # Also verify unbound pose transition near wall is blocked!
    sim_wall = E.Simulation(
        S.SimConfig(
            cast=(hinge_cast,),
            box=S.BoxSpec(size_nm=(10.0, 10.0, 10.0), wall_mode=S.WALL_BOUNCE),
            frames=6, ns_per_frame=0.5, seed=1,
        )
    )
    # Place hinge at (0, -1.5, 0) -> pose 0 bead at (0, -1.5, 4.0) fits in [-4.4, 4.4],
    # while pose 1 / arc swings to y = -1.5 - 3.464 = -4.964 -> penetrates -Y wall!
    sim_wall.pos[0] = np.array([0.0, -1.5, 0.0])
    sim_wall.q[0] = np.array([1.0, 0.0, 0.0, 0.0])
    sim_wall._world_cache[0] = None
    sim_wall.grid.insert(0, sim_wall.pos[0])
    for _ in range(4):
        sim_wall.step()
    assert sim_wall.node_id[0] == "open"
    assert any(e.kind == "SETTLE_BLOCKED" for e in sim_wall.events)

    # --- Part B: Interrupted blend starts from evaluated intermediate state (no snap!) ---
    b0 = np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 2.0]], dtype=np.float64)
    b1 = np.array([[0.0, 0.0, 0.0], [2.0, 0.0, 0.0]], dtype=np.float64)
    b2 = np.array([[0.0, 0.0, 0.0], [0.0, 2.0, 0.0]], dtype=np.float64)
    brain_int = S.BrainSpec(
        name="Int",
        start_node_id="p0",
        nodes={
            "p0": S.NodeSpec(node_id="p0", kind=S.NODE_POSE, pose_index=0, outputs=("w1",)),
            "w1": S.NodeSpec(node_id="w1", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=1.0, outputs=("p1",)),
            "p1": S.NodeSpec(node_id="p1", kind=S.NODE_POSE, pose_index=1, blend_frames=10, outputs=("w2",)),
            "w2": S.NodeSpec(node_id="w2", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=4.0, outputs=("p2",)),
            "p2": S.NodeSpec(node_id="p2", kind=S.NODE_POSE, pose_index=2, blend_frames=6),
        },
    )
    cfg_int = S.SimConfig(
        cast=(_sphere_cast("M", count=1, radius=0.4, hydro_radius=2.0, mobility=0.0,
                           brain=brain_int, beads_per_pose=(b0, b1, b2)),),
        box=S.BoxSpec(size_nm=(20.0, 20.0, 20.0)),
        frames=15, ns_per_frame=1.0, seed=1,
    )
    sim_int = E.Simulation(cfg_int)
    # Frame 1: enters p1 (blend 10 frames: u progresses 0.1/frame).
    # Frame 5: u=0.4 of p0->p1, then w2 interrupts into p2 (blend 6 frames)!
    for _ in range(4):
        sim_int.step()
    beads_before_int = sim_int._local_beads(0).copy()
    # Expected at frame 4 (t=4, start=1, dur=10 -> u=0.3): 0.7*b0 + 0.3*b1
    assert np.allclose(beads_before_int[1], 0.7 * b0[1] + 0.3 * b1[1], atol=1e-6)
    sim_int.step()  # frame 5: advances p0->p1 to u=0.4, then interrupts to p2 at u_new=0.0!
    beads_at_int = sim_int._local_beads(0).copy()
    # Must sit at exact u=0.4 intermediate state (NOT snapped to b1 = [2, 0, 0]!)
    assert float(np.linalg.norm(beads_at_int[1] - (0.6 * b0[1] + 0.4 * b1[1]))) < 1e-6
    sim_int.step()  # frame 6: 1/6 of the way from intermediate state to b2!
    beads_after = sim_int._local_beads(0).copy()
    exp_after = (5.0 / 6.0) * (0.6 * b0[1] + 0.4 * b1[1]) + (1.0 / 6.0) * b2[1]
    assert float(np.linalg.norm(beads_after[1] - exp_after)) < 1e-6

    # Also verify clean reversal (pose 0 -> pose 1 interrupted at u=0.4 back to pose 0):
    # SimResult.pose_blend_u starts at 0.6 and progresses smoothly to 1.0 with zero snap!
    brain_rev = S.BrainSpec(
        name="Rev",
        start_node_id="p0",
        nodes={
            "p0": S.NodeSpec(node_id="p0", kind=S.NODE_POSE, pose_index=0, outputs=("w1",)),
            "w1": S.NodeSpec(node_id="w1", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=1.0, outputs=("p1",)),
            "p1": S.NodeSpec(node_id="p1", kind=S.NODE_POSE, pose_index=1, blend_frames=10, outputs=("w2",)),
            "w2": S.NodeSpec(node_id="w2", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=4.0, outputs=("p0_back",)),
            "p0_back": S.NodeSpec(node_id="p0_back", kind=S.NODE_POSE, pose_index=0, blend_frames=4),
        },
    )
    cfg_rev = S.SimConfig(
        cast=(_sphere_cast("M", count=1, radius=0.4, hydro_radius=2.0, mobility=0.0,
                           brain=brain_rev, beads_per_pose=(b0, b1)),),
        box=S.BoxSpec(size_nm=(20.0, 20.0, 20.0)),
        frames=12, ns_per_frame=1.0, seed=1,
    )
    sim_rev = E.Simulation(cfg_rev)
    for _ in range(5):
        sim_rev.step()
    assert int(sim_rev.pose_index[0]) == 0
    assert int(sim_rev.pose_blend_from[0]) == 1
    assert float(sim_rev.pose_blend_u[0]) == pytest.approx(0.6, abs=1e-6)
    assert float(np.linalg.norm(sim_rev._local_beads(0)[1] - (0.6 * b0[1] + 0.4 * b1[1]))) < 1e-6
    sim_rev.step()  # 1/4 of reversal -> u = 0.6 + 0.25*0.4 = 0.7 -> 0.7*b0 + 0.3*b1!
    assert float(sim_rev.pose_blend_u[0]) == pytest.approx(0.7, abs=1e-6)
    assert float(np.linalg.norm(sim_rev._local_beads(0)[1] - (0.7 * b0[1] + 0.3 * b1[1]))) < 1e-6


@pytest.mark.unit
def test_complete_settle_broad_phase_held_partner_clash_and_playback_obstruction():
    """Fix 7: Expanded complex broad-phase, settling-vs-held-partner clash, and live playback/endpoint check."""
    # --- Part A: Broad-phase around displaced held partner catches far neighbor ---
    dock_a = S.DockSpec(
        pose_uid="ea", anchor_type=0, partner_type=1, partner_slot="A",
        rel_pos_nm=(0.0, 0.0, 6.0), rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.0), patch_partner_nm=(0.0, 0.0, -1.0),
        capture_offset_nm=0.6, capture_rotation_deg=45.0,
    )
    brain_bp = S.BrainSpec(
        name="BP",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("p",)),
            "p": S.NodeSpec(node_id="p", kind=S.NODE_PROXIMITY, dock_id="da", outputs=("b", "")),
            "b": S.NodeSpec(node_id="b", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0, outputs=("w",)),
            "w": S.NodeSpec(node_id="w", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=2.0, outputs=("ts",)),
            "ts": S.NodeSpec(
                node_id="ts", kind=S.NODE_POSE, pose_index=0, blend_frames=2,
                complex_partners=((1, (0.0, 0.0, 7.5), (1.0, 0.0, 0.0, 0.0)),),
            ),
        },
    )
    cfg_bp = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=0.8, hydro_radius=1.5, mobility=0.0, brain=brain_bp),
            _sphere_cast("A", count=1, radius=0.8, hydro_radius=1.0, mobility=0.0),
            _sphere_cast("Obs", count=1, radius=0.8, hydro_radius=1.0, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(40.0, 40.0, 40.0)),
        docks={"da": dock_a},
        frames=8, ns_per_frame=0.5, seed=1,
    )
    sim_bp = E.Simulation(cfg_bp)
    sim_bp.pos[0] = np.array([0.0, 0.0, 0.0])
    sim_bp.pos[1] = np.array([0.0, 0.0, 6.0])
    sim_bp.pos[2] = np.array([0.0, 0.0, 8.2])  # 8.2 nm from anchor (well outside anchor radius 0.8 + 0.8 = 1.6!), right in partner A's TS path!
    for k in range(3):
        sim_bp.q[k] = np.array([1.0, 0.0, 0.0, 0.0])
        sim_bp._world_cache[k] = None
        sim_bp.grid.insert(k, sim_bp.pos[k])
    for _ in range(5):
        sim_bp.step()
    assert sim_bp.node_id[0] == "es"
    assert any(e.kind == "SETTLE_BLOCKED" and e.node_id == "ts" for e in sim_bp.events)

    # --- Part B: Settling partner B clashes with already-held partner A ---
    dock_1 = S.DockSpec(
        pose_uid="e1", anchor_type=0, partner_type=1, partner_slot="A",
        rel_pos_nm=(0.8, 0.0, 2.5), rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.4, 0.0, 1.2), patch_partner_nm=(-0.4, 0.0, -1.2),
        capture_offset_nm=0.6, capture_rotation_deg=45.0,
    )
    dock_2 = S.DockSpec(
        pose_uid="e2", anchor_type=0, partner_type=2, partner_slot="B",
        rel_pos_nm=(0.0, 0.0, 2.5), rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.2), patch_partner_nm=(0.0, 0.0, -1.2),
        capture_offset_nm=1.5, capture_rotation_deg=45.0,
    )
    brain_2p = S.BrainSpec(
        name="TwoP",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("p1",)),
            "p1": S.NodeSpec(node_id="p1", kind=S.NODE_PROXIMITY, dock_id="d1", outputs=("b1", "")),
            "b1": S.NodeSpec(node_id="b1", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("ea",)),
            "ea": S.NodeSpec(node_id="ea", kind=S.NODE_POSE, pose_index=0, outputs=("p2",)),
            "p2": S.NodeSpec(node_id="p2", kind=S.NODE_PROXIMITY, dock_id="d2", outputs=("b2", "")),
            "b2": S.NodeSpec(
                node_id="b2", kind=S.NODE_BIND, settle_mode=S.SETTLE_FRAMES, settle_frames=4,
                max_settle_nm=2.0, outputs=("eab",),
            ),
            "eab": S.NodeSpec(node_id="eab", kind=S.NODE_POSE, pose_index=0),
        },
    )
    cfg_2p = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=0.8, hydro_radius=2.0, mobility=0.0, brain=brain_2p),
            _sphere_cast("A", count=1, radius=0.8, hydro_radius=1.0, mobility=0.0),
            _sphere_cast("B", count=1, radius=0.8, hydro_radius=1.0, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d1": dock_1, "d2": dock_2},
        frames=8, ns_per_frame=0.5, seed=1,
    )
    sim_2p = E.Simulation(cfg_2p)
    sim_2p.pos[0] = np.array([0.0, 0.0, 0.0])
    sim_2p.pos[1] = np.array([0.8, 0.0, 2.5])
    sim_2p.pos[2] = np.array([-1.0, 0.0, 2.5])  # B starts clear of A (dist=1.8 > 1.6), settles to (0,0,2.5) (dist=0.8 < 1.6 -> CLASH!)
    for k in range(3):
        sim_2p.q[k] = np.array([1.0, 0.0, 0.0, 0.0])
        sim_2p._world_cache[k] = None
        sim_2p.grid.insert(k, sim_2p.pos[k])
    for _ in range(5):
        sim_2p.step()
    assert sim_2p.anchor_of[1] == 0
    assert sim_2p.anchor_of[2] == -1
    assert any(e.kind == "SETTLE_BLOCKED" and e.node_id == "b2" for e in sim_2p.events)

    # --- Part C: External blocker moves into settle path during playback (and at endpoint) ---
    dock_pb = S.DockSpec(
        pose_uid="es", anchor_type=0, partner_type=1, partner_slot="S",
        rel_pos_nm=(0.0, 0.0, 3.0), rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5), patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=1.0, capture_rotation_deg=45.0,
    )
    brain_pb = S.BrainSpec(
        name="PB",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("p",)),
            "p": S.NodeSpec(node_id="p", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("b", "")),
            "b": S.NodeSpec(
                node_id="b", kind=S.NODE_BIND, settle_mode=S.SETTLE_FRAMES, settle_frames=6,
                max_settle_nm=1.2, outputs=("es",),
            ),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0),
        },
    )
    for intrude_after_steps, mob_s in ((2, 0.0), (5, 0.0), (2, 1.0)):
        cfg_pb = S.SimConfig(
            cast=(
                _sphere_cast("E", count=1, radius=0.8, hydro_radius=2.0, mobility=0.0, brain=brain_pb),
                _sphere_cast("S", count=1, radius=0.8, hydro_radius=1.5, mobility=mob_s),
                _sphere_cast("Intruder", count=1, radius=0.8, hydro_radius=1.0, mobility=0.0),
            ),
            box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
            docks={"d": dock_pb},
            frames=12, ns_per_frame=0.5, seed=3,
        )
        sim_pb = E.Simulation(cfg_pb)
        sim_pb.pos[0] = np.array([0.0, 0.0, 0.0])
        sim_pb.pos[1] = np.array([0.0, 0.0, 3.9])  # settles (0,0,3.9) -> (0,0,3.0) over 6 frames
        sim_pb.pos[2] = np.array([10.0, 0.0, 0.0])  # initially far away so initial sweep passes!
        for k in range(3):
            sim_pb.q[k] = np.array([1.0, 0.0, 0.0, 0.0])
            sim_pb._world_cache[k] = None
            sim_pb.grid.insert(k, sim_pb.pos[k])

        for _ in range(intrude_after_steps):
            sim_pb.step()
        assert sim_pb.active_settle[0] is not None

        # Intruder moves right into the remaining settle path / final endpoint (clear of E and current S,
        # clashing strictly with S along the remaining path to target (0, 0, 3.0)!)
        cur_p = sim_pb.pos[1].copy()
        intruder_pos = np.array([0.0, 0.90, float(cur_p[2]) - 1.38], dtype=np.float64)
        if float(np.linalg.norm(cur_p - intruder_pos)) <= 1.60:
            # Adjust slightly along -Z from current jittered S while staying < 1.55 from target (0,0,3)
            intruder_pos = np.array([0.0, 1.05, float(cur_p[2]) - 1.30], dtype=np.float64)
        assert float(np.linalg.norm(sim_pb.pos[0] - intruder_pos)) > 1.60
        assert float(np.linalg.norm(cur_p - intruder_pos)) > 1.60
        assert float(np.linalg.norm(np.array([0.0, 0.0, 3.0]) - intruder_pos)) < 1.55
        sim_pb.pos[2] = intruder_pos
        sim_pb._world_cache[2] = None
        sim_pb.grid.insert(2, sim_pb.pos[2])

        for _ in range(8):
            sim_pb.step()
            # NEVER commit an overlapping step or endpoint!
            ov = E._pair_excess_overlap(
                sim_pb._world_beads(1), 0.8, sim_pb._world_beads(2), 0.8
            )
            assert ov <= E.CLASH_EPS_NM + 1e-9, f"Committed overlapping settle step ({ov:.3f} nm)!"

        assert sim_pb.anchor_of[1] == -1, "Obstructed settle must NOT lock partner onto anchor"
        assert sim_pb.active_settle[0] is None
        assert any(e.kind == "SETTLE_BLOCKED" for e in sim_pb.events)


@pytest.mark.unit
def test_settle_patch_cap_lever_arm_frames_cap_and_auto_low_mobility():
    """Fix 8: max_settle_nm measured at patch (lever arm ok), enforced in FRAMES, AUTO obeys RMS speed bound."""
    # --- Part A: 3 nm lever arm with 25 deg rotation and 0 patch offset MUST NOT be rejected! ---
    dock_lever = S.DockSpec(
        pose_uid="es", anchor_type=0, partner_type=1, partner_slot="P",
        rel_pos_nm=(0.0, 0.0, 4.0), rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.0), patch_partner_nm=(0.0, 0.0, -3.0),  # 3 nm lever arm!
        capture_offset_nm=0.55, capture_rotation_deg=45.0,
    )
    brain_lever = S.BrainSpec(
        name="L",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("p",)),
            "p": S.NodeSpec(node_id="p", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("b", "")),
            "b": S.NodeSpec(
                node_id="b", kind=S.NODE_BIND, settle_mode=S.SETTLE_AUTO,
                max_settle_nm=1.0, max_settle_deg=65.0, outputs=("es",),
            ),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0),
        },
    )
    cfg_lever = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=0.8, hydro_radius=2.0, mobility=0.0, brain=brain_lever),
            _sphere_cast("P", count=1, radius=0.8, hydro_radius=2.0, mobility=1.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock_lever},
        frames=20, ns_per_frame=0.5, seed=1,
    )
    sim_lever = E.Simulation(cfg_lever)
    # Rotate P by 25 deg around X about its patch at (0, 0, 1.0) -> patch offset == 0.0 nm, root disp == 1.30 nm > 1.0 nm!
    q_25x = E.qaxis_angle(np.array([1.0, 0.0, 0.0]), math.radians(25.0))
    patch_world = np.array([0.0, 0.0, 1.0])
    pos_p_lever = patch_world - E.qrot(q_25x, np.array([0.0, 0.0, -3.0]))
    assert float(np.linalg.norm(pos_p_lever - np.array([0.0, 0.0, 4.0]))) > 1.25
    _place_two_agents(sim_lever, (0, 0, 0), (1, 0, 0, 0), tuple(pos_p_lever), tuple(q_25x))
    for _ in range(15):
        sim_lever.step()
    assert sim_lever.anchor_of[1] == 0, "3 nm lever arm with 0 patch offset must NOT be falsely rejected!"
    assert not any(e.kind == "SETTLE_BLOCKED" for e in sim_lever.events)

    # --- Part B: SETTLE_FRAMES enforces max_settle_nm and max_settle_deg caps ---
    dock_std = S.DockSpec(
        pose_uid="es", anchor_type=0, partner_type=1, partner_slot="S",
        rel_pos_nm=(0.0, 0.0, 3.0), rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.5), patch_partner_nm=(0.0, 0.0, -1.5),
        capture_offset_nm=0.60, capture_rotation_deg=45.0,
    )
    for max_nm, max_deg, init_pos, init_deg in (
        (0.20, 65.0, (0.0, 0.0, 3.45), 0.0),
        (1.00, 20.0, (0.0, 0.0, 3.00), 35.0),
    ):
        brain_fr = S.BrainSpec(
            name="FrCap",
            start_node_id="free",
            nodes={
                "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("p",)),
                "p": S.NodeSpec(node_id="p", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("b", "")),
                "b": S.NodeSpec(
                    node_id="b", kind=S.NODE_BIND, settle_mode=S.SETTLE_FRAMES, settle_frames=4,
                    max_settle_nm=max_nm, max_settle_deg=max_deg, outputs=("es",),
                ),
                "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0),
            },
        )
        cfg_fr = S.SimConfig(
            cast=(
                _sphere_cast("E", count=1, radius=0.8, hydro_radius=2.0, mobility=0.0, brain=brain_fr),
                _sphere_cast("S", count=1, radius=0.8, hydro_radius=2.0, mobility=0.0),
            ),
            box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
            docks={"d": dock_std},
            frames=6, ns_per_frame=0.5, seed=1,
        )
        sim_fr = E.Simulation(cfg_fr)
        q_i = E.qaxis_angle(np.array([0.0, 0.0, 1.0]), math.radians(init_deg))
        _place_two_agents(sim_fr, (0, 0, 0), (1, 0, 0, 0), init_pos, tuple(q_i))
        sim_fr.step()
        assert sim_fr.anchor_of[1] == -1
        assert any(e.kind == "SETTLE_BLOCKED" for e in sim_fr.events)

    # --- Part C: SETTLE_AUTO low mobility obeys RMS speed bound (extends or rejects cleanly) ---
    # Case C1: Low mobility requiring ~20 frames (> default 12) -> extends duration & stays <= 1.5 * free_rms!
    r_s = 3.0
    dt_f = 0.5
    mob_low = 0.004  # sigma_t_frame = sqrt(6 * (0.245/3.0)*0.004 * 0.5) ~ 0.0313 nm/frame
    free_rms_low = math.sqrt(6.0 * (E.TRANSLATION / r_s) * mob_low * dt_f)
    brain_auto = S.BrainSpec(
        name="AutoLow",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("p",)),
            "p": S.NodeSpec(node_id="p", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("b", "")),
            "b": S.NodeSpec(
                node_id="b", kind=S.NODE_BIND, settle_mode=S.SETTLE_AUTO,
                max_settle_nm=1.0, max_settle_deg=65.0, outputs=("es",),
            ),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0),
        },
    )
    cfg_low = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=0.8, hydro_radius=3.0, mobility=0.0, brain=brain_auto),
            _sphere_cast("S", count=1, radius=0.8, hydro_radius=r_s, mobility=mob_low),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock_std},
        frames=40, ns_per_frame=dt_f, seed=2,
    )
    sim_low = E.Simulation(cfg_low)
    _place_two_agents(sim_low, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.55), (1, 0, 0, 0))
    pos_hist = [sim_low.pos[1].copy()]
    for _ in range(30):
        sim_low.step()
        pos_hist.append(sim_low.pos[1].copy())
    assert sim_low.anchor_of[1] == 0
    es_ev = [e for e in sim_low.events if e.kind == "POSE" and e.node_id == "es"]
    assert len(es_ev) == 1
    assert es_ev[0].frame - 1 > E.SETTLE_MAX_FRAMES  # extended past default 12 frames!
    frame_steps = [float(np.linalg.norm(pos_hist[k + 1] - pos_hist[k])) for k in range(len(pos_hist) - 1)]
    assert max(frame_steps) <= 1.5 * free_rms_low + 1e-6

    # Case C2: Ultra-low mobility (cannot satisfy RMS speed bound even at extended ceiling) -> rejects cleanly!
    cfg_ultra = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=0.8, hydro_radius=3.0, mobility=0.0, brain=brain_auto),
            _sphere_cast("S", count=1, radius=0.8, hydro_radius=r_s, mobility=1e-6),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock_std},
        frames=10, ns_per_frame=dt_f, seed=2,
    )
    sim_ultra = E.Simulation(cfg_ultra)
    _place_two_agents(sim_ultra, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.55), (1, 0, 0, 0))
    sim_ultra.step()
    assert sim_ultra.anchor_of[1] == -1
    assert any(e.kind == "SETTLE_BLOCKED" for e in sim_ultra.events)


@pytest.mark.unit
def test_two_fold_symmetry_uses_explicit_flip_quat_near_centroid():
    """Fix 9: Explicit dock.flip_quat_wxyz is used directly when has_flip_quat=True."""
    # Patch near partner centroid (0.02, 0.01, -0.01): legacy -patch_partner axis would be ~(0.82, 0.41, -0.41)
    # whereas true 2-fold dyad is strictly about partner's Y axis: quat (0, 0, 1, 0)!
    dyad_y = (0.0, 0.0, 1.0, 0.0)
    dock = S.DockSpec(
        pose_uid="es",
        anchor_type=0,
        partner_type=1,
        partner_slot="DNA",
        rel_pos_nm=(0.0, 0.0, 3.0),
        rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 2.99),
        patch_partner_nm=(0.02, 0.01, -0.01),
        capture_offset_nm=0.5,
        capture_rotation_deg=30.0,
        two_fold_symmetry=True,
        flip_quat_wxyz=dyad_y,
        has_flip_quat=True,
    )
    cdock = E._compile_dock("d", dock)
    # Partner rotated 180 deg around Y must match with 0.0 deg error & matched_flipped=True!
    off_y, rot_y, flip_y = E._evaluate_dock_geometry(
        cdock,
        np.zeros(3), np.array([1.0, 0.0, 0.0, 0.0]),
        np.array([0.0, 0.0, 3.0]), np.array(dyad_y), None,
    )
    assert rot_y < 1e-6 and off_y < 1e-6 and flip_y is True

    # Partner rotated 180 deg around bogus -patch_partner axis MUST fail (> 30 deg)!
    bogus_axis = np.array([-0.02, -0.01, 0.01], dtype=np.float64)
    bogus_q = E.qaxis_angle(bogus_axis, math.pi)
    _, rot_bogus, _ = E._evaluate_dock_geometry(
        cdock,
        np.zeros(3), np.array([1.0, 0.0, 0.0, 0.0]),
        np.array([0.0, 0.0, 3.0]), bogus_q, None,
    )
    assert rot_bogus > 60.0

    # End-to-end Bind + probe_settle_feasibility respect explicit flip_quat_wxyz
    brain = S.BrainSpec(
        name="E",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("p",)),
            "p": S.NodeSpec(node_id="p", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("b", "")),
            "b": S.NodeSpec(node_id="b", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0),
        },
    )
    cfg = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0, brain=brain),
            _sphere_cast("DNA", count=1, radius=1.0, hydro_radius=2.0, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock},
        frames=5, ns_per_frame=0.5, seed=1,
    )
    sim = E.Simulation(cfg)
    _place_two_agents(sim, (0, 0, 0), (1, 0, 0, 0), (0, 0, 3.0), dyad_y)
    sim.step()
    assert sim.anchor_of[1] == 0
    assert E.probe_settle_feasibility(cfg, "d", samples=30) > 0.9


@pytest.mark.unit
def test_react_pool_exhaustion_recovery_and_molarity_by_uid():
    """Fix 10: Exhausted React pool rearms/preserves competing waits; preview includes molarity_mM_by_uid."""
    # --- Part A: React pool exhaustion does NOT clear competing waits or stick the agent ---
    dock = S.DockSpec(
        pose_uid="es", anchor_type=0, partner_type=1, partner_slot="S",
        rel_pos_nm=(0.0, 0.0, 2.5), rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        patch_anchor_nm=(0.0, 0.0, 1.25), patch_partner_nm=(0.0, 0.0, -1.25),
        capture_offset_nm=0.6, capture_rotation_deg=180.0,
    )
    swap = S.ReactSpec(
        mode=S.REACT_SWAP,
        input_types=(1,),
        output_types=(2,),
        output_rel_pos_nm=((0.0, 0.0, 2.5),),
        output_rel_quat_wxyz=((1.0, 0.0, 0.0, 0.0),),
    )
    brain = S.BrainSpec(
        name="Recover",
        start_node_id="free",
        nodes={
            "free": S.NodeSpec(node_id="free", kind=S.NODE_POSE, pose_index=0, outputs=("p",)),
            "p": S.NodeSpec(node_id="p", kind=S.NODE_PROXIMITY, dock_id="d", outputs=("b", "")),
            "b": S.NodeSpec(node_id="b", kind=S.NODE_BIND, settle_mode=S.SETTLE_HOLD, outputs=("es",)),
            "es": S.NodeSpec(node_id="es", kind=S.NODE_POSE, pose_index=0, outputs=("w_rx", "w_rel")),
            "w_rx": S.NodeSpec(node_id="w_rx", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=2.0, outputs=("rx",)),
            "rx": S.NodeSpec(node_id="rx", kind=S.NODE_REACT, react=swap, outputs=("rel",)),
            "w_rel": S.NodeSpec(node_id="w_rel", kind=S.NODE_WAIT, wait_mode=S.WAIT_FIXED, wait_frames=5.0, outputs=("rel",)),
            "rel": S.NodeSpec(node_id="rel", kind=S.NODE_RELEASE, outputs=("bt",)),
            "bt": S.NodeSpec(node_id="bt", kind=S.NODE_BACK_TO, target_node_id="free"),
        },
    )
    # 0 pre-allocated product slots -> React ALWAYS hits pool exhaustion!
    cfg_ex = S.SimConfig(
        cast=(
            _sphere_cast("E", count=1, radius=0.8, hydro_radius=2.0, mobility=0.0, brain=brain),
            _sphere_cast("S", count=1, radius=0.8, hydro_radius=1.0, mobility=0.0),
            _sphere_cast("P", count=0, max_instances=0, radius=0.8, hydro_radius=1.0, mobility=0.0),
        ),
        box=S.BoxSpec(size_nm=(30.0, 30.0, 30.0)),
        docks={"d": dock},
        frames=10, ns_per_frame=1.0, seed=1,
    )
    sim_ex = E.Simulation(cfg_ex)
    _place_two_agents(sim_ex, (0, 0, 0), (1, 0, 0, 0), (0, 0, 2.5), (1, 0, 0, 0))
    sim_ex.step()  # frame 1: bind -> es (arms w_rx at t=3, w_rel at t=6)
    assert sim_ex.node_id[0] == "es"
    sim_ex.step()  # frame 2
    sim_ex.step()  # frame 3: w_rx fires -> pool exhausted!
    assert any("exhausted" in w.lower() for w in sim_ex.warnings)
    # Timers MUST NOT be cleared / stuck at inf!
    assert math.isfinite(float(sim_ex.wait_deadline_ns[0]))
    # Advance to frame 6: competing w_rel fires and releases S cleanly!
    for _ in range(3):
        sim_ex.step()
    assert sim_ex.node_id[0] == "free"
    assert sim_ex.anchor_of[1] == -1
    assert sim_ex.active[1]  # mass conserved!

    # --- Part B: preview_initial_placement exposes molarity_mM_by_uid without overwriting same names ---
    c1 = S.CastSpec(
        name="Ligand", puppet_id="p1", count=4, max_instances=4,
        pose_uids=("p0",), beads_per_pose=(np.zeros((1, 3)),),
        bead_radius_nm=0.8, hydro_radius_nm=1.5, cast_uid=101,
    )
    c2 = S.CastSpec(
        name="Ligand", puppet_id="p2", count=6, max_instances=6,
        pose_uids=("p0",), beads_per_pose=(np.zeros((1, 3)),),
        bead_radius_nm=0.8, hydro_radius_nm=1.5, cast_uid=202,
    )
    c3 = S.CastSpec(
        name="Enzyme", puppet_id="p3", count=2, max_instances=2,
        pose_uids=("p0",), beads_per_pose=(np.zeros((1, 3)),),
        bead_radius_nm=1.0, hydro_radius_nm=2.0, cast_uid=0,
    )
    cfg_mol = S.SimConfig(
        cast=(c1, c2, c3),
        box=S.BoxSpec(size_nm=(24.0, 24.0, 24.0)),
        frames=3, seed=5,
    )
    prev = E.preview_initial_placement(cfg_mol)
    # Backwards-compatible 7-tuple unpacking still works!
    pos, rot, ok, msg, vol, mol_by_type, fill = prev
    assert ok and pos.shape == (12, 3)
    assert hasattr(prev, "molarity_mM_by_uid")
    by_uid = prev.molarity_mM_by_uid
    denom = E.AVOGADRO_PER_NM3_MM * (24.0 ** 3)
    assert by_uid[101] == pytest.approx(4.0 / denom, rel=1e-6)
    assert by_uid[202] == pytest.approx(6.0 / denom, rel=1e-6)
    assert len(by_uid) == 3
    assert sum(by_uid.values()) == pytest.approx(12.0 / denom, rel=1e-6)
    # Same-named types accumulate in molarity_mM_by_type rather than overwriting!
    assert mol_by_type["Ligand"] == pytest.approx(10.0 / denom, rel=1e-6)
    assert mol_by_type["Enzyme"] == pytest.approx(2.0 / denom, rel=1e-6)

