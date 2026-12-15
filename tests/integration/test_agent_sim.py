"""End-to-end Blender integration tests for ProteinBlender Agent Simulation.

Covers M1 (ADK articulation, oriented box containment, seed & handler-free parity),
M2 (1EFU crystal settle RMSD, worst-case 0.95x settle, rigid bound diffusion, release,
near-misses, obstruction, occupancy, wait estimation, render parity across styles,
persistent original materials across save/reopen, and hidden-ligand exclusion),
M3 (EcoRV 1RVA/1RVC duplex split cleavage, normal/flipped/Hold zero-jump continuity,
dimer invariance, forward/backward scrub visibility, and post-release diffusion),
transactional 3D Dock Edit + DP2 Whole Protein selection redirection, and atomic
rebake rollback, ownership-safe Clear, DP1 outliner visibility, staleness signatures,
and Brain / undo contracts.

Ground-truth crystal coordinates are parsed independently from bundled fixtures in
``tests/data/`` via biotite — never from ``agent_sim/geometry.py``.
"""

from __future__ import annotations

import gzip
import json
import math
import subprocess
from contextlib import contextmanager

import bpy
import numpy as np
import pytest
from mathutils import Euler, Matrix, Quaternion, Vector

import helpers as H

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Fixtures & shared independent helpers
# ---------------------------------------------------------------------------

@pytest.fixture
def no_thumbnails(monkeypatch):
    """Skip slow 512x512 pose-library thumbnail renders in tests that check physics/state."""
    from proteinblender.core import pose_thumbnail
    from proteinblender.panels import pose_library_panel

    monkeypatch.setattr(pose_library_panel, "capture_pose_preview", lambda context, pose: False)
    monkeypatch.setattr(pose_thumbnail, "capture_pose_thumbnail", lambda context, pose, resolution=512: False)


@pytest.fixture
def restore_render_and_lighting(scene):
    """Restore render engine, compositor, lighting, and view settings after visual tests."""
    prev_engine = scene.render.engine
    prev_world = scene.world
    prev_film = scene.render.film_transparent
    prev_comp = scene.compositing_node_group
    prev_use_comp = scene.render.use_compositing
    prev_res = (scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage)
    prev_cam = scene.camera
    prev_display = {
        k: getattr(scene.view_settings, k)
        for k in ("view_transform", "look", "exposure", "gamma")
    }
    prev_passes = {vl.name: vl.use_pass_z for vl in scene.view_layers}
    yield
    from proteinblender.core.illustration_outline import restore as restore_outline
    from proteinblender.core.lighting import _illustration_display

    restore_outline(scene)
    _illustration_display(bpy.context, False, False, False)
    scene.compositing_node_group = prev_comp
    scene.render.use_compositing = prev_use_comp
    scene.render.engine = prev_engine
    scene.world = prev_world
    scene.render.film_transparent = prev_film
    scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage = prev_res
    scene.camera = prev_cam
    for k, v in prev_display.items():
        setattr(scene.view_settings, k, v)
    for vl in scene.view_layers:
        vl.use_pass_z = prev_passes.get(vl.name, False)


def _biotite_pdb_cas_nm(filename: str, chain_id: str) -> dict[int, np.ndarray]:
    """Independently parse amino-acid Cα coordinates (nm) for ``chain_id`` via biotite."""
    import biotite.structure as struc
    import biotite.structure.io.pdb as pdb

    path = H.data_path(filename)
    if filename.endswith(".gz"):
        with gzip.open(path, "rt") as handle:
            arr = pdb.PDBFile.read(handle).get_structure(model=1)
    else:
        arr = pdb.PDBFile.read(path).get_structure(model=1)
    chain = arr[arr.chain_id == chain_id]
    names = np.char.strip(chain.atom_name.astype(str))
    mask = (np.char.upper(names) == "CA") & struc.filter_amino_acids(chain)
    # Angstrom -> nm (1 nm = 10 A)
    return {
        int(res_id): np.asarray(xyz, dtype=np.float64) * 0.1
        for res_id, xyz in zip(chain.res_id[mask], chain.coord[mask])
    }


def _kabsch_fit(mobile: np.ndarray, target: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Rigid Kabsch fit returning ``(R, t)`` such that ``mobile @ R.T + t ≈ target``."""
    mobile = np.asarray(mobile, dtype=np.float64)
    target = np.asarray(target, dtype=np.float64)
    assert mobile.shape == target.shape and len(mobile) >= 3
    cm = mobile.mean(axis=0)
    ct = target.mean(axis=0)
    pm = mobile - cm
    pt = target - ct
    u, _s, vt = np.linalg.svd(pm.T @ pt)
    r = vt.T @ u.T
    if np.linalg.det(r) < 0.0:
        vt[-1, :] *= -1.0
        r = vt.T @ u.T
    t = ct - cm @ r.T
    return r, t


def _rmsd(a: np.ndarray, b: np.ndarray) -> float:
    diff = np.asarray(a, dtype=np.float64) - np.asarray(b, dtype=np.float64)
    return float(np.sqrt(np.mean(np.sum(diff ** 2, axis=1))))


def _descendants(root) -> list:
    out = []
    stack = list(root.children)
    while stack:
        obj = stack.pop(0)
        out.append(obj)
        stack.extend(obj.children)
    return out


def _baked_roots(scene, cast_uid: int | None = None) -> list:
    """Return baked simulation instance roots sorted by ``pb_sim_instance_idx``."""
    out_coll = scene.pb_agent_sim.output_collection
    if out_coll is None:
        return []
    roots = []
    for obj in out_coll.all_objects:
        if obj.parent is not None:
            continue
        if "pb_sim_cast_uid" not in obj or "pb_sim_instance_idx" not in obj:
            continue
        if cast_uid is not None and int(obj["pb_sim_cast_uid"]) != int(cast_uid):
            continue
        roots.append(obj)
    roots.sort(key=lambda o: int(o["pb_sim_instance_idx"]))
    return roots


def _baked_root_cas_nm(root) -> dict[int, np.ndarray]:
    """Read baked Cα world positions (nm) directly from frozen Spheres PointCloud data."""
    bpy.context.view_layer.update()
    cas: dict[int, np.ndarray] = {}
    for obj in [root] + _descendants(root):
        if obj.type != "POINTCLOUD" or obj.data is None:
            continue
        attrs = obj.data.attributes
        if "position" not in attrs or "res_id" not in attrs or "is_alpha_carbon" not in attrs:
            continue
        n = len(obj.data.points)
        if n == 0:
            continue
        pos = np.empty(n * 3, dtype=np.float64)
        res = np.empty(n, dtype=np.int32)
        is_ca = np.empty(n, dtype=bool)
        attrs["position"].data.foreach_get("vector", pos)
        attrs["res_id"].data.foreach_get("value", res)
        attrs["is_alpha_carbon"].data.foreach_get("value", is_ca)
        mat = np.array(obj.matrix_world, dtype=np.float64)
        pts_bu = pos.reshape(-1, 3)[is_ca]
        res_ca = res[is_ca]
        if len(pts_bu) == 0:
            continue
        world_nm = (pts_bu @ mat[:3, :3].T + mat[:3, 3]) * 10.0
        for r_id, xyz in zip(res_ca, world_nm):
            cas[int(r_id)] = xyz
    return cas


def _member_world_centroid_nm(member_obj) -> np.ndarray:
    """World centroid (nm) of all frozen mesh/pointcloud geometry under ``member_obj``."""
    chunks = []
    for obj in [member_obj] + _descendants(member_obj):
        data = getattr(obj, "data", None)
        if data is None:
            continue
        pts = None
        if obj.type == "MESH" and len(data.vertices) > 0:
            buf = np.empty(len(data.vertices) * 3, dtype=np.float64)
            data.vertices.foreach_get("co", buf)
            pts = buf.reshape(-1, 3)
        elif obj.type == "POINTCLOUD" and len(data.points) > 0 and "position" in data.attributes:
            buf = np.empty(len(data.points) * 3, dtype=np.float64)
            data.attributes["position"].data.foreach_get("vector", buf)
            pts = buf.reshape(-1, 3)
        if pts is None:
            continue
        mat = np.array(obj.matrix_world, dtype=np.float64)
        chunks.append((pts @ mat[:3, :3].T + mat[:3, 3]) * 10.0)
    if chunks:
        return np.concatenate(chunks, axis=0).mean(axis=0)
    return np.array(member_obj.matrix_world.to_translation(), dtype=np.float64) * 10.0


def _all_baked_points_world_nm(root) -> np.ndarray:
    """World positions (nm) of every vertex/point drawn under ``root``."""
    chunks = []
    for obj in [root] + _descendants(root):
        data = getattr(obj, "data", None)
        if data is None:
            continue
        if obj.type == "MESH" and len(data.vertices) > 0:
            buf = np.empty(len(data.vertices) * 3, dtype=np.float64)
            data.vertices.foreach_get("co", buf)
            pts = buf.reshape(-1, 3)
        elif obj.type == "POINTCLOUD" and len(data.points) > 0 and "position" in data.attributes:
            buf = np.empty(len(data.points) * 3, dtype=np.float64)
            data.attributes["position"].data.foreach_get("vector", buf)
            pts = buf.reshape(-1, 3)
        else:
            continue
        mat = np.array(obj.matrix_world, dtype=np.float64)
        chunks.append((pts @ mat[:3, :3].T + mat[:3, 3]) * 10.0)
    if not chunks:
        return np.zeros((0, 3), dtype=np.float64)
    return np.concatenate(chunks, axis=0)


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


def _place_sim_agents(sim, placements: dict[int, tuple[np.ndarray, np.ndarray]]) -> None:
    """Deterministically position active agents in ``sim`` and rebuild its spatial grid."""
    from proteinblender.agent_sim import engine as E

    sim.grid = E._SpatialGrid(sim.box_size, max(2.0 * sim._max_extent, 2.0), sim.periodic)
    sim._world_cache = [None] * sim.n
    for i in range(sim.n):
        if sim.active[i]:
            if i in placements:
                pos, q = placements[i]
                sim.pos[i] = np.asarray(pos, dtype=np.float64)
                sim.q[i] = E.qnorm(np.asarray(q, dtype=np.float64))
            else:
                sim.pos[i] = np.zeros(3, dtype=np.float64)
                sim.q[i] = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)
            sim.grid.insert(i, sim.pos[i])
        else:
            sim.pos[i] = 0.0
            sim.q[i] = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)


def _feasible_dock_placement(
    config,
    dock_id: str,
    offset_nm: float,
    rot_deg: float,
    *,
    flipped: bool = False,
    anchor_pos: tuple[float, float, float] = (0.0, 0.0, 0.0),
    anchor_q: tuple[float, float, float, float] = (1.0, 0.0, 0.0, 0.0),
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Compute a sterically clear 1v1 anchor/partner placement at exact ``(offset_nm, rot_deg)``.

    Pulls the partner outward along the dock separation vector and chooses the
    rotation axis giving the lowest anchor-partner excess bead overlap so the
    starting placement is genuinely non-clashing and physically reachable.
    """
    from proteinblender.agent_sim import engine as E

    dock = config.docks[dock_id]
    cdock = E._compile_dock(dock_id, dock)
    pos_a = np.asarray(anchor_pos, dtype=np.float64)
    q_a = E.qnorm(np.asarray(anchor_q, dtype=np.float64))

    q_target_rel = cdock.rel_quat_flipped if flipped else cdock.rel_quat
    q_target = E.qnorm(E.qmul(q_a, q_target_rel))
    target_patch_local = cdock.patch_target_local_flipped if flipped else cdock.patch_target_local
    world_patch_target = pos_a + E.qrot(q_a, target_patch_local)

    # Candidate outward shift directions (away from anchor center / patch).
    rel_dir = E.qrot(q_a, cdock.rel_pos)
    rel_norm = float(np.linalg.norm(rel_dir))
    out_dir = rel_dir / rel_norm if rel_norm > 1e-6 else np.array([1.0, 0.0, 0.0])
    ref = np.array([0.0, 0.0, 1.0]) if abs(out_dir[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
    t1 = np.cross(out_dir, ref)
    t1 /= np.linalg.norm(t1)
    t2 = np.cross(out_dir, t1)

    shift_dirs = [
        out_dir,
        (out_dir + 0.35 * t1) / np.linalg.norm(out_dir + 0.35 * t1),
        (out_dir - 0.35 * t1) / np.linalg.norm(out_dir - 0.35 * t1),
        (out_dir + 0.35 * t2) / np.linalg.norm(out_dir + 0.35 * t2),
        (out_dir - 0.35 * t2) / np.linalg.norm(out_dir - 0.35 * t2),
    ]
    rot_axes = [
        out_dir, -out_dir, t1, -t1, t2, -t2,
        np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]),
    ]

    a_cast = config.cast[dock.anchor_type]
    p_cast = config.cast[dock.partner_type]
    a_start = E._resolve_start_pose_index(a_cast, len(a_cast.beads_per_pose))
    p_start = E._resolve_start_pose_index(p_cast, len(p_cast.beads_per_pose))
    wb_a = pos_a + a_cast.beads_per_pose[a_start] @ E.qmat(q_a).T
    beads_p = p_cast.beads_per_pose[p_start]
    rad_a = float(a_cast.bead_radius_nm)
    rad_p = float(p_cast.bead_radius_nm)
    base_ov = float(dock.baseline_overlap_nm)

    best = None
    best_ov = math.inf
    for s_dir in shift_dirs:
        for axis in rot_axes:
            q_p = E.qnorm(E.qmul(E.qaxis_angle(axis, math.radians(rot_deg)), q_target))
            pos_p = world_patch_target + s_dir * offset_nm - E.qrot(q_p, cdock.patch_partner)
            wb_p = pos_p + beads_p @ E.qmat(q_p).T
            ov = E._pair_excess_overlap(wb_a, rad_a, wb_p, rad_p, base_ov, None, None)
            if ov < best_ov:
                best_ov = ov
                best = (pos_a, q_a, pos_p, q_p)
                if ov <= 1e-6:
                    return best
    assert best is not None
    return best


@contextmanager
def _override_initial_placement(
    monkeypatch,
    placements: dict[int, tuple[np.ndarray, np.ndarray]],
    *,
    trigger_t0_proximity: bool = False,
):
    """Temporarily replace ``engine.Simulation.place_initial`` with exact placements.

    When ``trigger_t0_proximity=True``, evaluates proximity once at exact ``t=0``
    right after ``_initialize_brains`` so a boundary placement (e.g. exact 0.95x
    worst-case offset/angle) is scored before the first random Brownian step can
    kick it across the tolerance cliff.
    """
    from proteinblender.agent_sim import engine as E

    def _custom_place(self):
        _place_sim_agents(self, placements)

    orig_init_brains = E.Simulation._initialize_brains

    def _init_and_eval(self):
        orig_init_brains(self)
        if trigger_t0_proximity:
            self._evaluate_proximities(0.0, self.ns_per_frame / max(self._substeps, 1), 0.0)

    with monkeypatch.context() as mp:
        mp.setattr(E.Simulation, "place_initial", _custom_place)
        if trigger_t0_proximity:
            mp.setattr(E.Simulation, "_initialize_brains", _init_and_eval)
        yield


def _set_molecule_style(mol_id: str, style: str) -> None:
    res = bpy.ops.proteinblender.edit_protein_visuals(
        "EXEC_DEFAULT", item_id=mol_id, vs_style=style,
    )
    assert res == {"FINISHED"}, f"failed setting style {style!r} on {mol_id!r}"
    bpy.context.view_layer.update()


def _mat_close(a: Matrix, b: Matrix, tol: float = 1e-4) -> bool:
    return all(abs(a[r][c] - b[r][c]) <= tol for r in range(4) for c in range(4))


# ---------------------------------------------------------------------------
# 1. M1: ADK articulation, 1AKE crystal RMSD, oriented box, seed & handler parity
# ---------------------------------------------------------------------------

def test_wait_modes_keep_saved_values_and_default_to_a_bounded_range():
    tree = bpy.data.node_groups.new("Wait labels", "PBBrainTree")
    wait = tree.nodes.new("PBNodeWait")
    modes = wait.bl_rna.properties["wait_mode"].enum_items
    assert {m.identifier: (m.value, m.name) for m in modes if m.identifier} == {
        "HALF_LIFE": (0, "Exponential"), "FIXED": (1, "Fixed"), "RANDOM": (2, "Random")}
    assert (wait.wait_mode, wait.wait_min_frames, wait.wait_max_frames) == ("RANDOM", 1, 40)
    # Older files may have no explicit mode at all.
    wait.property_unset("wait_mode")
    assert wait.wait_mode == "HALF_LIFE"
    wait.wait_frames = 7.5
    wait.wait_mode = "RANDOM"
    wait.wait_min_frames = 50
    assert (wait.wait_min_frames, wait.wait_max_frames) == (50, 50)
    wait.wait_max_frames = 8
    assert (wait.wait_min_frames, wait.wait_max_frames) == (8, 8)
    wait.wait_min_frames = 0
    assert wait.wait_min_frames == 1
    wait.wait_mode = "FIXED"
    assert wait.wait_frames == 7.5


def test_wait_controls_fit_legacy_width_and_follow_mode(scene):
    tree = bpy.data.node_groups.new("Wait controls", "PBBrainTree")
    wait = tree.nodes.new("PBNodeWait")
    wait.width = 140  # saved width before Random ranges
    scene.pb_agent_sim.chemistry_clock_enabled = True
    scene.pb_agent_sim.chemistry_ms_per_frame = 1
    controls, labels = {}, []

    class Layout:
        def column(self, **kw):
            return self

        def prop(self, node, prop, text):
            controls[prop] = text

        def label(self, text, **kw):
            labels.append(text)

    wait.draw_buttons(bpy.context, Layout())
    assert set(controls) == {"wait_mode", "wait_min_frames", "wait_max_frames"}
    assert "1\u201340 ms" in labels
    wait.property_unset("wait_mode")
    controls.clear()
    labels.clear()
    wait.draw_buttons(bpy.context, Layout())
    assert controls == {"wait_mode": "", "wait_frames": "Median"}
    assert "40 ms" in labels and any("17.3" in label for label in labels)


def test_random_wait_bake_and_staleness(scene, no_thumbnails):
    """Both range endpoints affect real transitions, and only active inputs invalidate a bake."""
    from proteinblender.agent_sim import bake, brain_tree, examples

    examples.load_example(bpy.context, "ADK")
    sim = scene.pb_agent_sim
    sim.frame_start, sim.frames, sim.seed = 7, 40, 37
    cast = sim.cast[0]
    cast.count = 3
    cast.mobility = cast.tumbling = 0
    tree = cast.brain
    for node in tree.nodes:
        if node.bl_idname == "PBNodePose":
            node.blend_frames = 0
        elif node.bl_idname == "PBNodeWait":
            assert node.wait_mode == "RANDOM"
            assert node.wait_min_frames > 8  # let the example's pose blend finish
            node.wait_min_frames, node.wait_max_frames = 2, 4
    assert bpy.ops.pb_sim.simulate() == {"FINISHED"}
    timelines = json.loads(sim.node_timeline_json)
    assert len(timelines) == 3
    times = [[frame for frame, _ in copy["runs"]] for copy in timelines.values()]
    assert all(t[0] == 7 and t[-1] >= 43 for t in times)
    assert {b - a for t in times for a, b in zip(t, t[1:])} == {2, 3, 4}
    assert len({tuple(t) for t in times}) == 3
    assert bpy.ops.pb_sim.simulate() == {"FINISHED"}
    assert json.loads(sim.node_timeline_json) == timelines

    wait = next(n for n in tree.nodes if n.bl_idname == "PBNodeWait")
    wait.wait_frames = 0  # hidden when Random
    assert not brain_tree.validate_brain_tree(scene, cast)
    assert brain_tree.bake_stale_state(scene) == brain_tree.STALE_CURRENT
    wait.wait_min_frames = 3
    assert brain_tree.bake_stale_state(scene) == brain_tree.STALE_STALE
    wait.wait_min_frames = 2
    wait.wait_max_frames = 5
    assert brain_tree.bake_stale_state(scene) == brain_tree.STALE_STALE
    wait.wait_mode = "FIXED"
    assert any("zero time" in p for p in brain_tree.validate_brain_tree(scene, cast))
    wait.wait_frames = 8
    sig = bake.compute_signature(scene)
    wait.wait_max_frames = 10
    assert sig == bake.compute_signature(scene)


def test_wait_exit_shares_include_ties_and_mixed_modes():
    from proteinblender.agent_sim import brain_tree

    tree = bpy.data.node_groups.new("Competing waits", "PBBrainTree")
    for kind, name in (("Pose", "Start"), ("Wait", "A"), ("Wait", "B")):
        tree.nodes.new("PBNode" + kind).name = name
    start, a, b = (tree.nodes[name] for name in ("Start", "A", "B"))
    for wait in (a, b):
        wait.label = wait.name
        tree.links.new(start.outputs[0], wait.inputs[0])
    a.wait_min_frames, a.wait_max_frames = 1, 2
    b.wait_mode, b.wait_frames = "FIXED", 2
    # A wins on 1 and shares 2 equally.
    assert "A 75%" in brain_tree.exit_share_text(start)
    a.wait_max_frames = 3
    b.wait_mode = "RANDOM"
    b.wait_min_frames, b.wait_max_frames = 2, 4
    # Nine equally likely pairs give A six outright wins plus two half-wins.
    assert "A 78%" in brain_tree.exit_share_text(start)
    b.wait_mode, b.wait_frames = "HALF_LIFE", 1
    # B survives for A's three possible delays with probabilities 1/2, 1/4 and 1/8.
    assert "A 29%" in brain_tree.exit_share_text(start)
    b.wait_mode, b.wait_frames = "FIXED", 2.5
    assert "A 67%" in brain_tree.exit_share_text(start)
    b.wait_frames = 2
    c = tree.nodes.new("PBNodeWait")
    c.wait_mode, c.wait_frames, c.label = "FIXED", 2, "C"
    tree.links.new(tree.nodes["Start"].outputs[0], c.inputs[0])
    # A wins on 1, shares a three-way tie on 2 and loses on 3.
    text = brain_tree.exit_share_text(tree.nodes["Start"])
    assert all(s in text for s in ("A 44%", "B 28%", "C 28%")), text


def test_fixed_wait_loop_on_baked_copy_and_follow_agent(scene, no_thumbnails):
    """Start on frame 1, close after 12 frames and go back after 8 more."""
    from proteinblender.agent_sim import brain_tree, examples

    examples.load_example(bpy.context, "ADK")
    sim = scene.pb_agent_sim
    sim.frame_start, sim.frames = 1, 36
    cast = sim.cast[0]
    cast.count = 1
    cast.mobility = cast.tumbling = 0
    tree = cast.brain
    poses = {}
    for node in tree.nodes:
        if node.bl_idname == "PBNodePose":
            node.blend_frames = 0
            poses["open" if node.start_here else "closed"] = node.node_id
        elif node.bl_idname == "PBNodeWait":
            node.wait_mode = "FIXED"
            node.wait_frames = {"Wait to Close": 12, "Wait to Open": 8}[node.label]

    assert bpy.ops.pb_sim.simulate() == {"FINISHED"}
    root, = _baked_roots(scene)
    assert bpy.ops.pb_sim.follow_agent(action="PICK", agent=root.name) == {"FINISHED"}
    samples = {}
    for frame, expected in [(1, "open"), (12, "open"), (13, "closed"), (20, "closed"),
                            (21, "open"), (33, "closed"), (12, "open")]:
        scene.frame_set(frame)
        assert tree.get(brain_tree.KEY_FOLLOW) == poses[expected], frame
        local = np.array([child.matrix_local for child in root.children])
        if expected in samples:
            np.testing.assert_allclose(local, samples[expected], atol=1e-5)
        else:
            samples[expected] = local
    assert not np.allclose(samples["open"], samples["closed"])


def test_m1_adk_articulation_box_and_seed(scene, sm, no_thumbnails):
    """ADK (4AKE/1AKE): <0.1 nm Closed LID Cα RMSD, smooth mid-blend articulation,
    identical same-seed F-curves, handler-free playback parity, and rotated/translated
    rectangular box containment + Frame-1 Start-pose safety."""
    from proteinblender.agent_sim import examples, props

    msg = examples.load_example(bpy.context, "ADK")
    assert "4AKE/1AKE" in msg, f"ADK example did not use bundled 1ake.pdb: {msg}"

    # Switch 4AKE to Spheres so baked frozen PointClouds carry exact per-atom Cα coordinates.
    mol_id = next(iter(sm.molecules.keys()))
    _set_molecule_style(mol_id, "spheres")

    s = props.settings(scene)
    assert len(s.cast) == 1
    adk_cast = s.cast[0]
    adk_uid = int(adk_cast.uid)
    adk_cast.count = 4
    tree = adk_cast.brain
    assert tree is not None

    # Use crisp deterministic timing so every copy rests in Open, blends smoothly,
    # and rests in Closed (Wait to Open > blend_frames so Closed actually completes!).
    for node in tree.nodes:
        if node.bl_idname == "PBNodeWait":
            node.wait_mode = "FIXED"
            node.wait_frames = 6.0 if "Close" in (node.label or "") else 16.0
        elif node.bl_idname == "PBNodePose":
            node.blend_frames = 6

    # Configure translated & rotated non-uniform rectangular Simulation Box (22 x 18 x 26 nm, 35°).
    s.box_uniform = False
    s.box_size_nm = (22.0, 18.0, 26.0)
    s.box.location = Vector((0.7, -0.5, 0.4))  # (7, -5, 4) nm
    s.box.rotation_euler = Euler((math.radians(15.0), math.radians(-10.0), math.radians(35.0)), "XYZ")
    props.sync_box_from_props(scene)
    bpy.context.view_layer.update()

    s.frame_start = 1
    s.frames = 36
    s.ns_per_frame = 0.5
    s.seed = 42

    from proteinblender.agent_sim import bake

    result = bake.simulate(bpy.context)
    roots = _baked_roots(scene, adk_uid)
    assert len(roots) == 4

    # 1a. Oriented rectangular box containment at EVERY frame + Frame-1 Start-pose safety.
    box_loc = s.box.matrix_world.to_translation().copy()
    box_rot_inv = s.box.matrix_world.to_quaternion().normalized().inverted()
    half_nm = np.array([11.0, 9.0, 13.0], dtype=np.float64)

    for f in range(1, s.frames + 1):
        scene.frame_set(f)
        for root in roots:
            local_nm = np.array(box_rot_inv @ (root.matrix_world.to_translation() - box_loc)) * 10.0
            assert np.all(np.abs(local_nm) < half_nm), (
                f"frame {f} root {root.name} escaped oriented box: local_nm={local_nm} vs half={half_nm}"
            )

    # Frame-1 Start-pose wall & neighbor safety (read actual baked geometry points!).
    scene.frame_set(1)
    bpy.context.view_layer.update()
    f1_pts_local = []
    for root in roots:
        pts_w = _all_baked_points_world_nm(root)
        assert len(pts_w) > 100
        rot_inv_np = np.array(box_rot_inv.to_matrix(), dtype=np.float64)
        pts_l = (pts_w - np.array(box_loc) * 10.0) @ rot_inv_np.T
        # All atoms lie within box + small bead-surface margin (no wall clipping!).
        assert np.all(np.abs(pts_l) <= half_nm + 0.35), (
            f"Frame-1 Start pose clipped oriented box wall: max={np.abs(pts_l).max(axis=0)} vs {half_nm}"
        )
        f1_pts_local.append(pts_l)
    # Pairwise Frame-1 Start-pose neighbor separation check (centroids well separated).
    for i in range(len(roots)):
        for j in range(i + 1, len(roots)):
            sep = float(np.linalg.norm(f1_pts_local[i].mean(axis=0) - f1_pts_local[j].mean(axis=0)))
            assert sep > 1.5, f"Frame-1 Start pose copies {i} & {j} overlapped (centroid sep {sep:.2f} nm)"

    # 1b. Member-to-controller local matrix changes across Open -> mid-blend -> Closed.
    # Find an instance with clean resting Open, mid-blend (0.25 <= u <= 0.75), and resting Closed frames.
    chosen_inst = None
    f_open = f_mid = f_closed = None
    for inst_i in range(len(roots)):
        opens = [f for f in range(s.frames) if int(result.pose_index[f, inst_i]) == 0 and int(result.pose_blend_from[f, inst_i]) < 0]
        mids = [
            f for f in range(s.frames)
            if int(result.pose_blend_from[f, inst_i]) == 0
            and int(result.pose_index[f, inst_i]) == 1
            and 0.25 <= float(result.pose_blend_u[f, inst_i]) <= 0.75
        ]
        closeds = [f for f in range(s.frames) if int(result.pose_index[f, inst_i]) == 1 and int(result.pose_blend_from[f, inst_i]) < 0]
        if opens and mids and closeds:
            chosen_inst = inst_i
            f_open = 1 + opens[0]
            f_mid = 1 + mids[len(mids) // 2]
            f_closed = 1 + closeds[0]
            break
    assert chosen_inst is not None, "no ADK copy completed an Open -> mid-blend -> Closed transition"

    root0 = roots[chosen_inst]
    members0 = [ch for ch in root0.children]
    assert len(members0) >= 2, f"expected split ADK domains as baked members, got {len(members0)}"

    def _member_locals(frame: int) -> list[tuple[Vector, Quaternion]]:
        scene.frame_set(frame)
        bpy.context.view_layer.update()
        out = []
        r_inv = root0.matrix_world.inverted()
        for m in members0:
            rel = r_inv @ m.matrix_world
            out.append((rel.to_translation().copy(), rel.to_quaternion().normalized()))
        return out

    loc_open = _member_locals(f_open)
    loc_mid = _member_locals(f_mid)
    loc_closed = _member_locals(f_closed)

    moved_member = None
    for m_idx in range(len(members0)):
        ang_oc = math.degrees(loc_open[m_idx][1].rotation_difference(loc_closed[m_idx][1]).angle)
        dist_oc = float((loc_open[m_idx][0] - loc_closed[m_idx][0]).length) * 10.0
        if ang_oc > 10.0 or dist_oc > 0.2:
            moved_member = m_idx
            ang_om = math.degrees(loc_open[m_idx][1].rotation_difference(loc_mid[m_idx][1]).angle)
            ang_mc = math.degrees(loc_mid[m_idx][1].rotation_difference(loc_closed[m_idx][1]).angle)
            assert 2.0 < ang_om < ang_oc - 1.0, (
                f"mid-blend rotation not strictly intermediate: open->mid={ang_om:.2f}°, open->closed={ang_oc:.2f}°"
            )
            assert 2.0 < ang_mc < ang_oc - 1.0, (
                f"mid-blend rotation not smooth to end: mid->closed={ang_mc:.2f}°, open->closed={ang_oc:.2f}°"
            )
            # Monotonic triangle check: open->mid + mid->closed ≈ open->closed (slerp geodesic!).
            assert abs((ang_om + ang_mc) - ang_oc) < 1.5, (
                f"mid-blend deviated from slerp geodesic: {ang_om:.2f} + {ang_mc:.2f} vs {ang_oc:.2f}"
            )
    assert moved_member is not None, "no member-to-controller local matrix changed between Open and Closed poses"

    # 1c. Independent 1AKE crystal ground truth: baked Closed LID domain Cα RMSD < 0.1 nm!
    # Superpose on ADK's rigid CORE (residues 1-29, 60-118, 161-214 — excluding the mobile
    # AMP-binding NMP domain 30-59 and the LID domain 119-160).
    ref_1ake_cas = _biotite_pdb_cas_nm("1ake.pdb", "A")
    scene.frame_set(f_open)
    open_cas = _baked_root_cas_nm(root0)
    scene.frame_set(f_closed)
    baked_cas = _baked_root_cas_nm(root0)
    common_res = sorted(set(baked_cas) & set(ref_1ake_cas))
    core_res = [r for r in common_res if r < 30 or (60 <= r < 119) or r > 160]
    lid_res = [r for r in common_res if 119 <= r <= 160]
    assert len(core_res) >= 120 and len(lid_res) >= 35, (len(core_res), len(lid_res))

    # First prove Open really is far from 1AKE (> 1.0 nm) so closure is non-vacuous!
    r_open_core, t_open_core = _kabsch_fit(
        np.array([open_cas[r] for r in core_res]),
        np.array([ref_1ake_cas[r] for r in core_res]),
    )
    open_lid_rmsd = _rmsd(
        np.array([open_cas[r] for r in lid_res]) @ r_open_core.T + t_open_core,
        np.array([ref_1ake_cas[r] for r in lid_res]),
    )
    assert open_lid_rmsd > 1.0, f"Open pose LID was not open ({open_lid_rmsd:.3f} nm)"

    core_baked = np.array([baked_cas[r] for r in core_res])
    core_ref = np.array([ref_1ake_cas[r] for r in core_res])
    r_core, t_core = _kabsch_fit(core_baked, core_ref)

    lid_baked_aligned = np.array([baked_cas[r] for r in lid_res]) @ r_core.T + t_core
    lid_ref = np.array([ref_1ake_cas[r] for r in lid_res])
    lid_rmsd_nm = _rmsd(lid_baked_aligned, lid_ref)
    assert lid_rmsd_nm < 0.1, f"Baked ADK Closed LID Cα RMSD after CORE fit = {lid_rmsd_nm:.4f} nm (>= 0.1 nm)"

    # 1d. Handler-free playback parity: removing ALL frame_change_post handlers changes nothing!
    sample_frames = (1, 10, 16, 28, 36)
    def _sample_world_matrices() -> dict[tuple[int, str], Matrix]:
        snap = {}
        cur_roots = _baked_roots(scene, adk_uid)
        for f in sample_frames:
            scene.frame_set(f)
            bpy.context.view_layer.update()
            for r in cur_roots:
                snap[(f, r.name)] = r.matrix_world.copy()
                for ch in r.children:
                    snap[(f, ch.name)] = ch.matrix_world.copy()
        return snap

    with_handlers = _sample_world_matrices()
    saved_handlers = list(bpy.app.handlers.frame_change_post)
    try:
        bpy.app.handlers.frame_change_post.clear()
        without_handlers = _sample_world_matrices()
    finally:
        bpy.app.handlers.frame_change_post[:] = saved_handlers

    assert set(with_handlers) == set(without_handlers)
    for key in with_handlers:
        assert _mat_close(with_handlers[key], without_handlers[key], tol=1e-6), (
            f"handler-free playback differed at {key}"
        )

    # 1e. Same-seed determinism across rebake (exact F-curve / evaluated transform parity).
    assert bpy.ops.pb_sim.simulate("EXEC_DEFAULT") == {"FINISHED"}
    rebaked = _sample_world_matrices()
    assert set(rebaked) == set(with_handlers)
    for key in with_handlers:
        assert _mat_close(with_handlers[key], rebaked[key], tol=1e-6), (
            f"same-seed rebake differed at {key}"
        )


# ---------------------------------------------------------------------------
# 2. M2: 1EFU near-dock + worst-case 0.95x settle, <0.1 nm RMSD, rigidity, release
# ---------------------------------------------------------------------------

def test_m2_1efu_worst_case_settle_rmsd_and_release(scene, sm, no_thumbnails, monkeypatch):
    """Real 1EFU/1EFC with tight 0.65 nm / 50° dock tolerances: both near-dock AND
    worst-case (0.95x offset/angle) approaches bind, settle to <0.1 nm partner Cα
    RMSD after anchor-only superposition, diffuse rigidly (<1e-3 nm drift), and release
    into independent post-release diffusion."""
    from proteinblender.agent_sim import bake, examples, geometry, props

    msg = examples.load_example(bpy.context, "EFTU")
    assert "1EFU/1EFC" in msg, f"EFTU example did not use bundled 1efc.pdb.gz: {msg}"

    # Switch 1EFU to Spheres so baked frozen PointClouds carry exact per-atom Cα coordinates.
    mol_id = next(iter(sm.molecules.keys()))
    _set_molecule_style(mol_id, "spheres")

    s = props.settings(scene)
    eftu_cast = next(c for c in s.cast if c.name == "EF-Tu")
    efts_cast = next(c for c in s.cast if c.name == "EF-Ts")
    eftu_uid, efts_uid = int(eftu_cast.uid), int(efts_cast.uid)
    eftu_cast.count = 1
    efts_cast.count = 1
    eftu_cast.mobility = 1.0
    eftu_cast.tumbling = 1.0
    efts_cast.mobility = 1.0
    efts_cast.tumbling = 1.0

    # Tighten dock tolerances to 0.65 nm / 50° on both Pose and Proximity node.
    tree = eftu_cast.brain
    assert tree is not None
    dock_pose_uid = ""
    for node in tree.nodes:
        if node.bl_idname == "PBNodeProximity":
            node.capture_offset_nm = 0.65
            node.capture_rotation_deg = 50.0
            dock_pose_uid = node.dock_pose_uid
        elif node.bl_idname == "PBNodeChance":
            node.chance_pct = 100.0
        elif node.bl_idname == "PBNodeWait":
            node.wait_mode = "FIXED"
            node.wait_frames = 14.0
        elif node.bl_idname == "PBNodePose":
            node.blend_frames = 6

    bound_pose = geometry.find_pose_by_uid(scene, dock_pose_uid)
    assert bound_pose is not None
    bound_color = (0.05, 0.85, 0.3, 1.0)
    swatches = [dict(name=t.puppet_name, slot_id=t.slot_id, color=bound_color,
                     enabled=t.puppet_id == efts_cast.puppet_id)
                for t in bound_pose.transforms if t.has_color and not t.is_controller]
    assert any(m["enabled"] for m in swatches) and any(not m["enabled"] for m in swatches)
    pose_index = next(i for i, p in enumerate(scene.pose_library) if p.uid == dock_pose_uid)
    assert bpy.ops.proteinblender.save_pose_color(
        pose_index=pose_index, label="Bound", members=swatches) == {"FINISHED"}
    bound_node = next(n for n in tree.nodes if n.bl_idname == "PBNodePose" and n.pose_uid == dock_pose_uid)
    bound_node.color_choice = bound_pose.color_uid
    for t in bound_pose.transforms:
        if t.puppet_id == efts_cast.puppet_id and t.is_controller:
            t.capture_offset_nm = 0.65
            t.capture_rotation_deg = 50.0

    s.box_size_nm = (28.0, 28.0, 28.0)
    s.frames = 75
    s.ns_per_frame = 0.5
    s.skip_idle_wait = False
    s.seed = 19
    props.sync_box_from_props(scene)

    # Build SimConfig to inspect compiled DockSpec and construct exact placements.
    cfg, meta = bake.build_sim_config(bpy.context)
    try:
        assert len(cfg.docks) == 1
        dock_id = next(iter(cfg.docks))
        dock_spec = cfg.docks[dock_id]
        assert dock_spec.capture_offset_nm == pytest.approx(0.65)
        assert dock_spec.capture_rotation_deg == pytest.approx(50.0)

        near_pos_a, near_q_a, near_pos_p, near_q_p = _feasible_dock_placement(
            cfg, dock_id, offset_nm=0.20, rot_deg=12.0,
        )
        wc_pos_a, wc_q_a, wc_pos_p, wc_q_p = _feasible_dock_placement(
            cfg, dock_id, offset_nm=0.95 * 0.65, rot_deg=0.95 * 50.0,
        )
    finally:
        geometry.release_frozen_datablocks(meta["frozen_datablocks"])

    # Independent crystal ground truth from 1efu.pdb.gz (Chain A = EF-Tu, Chain B = EF-Ts).
    ref_tu = _biotite_pdb_cas_nm("1efu.pdb.gz", "A")
    ref_ts = _biotite_pdb_cas_nm("1efu.pdb.gz", "B")

    for label, placement, exact_t0 in (
        ("near_dock", {0: (near_pos_a, near_q_a), 1: (near_pos_p, near_q_p)}, False),
        ("worst_case_095", {0: (wc_pos_a, wc_q_a), 1: (wc_pos_p, wc_q_p)}, True),
    ):
        with _override_initial_placement(monkeypatch, placement, trigger_t0_proximity=exact_t0):
            result = bake.simulate(bpy.context)

        binds = [e for e in result.events if e.kind == "BIND"]
        releases = [e for e in result.events if e.kind == "RELEASE"]
        assert len(binds) >= 1, f"[{label}] expected BIND, events={[e.kind for e in result.events]}"
        if exact_t0:
            assert binds[0].offset_nm == pytest.approx(0.95 * 0.65, abs=1e-3)
            assert binds[0].rotation_deg == pytest.approx(0.95 * 50.0, abs=0.2)
        assert len(releases) >= 1, f"[{label}] expected RELEASE after residence wait"

        f_bind = int(binds[0].frame)
        f_release = int(releases[0].frame)
        # Zero SETTLE_BLOCKED during binding or bound complex lifetime (post-release unbound opening
        # may legitimately wait a frame for the just-released partner to diffuse clear).
        pre_rel_blocked = [
            e for e in result.events
            if e.kind == "SETTLE_BLOCKED" and (e.partner >= 0 or e.frame < f_release)
        ]
        assert not pre_rel_blocked, f"[{label}] unexpected SETTLE_BLOCKED: {[e.reason for e in pre_rel_blocked]}"
        assert f_release > f_bind + 10, (f_bind, f_release)

        # Pick a frame strictly after settle+blend finishes and before release.
        bound_pose_idx = int(result.pose_index[f_release - 1, 0])
        settled_frames = [
            f for f in range(f_bind + 1, f_release)
            if int(result.partner_of[f, 1]) == 0
            and int(result.pose_index[f, 0]) == bound_pose_idx
            and (int(result.pose_blend_from[f, 0]) < 0 or float(result.pose_blend_u[f, 0]) >= 0.999)
        ]
        # Skip first few frames of settle trajectory so partner has finished seating.
        assert len(settled_frames) >= 4, f"[{label}] too few settled bound frames: {settled_frames}"
        # Use the last 5 frames before release (guaranteed completely settled & diffusing as a complex).
        check_frames = settled_frames[-min(6, len(settled_frames)):]
        settled_frame_scene = 1 + check_frames[-1]

        root_tu = _baked_roots(scene, eftu_uid)[0]
        root_ts = _baked_roots(scene, efts_uid)[0]

        # Only the checked partner switches when the Bound node is reached.
        anchor = [o for o in _descendants(root_tu) if o.type == 'POINTCLOUD']
        partner = [o for o in _descendants(root_ts) if o.type == 'POINTCLOUD']
        assert anchor and partner
        switch = result.color_changes[1][0].frame
        assert f_bind < switch < f_release
        for f in [switch, f_release, switch - 1, switch]:
            scene.frame_set(1 + f)
            assert all((tuple(o.color) == pytest.approx(bound_color)) == (f >= switch) for o in partner)
            assert all(tuple(o.color) != pytest.approx(bound_color) for o in anchor)

        # 2a. Anchor-only superposition onto 1efu Chain A -> partner (EF-Ts) Cα RMSD < 0.1 nm!
        scene.frame_set(settled_frame_scene)
        baked_tu = _baked_root_cas_nm(root_tu)
        baked_ts = _baked_root_cas_nm(root_ts)
        common_tu = sorted(set(baked_tu) & set(ref_tu))
        common_ts = sorted(set(baked_ts) & set(ref_ts))
        assert len(common_tu) >= 300 and len(common_ts) >= 250, (len(common_tu), len(common_ts))

        r_anchor, t_anchor = _kabsch_fit(
            np.array([baked_tu[r] for r in common_tu]),
            np.array([ref_tu[r] for r in common_tu]),
        )
        aligned_ts = np.array([baked_ts[r] for r in common_ts]) @ r_anchor.T + t_anchor
        partner_rmsd_nm = _rmsd(aligned_ts, np.array([ref_ts[r] for r in common_ts]))
        assert partner_rmsd_nm < 0.1, (
            f"[{label}] anchor-superposed EF-Ts Cα RMSD = {partner_rmsd_nm:.4f} nm (>= 0.1 nm)"
        )

        # 2b. Bound pair rigidity while diffusing (< 1e-3 nm inter-root distance drift!).
        bound_dists = []
        tu_positions = []
        for f in check_frames:
            scene.frame_set(1 + f)
            bpy.context.view_layer.update()
            p_tu = root_tu.matrix_world.to_translation().copy()
            p_ts = root_ts.matrix_world.to_translation().copy()
            bound_dists.append(float((p_tu - p_ts).length) * 10.0)
            tu_positions.append(np.array(p_tu, dtype=np.float64) * 10.0)
        drift_nm = max(bound_dists) - min(bound_dists)
        assert drift_nm < 1e-3, f"[{label}] bound pair distance drifted by {drift_nm:.6f} nm"
        # Ensure the bound complex actually diffused during those frames (non-vacuous rigidity!).
        travel_nm = float(np.linalg.norm(tu_positions[-1] - tu_positions[0]))
        assert travel_nm > 0.05, f"[{label}] bound complex did not diffuse ({travel_nm:.4f} nm)"

        # 2c. Independent post-release diffusion: inter-root separation changes after RELEASE.
        post_dists = []
        for f in range(f_release + 1, min(s.frames, f_release + 18)):
            scene.frame_set(1 + f)
            bpy.context.view_layer.update()
            d_nm = float((root_tu.matrix_world.to_translation() - root_ts.matrix_world.to_translation()).length) * 10.0
            post_dists.append(d_nm)
        assert post_dists, f"[{label}] no frames after release to observe diffusion"
        post_drift = max(abs(d - bound_dists[-1]) for d in post_dists)
        assert post_drift > 0.15, (
            f"[{label}] pair did not diffuse independently after release (max delta {post_drift:.4f} nm)"
        )


# ---------------------------------------------------------------------------
# 3. M2: 1EFU near-misses, external obstruction, occupancy & Estimate Wait
# ---------------------------------------------------------------------------

def test_m2_1efu_misses_obstruction_and_occupancy(scene, sm, no_thumbnails):
    """On real 1EFU config: just-outside offset NEAR_MISS, just-outside rotation NEAR_MISS,
    external blocker causing SETTLE_BLOCKED with zero penetration, already-held agent
    blocked from nested A->B->C capture, and positive pb_sim.estimate_wait report."""
    from dataclasses import replace as dc_replace
    from proteinblender.agent_sim import bake, engine as E, examples, geometry, props
    from proteinblender.agent_sim.spec import (
        BrainSpec,
        DockSpec,
        NODE_BIND,
        NODE_POSE,
        NODE_PROXIMITY,
        NodeSpec,
        SETTLE_AUTO,
    )

    examples.load_example(bpy.context, "EFTU")
    s = props.settings(scene)
    eftu_cast = next(c for c in s.cast if c.name == "EF-Tu")
    efts_cast = next(c for c in s.cast if c.name == "EF-Ts")
    eftu_cast.count = 1
    efts_cast.count = 1

    # Tight 0.65 nm / 50° tolerances + 100% capture chance.
    tree = eftu_cast.brain
    dock_pose_uid = ""
    for node in tree.nodes:
        if node.bl_idname == "PBNodeProximity":
            node.capture_offset_nm = 0.65
            node.capture_rotation_deg = 50.0
            dock_pose_uid = node.dock_pose_uid
        elif node.bl_idname == "PBNodeChance":
            node.chance_pct = 100.0
    bound_pose = geometry.find_pose_by_uid(scene, dock_pose_uid)
    for t in bound_pose.transforms:
        if t.puppet_id == efts_cast.puppet_id and t.is_controller:
            t.capture_offset_nm = 0.65
            t.capture_rotation_deg = 50.0

    # Add a 3rd puppet (1ubq) for external obstruction & nested-occupancy tests.
    ub_mid = H.import_local("1ubq.pdb", "1ubq_blocker")
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    ub_chain = next(
        it.item_id for it in scene.outliner_items
        if it.item_type == "CHAIN" and it.parent_id == ub_mid
    )
    for it in scene.outliner_items:
        it.is_selected = (it.item_id == ub_chain)
    assert bpy.ops.proteinblender.create_puppet("EXEC_DEFAULT", puppet_name="Blocker") == {"FINISHED"}
    blocker_pid = next(
        it.item_id for it in scene.outliner_items
        if it.item_type == "PUPPET" and it.name == "Blocker"
    )
    for it in scene.outliner_items:
        it.is_selected = (it.item_id == blocker_pid)
    assert bpy.ops.pb_sim.add_selected_puppets("EXEC_DEFAULT") == {"FINISHED"}
    blocker_cast = next(c for c in s.cast if c.puppet_id == blocker_pid)
    blocker_cast.count = 0
    blocker_cast.mobility = 0.0
    blocker_cast.tumbling = 0.0

    s.box_size_nm = (28.0, 28.0, 28.0)
    s.frames = 30
    s.ns_per_frame = 0.5
    s.skip_idle_wait = False
    props.sync_box_from_props(scene)

    base_cfg, meta = bake.build_sim_config(bpy.context)
    try:
        dock_id = next(iter(base_cfg.docks))
        cdock = E._compile_dock(dock_id, base_cfg.docks[dock_id])
        out_dir = cdock.rel_pos / max(float(np.linalg.norm(cdock.rel_pos)), 1e-6)

        # Zero mobility for deterministic contact -> separation miss probes.
        static_cast = tuple(
            dc_replace(c, mobility=0.0, tumbling=0.0, count=(1 if i < 2 else 0), max_instances=(1 if i < 2 else 0))
            for i, c in enumerate(base_cfg.cast)
        )
        static_cfg = dc_replace(base_cfg, cast=static_cast, frames=6)

        # 3a. Just-outside offset -> NEAR_MISS with plain-English reason mentioning offset.
        # Ensure partner starts within bead contact_gap so CONTACT triggers, with offset > 0.65 nm.
        pos_a, q_a, pos_p_off, q_p_off = _feasible_dock_placement(
            static_cfg, dock_id, offset_nm=0.72, rot_deg=5.0,
        )
        sim_off = E.Simulation(static_cfg)
        _place_sim_agents(sim_off, {0: (pos_a, q_a), 1: (pos_p_off, q_p_off)})
        sim_off.step()
        assert not [e for e in sim_off.events if e.kind == "BIND"], "just-outside offset should NOT bind"
        assert any(e.kind == "CONTACT" for e in sim_off.events), "just-outside offset should enter CONTACT"
        # Pull partner outside outer hysteresis shell so NEAR_MISS is finalized.
        _place_sim_agents(sim_off, {0: (pos_a, q_a), 1: (pos_p_off + out_dir * 6.0, q_p_off)})
        sim_off.step()
        misses_off = [e for e in sim_off.events if e.kind == "NEAR_MISS"]
        assert misses_off, f"expected offset NEAR_MISS, events={[e.kind for e in sim_off.events]}"
        assert "offset" in misses_off[0].reason.lower(), misses_off[0].reason

        # 3b. Just-outside rotation -> NEAR_MISS with reason mentioning rotation.
        pos_a, q_a, pos_p_rot, q_p_rot = _feasible_dock_placement(
            static_cfg, dock_id, offset_nm=0.20, rot_deg=58.0,
        )
        sim_rot = E.Simulation(static_cfg)
        _place_sim_agents(sim_rot, {0: (pos_a, q_a), 1: (pos_p_rot, q_p_rot)})
        sim_rot.step()
        assert not [e for e in sim_rot.events if e.kind == "BIND"], "just-outside rotation should NOT bind"
        _place_sim_agents(sim_rot, {0: (pos_a, q_a), 1: (pos_p_rot + out_dir * 6.0, q_p_rot)})
        sim_rot.step()
        misses_rot = [e for e in sim_rot.events if e.kind == "NEAR_MISS"]
        assert misses_rot, f"expected rotation NEAR_MISS, events={[e.kind for e in sim_rot.events]}"
        assert "rotation" in misses_rot[0].reason.lower(), misses_rot[0].reason

        # 3c. External blocker obstructing settle -> SETTLE_BLOCKED and zero external penetration!
        blocker_cast_list = list(base_cfg.cast)
        blocker_cast_list[0] = dc_replace(blocker_cast_list[0], count=1, max_instances=1, mobility=0.0, tumbling=0.0)
        blocker_cast_list[1] = dc_replace(blocker_cast_list[1], count=1, max_instances=1, mobility=0.0, tumbling=0.0)
        blocker_cast_list[2] = dc_replace(blocker_cast_list[2], count=1, max_instances=1, mobility=0.0, tumbling=0.0)
        blocker_cfg = dc_replace(base_cfg, cast=tuple(blocker_cast_list), frames=12)

        # Place EF-Ts at 0.85x offset along outward direction; park Blocker (idx 2)
        # right at EF-Ts's docked target midpoint so it obstructs the settle sweep without
        # overlapping EF-Ts at t=0.
        pos_a, q_a, pos_p_app, q_p_app = _feasible_dock_placement(
            blocker_cfg, dock_id, offset_nm=0.58, rot_deg=15.0,
        )
        # Park blocker near anchor's dock target (shifted slightly sideways from EF-Ts's start beads).
        blocker_pos = cdock.rel_pos.copy()
        sim_blk = E.Simulation(blocker_cfg)
        # Verify blocker doesn't overlap EF-Ts initially; if it does, shift along dock target center.
        wb_p0 = pos_p_app + blocker_cfg.cast[1].beads_per_pose[0] @ E.qmat(q_p_app).T
        wb_b = blocker_pos + blocker_cfg.cast[2].beads_per_pose[0]
        if E._pair_excess_overlap(
            wb_p0, blocker_cfg.cast[1].bead_radius_nm, wb_b, blocker_cfg.cast[2].bead_radius_nm, 0.0, None, None
        ) > 0.0:
            # Place blocker on the anchor-side of the target dock so it blocks seating without overlapping start!
            blocker_pos = cdock.patch_anchor + (cdock.rel_pos - cdock.patch_anchor) * 0.25
        _place_sim_agents(
            sim_blk,
            {
                0: (pos_a, q_a),
                1: (pos_p_app, q_p_app),
                2: (blocker_pos, np.array([1.0, 0.0, 0.0, 0.0])),
            },
        )
        for _ in range(6):
            sim_blk.step()
            # Assert EF-Ts never penetrated into the external blocker!
            wb_p = sim_blk._world_beads(1)
            wb_blk = sim_blk._world_beads(2)
            # Only check penetration if we started non-overlapping (or verify it never binds into blocker).
            if int(sim_blk.anchor_of[1]) >= 0:
                pen = E._pair_excess_overlap(
                    wb_p, blocker_cfg.cast[1].bead_radius_nm,
                    wb_blk, blocker_cfg.cast[2].bead_radius_nm,
                    0.0, None, None,
                )
                assert pen <= 1e-2, f"bound partner penetrated external blocker by {pen:.4f} nm"

        blocked_evs = [e for e in sim_blk.events if e.kind == "SETTLE_BLOCKED"]
        assert blocked_evs, f"expected SETTLE_BLOCKED from external blocker, got {[e.kind for e in sim_blk.events]}"
        assert not [e for e in sim_blk.events if e.kind == "BIND"], "obstructed settle should not bind"

        # 3d. Already-held agent attempting capture (blocked, no nested A -> B -> C!).
        # Give EF-Ts (type 1) a brain that tries to bind Blocker (type 2), while EF-Tu (type 0)
        # binds EF-Ts (type 1) first.
        bc_dock = DockSpec(
            pose_uid="bc_dock",
            anchor_type=1,
            partner_type=2,
            partner_slot=blocker_pid,
            rel_pos_nm=(0.0, 0.0, 4.0),
            rel_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
            patch_anchor_nm=(0.0, 0.0, 2.0),
            patch_partner_nm=(0.0, 0.0, -2.0),
            capture_offset_nm=0.80,
            capture_rotation_deg=60.0,
        )
        ts_brain = BrainSpec(
            name="EF-Ts Seeker",
            start_node_id="ts_free",
            nodes={
                "ts_free": NodeSpec(node_id="ts_free", kind=NODE_POSE, pose_index=0, outputs=("ts_prox",)),
                "ts_prox": NodeSpec(node_id="ts_prox", kind=NODE_PROXIMITY, dock_id="bc", outputs=("ts_bind", "")),
                "ts_bind": NodeSpec(node_id="ts_bind", kind=NODE_BIND, settle_mode=SETTLE_AUTO, outputs=("ts_bound",)),
                "ts_bound": NodeSpec(node_id="ts_bound", kind=NODE_POSE, pose_index=0),
            },
        )
        nested_cast = list(blocker_cast_list)
        nested_cast[1] = dc_replace(nested_cast[1], brain=ts_brain)
        nested_docks = dict(base_cfg.docks)
        nested_docks["bc"] = bc_dock
        nested_cfg = dc_replace(base_cfg, cast=tuple(nested_cast), docks=nested_docks, frames=24)

        pos_a, q_a, pos_p_near, q_p_near = _feasible_dock_placement(
            nested_cfg, dock_id, offset_nm=0.0, rot_deg=0.0,
        )
        # Place C (idx 2) far away initially so A binds B first, then move C right onto B's dock!
        sim_nest = E.Simulation(nested_cfg)
        _place_sim_agents(
            sim_nest,
            {
                0: (pos_a, q_a),
                1: (pos_p_near, q_p_near),
                2: (np.array([10.0, 10.0, 10.0]), np.array([1.0, 0.0, 0.0, 0.0])),
            },
        )
        for _ in range(10):
            sim_nest.step()
            if int(sim_nest.anchor_of[1]) == 0:
                break
        assert int(sim_nest.anchor_of[1]) == 0, (
            f"EF-Tu must hold EF-Ts before nested-capture check; events={[(e.kind, e.reason) for e in sim_nest.events]}"
        )
        # Now park C right at B's exact bc_dock target!
        c_pos = sim_nest.pos[1] + E.qrot(sim_nest.q[1], np.array([0.0, 0.0, 4.0]))
        c_q = sim_nest.q[1].copy()
        sim_nest.pos[2] = c_pos
        sim_nest.q[2] = c_q
        sim_nest._world_cache[2] = None
        sim_nest.grid.insert(2, c_pos)
        for _ in range(4):
            sim_nest.step()
        assert int(sim_nest.anchor_of[2]) == -1, "already-held EF-Ts illegally captured C (nested A->B->C)!"
        assert len(sim_nest.held_partners[1]) == 0, "held partner must not hold a sub-partner"
    finally:
        geometry.release_frozen_datablocks(meta["frozen_datablocks"])

    # 3e. pb_sim.estimate_wait returns a clean positive wait report on a dense encounter config.
    # Remove blocker from cast and configure a dense 1EFU box with fast orientational sampling.
    assert bpy.ops.pb_sim.remove_cast("EXEC_DEFAULT", cast_uid=blocker_cast.uid) == {"FINISHED"}
    eftu_cast = next(c for c in s.cast if c.name == "EF-Tu")
    efts_cast = next(c for c in s.cast if c.name == "EF-Ts")
    eftu_cast.count = 4
    efts_cast.count = 6
    eftu_cast.mobility = 3.0
    eftu_cast.tumbling = 4.0
    efts_cast.mobility = 3.0
    efts_cast.tumbling = 4.0
    for node in eftu_cast.brain.nodes:
        if node.bl_idname == "PBNodeProximity":
            node.capture_offset_nm = 2.5
            node.capture_rotation_deg = 135.0
        elif node.bl_idname == "PBNodeBind":
            node.max_settle_nm = 3.5
            node.max_settle_deg = 150.0
    bound_pose = geometry.find_pose_by_uid(scene, dock_pose_uid)
    for t in bound_pose.transforms:
        if t.puppet_id == efts_cast.puppet_id and t.is_controller:
            t.capture_offset_nm = 2.5
            t.capture_rotation_deg = 135.0
    s.box_size_nm = (17.0, 17.0, 17.0)
    s.ns_per_frame = 1.5
    s.seed = 1
    props.sync_box_from_props(scene)

    dense_cfg, dense_meta = bake.build_sim_config(bpy.context)
    try:
        est = E.estimate_wait(dense_cfg, trials=4, max_frames=200)
        assert est["hit_fraction"] > 0.0, f"dense encounter config had 0 hits: {est}"
        assert est["median_wait_frames"] is not None and est["median_wait_frames"] > 0.0, est
        assert est["median_wait_ns"] is not None and est["median_wait_ns"] > 0.0, est
        assert "Median wait" in str(est.get("message", "")), est
    finally:
        geometry.release_frozen_datablocks(dense_meta["frozen_datablocks"])

    assert bpy.ops.pb_sim.estimate_wait("EXEC_DEFAULT", trials=4, max_frames=200) == {"FINISHED"}


# ---------------------------------------------------------------------------
# 4. M2: Render parity across styles, PointCloud/material persistence & hidden ligand
# ---------------------------------------------------------------------------

def test_m2_render_parity_styles_materials_and_hidden_ligand(
    scene, sm, tmp_path, no_thumbnails, restore_render_and_lighting,
):
    """Frozen copies across cartoon, surface, spheres (PointCloud), ball_and_stick +
    Illustration outline toggle; persistent OBJECT-linked custom material across fresh
    Blender subprocess reopen; hidden ligand excluded from baked copies; silhouette
    render parity (IoU >= 0.95) at identical world matrix, camera, and lighting."""
    from proteinblender.agent_sim import bake, geometry, props

    # Import compact 1ubq for fast multi-style render parity + custom material roundtrip.
    mid = H.import_local("1ubq.pdb", "1ubq_parity", style="cartoon")
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    chain_row = next(it for it in scene.outliner_items if it.item_type == "CHAIN" and it.parent_id == mid)
    for it in scene.outliner_items:
        it.is_selected = (it.item_id == chain_row.item_id)
    assert bpy.ops.proteinblender.create_puppet("EXEC_DEFAULT", puppet_name="UBQ") == {"FINISHED"}
    ubq_pid = next(it.item_id for it in scene.outliner_items if it.item_type == "PUPPET" and it.name == "UBQ")

    for it in scene.outliner_items:
        it.is_selected = (it.item_id == ubq_pid)
    assert bpy.ops.pb_sim.create_simulation("EXEC_DEFAULT", example="SCENE") == {"FINISHED"}

    s = props.settings(scene)
    s.cast[0].count = 1
    s.frames = 6
    s.seed = 3
    s.hide_originals = True
    s.box_size_nm = (16.0, 16.0, 16.0)
    props.sync_box_from_props(scene)

    tmpl_members, _o2m, tmpl_owners = geometry.resolve_puppet_drawables(bpy.context, ubq_pid)
    assert len(tmpl_members) == 1
    tmpl_obj = tmpl_members[0]

    # Set up deterministic 160x160 Cycles CPU camera + lighting for fast headless silhouette IoU parity.
    cam_data = bpy.data.cameras.new("parity_cam")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = 0.65
    cam = bpy.data.objects.new("parity_cam", cam_data)
    scene.collection.objects.link(cam)
    center = tmpl_obj.matrix_world.to_translation().copy()
    # Read actual evaluated centroid to center camera tightly on 1ubq.
    from proteinblender.core import evaluated_bounds as ev_bounds
    ev_c = ev_bounds.evaluated_center(bpy.context, {tmpl_obj.name}) or center
    cam.location = ev_c + Vector((0.0, -3.0, 0.0))
    cam.rotation_euler = Euler((math.radians(90.0), 0.0, 0.0), "XYZ")
    scene.camera = cam

    light_data = bpy.data.lights.new("parity_sun", type="SUN")
    light_data.energy = 3.0
    light = bpy.data.objects.new("parity_sun", light_data)
    scene.collection.objects.link(light)
    light.rotation_euler = Euler((math.radians(45.0), 0.0, math.radians(30.0)), "XYZ")

    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 4
    scene.cycles.use_denoising = False
    scene.render.resolution_x = 160
    scene.render.resolution_y = 160
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"

    def _render_mask(tag: str) -> np.ndarray:
        out = str(tmp_path / f"parity_{tag}.png")
        scene.render.filepath = out
        bpy.ops.render.render(write_still=True)
        img = bpy.data.images.load(out, check_existing=False)
        try:
            px = np.asarray(img.pixels[:], dtype=np.float32).reshape(img.size[1], img.size[0], 4)
            return px[..., 3] > 0.05
        finally:
            bpy.data.images.remove(img)

    def _first_drawable(root):
        for o in [root] + _descendants(root):
            if o.type in ("MESH", "POINTCLOUD"):
                return o
        return None

    try:
        # 4a. Verify all 4 styles (cartoon, surface, spheres PointCloud, ball_and_stick) + render IoU.
        render_styles = {"cartoon", "spheres", "surface"}
        for style in ("cartoon", "surface", "spheres", "ball_and_stick"):
            bake.clear(scene)
            _set_molecule_style(mid, style)
            assert bpy.ops.pb_sim.simulate("EXEC_DEFAULT") == {"FINISHED"}

            root = _baked_roots(scene, int(s.cast[0].uid))[0]
            frozen_obj = _first_drawable(root)
            assert frozen_obj is not None, f"no frozen drawable for style={style}"

            if style == "spheres":
                assert frozen_obj.type == "POINTCLOUD", f"spheres baked as {frozen_obj.type}, expected POINTCLOUD"
                # Compare point count, radii, and persistent .original material ID against evaluated template!
                bake.restore_hidden_originals(scene, view_layer=bpy.context.view_layer)
                bpy.context.view_layer.update()
                dg = bpy.context.evaluated_depsgraph_get()
                tmpl_pc = None
                for inst in dg.object_instances:
                    owner = inst.parent.original if inst.is_instance else inst.object.original
                    if owner.name == tmpl_obj.name and inst.object.type == "POINTCLOUD":
                        tmpl_pc = inst.object.data
                        break
                assert tmpl_pc is not None and len(tmpl_pc.points) > 0
                assert len(frozen_obj.data.points) == len(tmpl_pc.points)
                if "radius" in tmpl_pc.attributes and "radius" in frozen_obj.data.attributes:
                    r_tmpl = np.empty(len(tmpl_pc.points), dtype=np.float32)
                    r_froz = np.empty(len(frozen_obj.data.points), dtype=np.float32)
                    tmpl_pc.attributes["radius"].data.foreach_get("value", r_tmpl)
                    frozen_obj.data.attributes["radius"].data.foreach_get("value", r_froz)
                    assert np.allclose(r_froz, r_tmpl, atol=1e-5)
                # Persistent original material IDs (never evaluated!).
                mats = [m for m in frozen_obj.data.materials if m is not None]
                assert mats, "spheres frozen PointCloud has no material"
                for m in mats:
                    assert not getattr(m, "is_evaluated", False)
                    assert bpy.data.materials.get(m.name) == m
            else:
                assert frozen_obj.type == "MESH" and len(frozen_obj.data.vertices) > 0

            if style in render_styles:
                # Align frozen copy to exact world matrix of template object and compare silhouettes!
                from proteinblender.agent_sim import cache as _sim_cache
                bake.restore_hidden_originals(scene, view_layer=bpy.context.view_layer)
                if s.output_collection is not None:
                    s.output_collection[_sim_cache.BAKED_KEYS_PROP] = True
                root.animation_data_clear()
                local_in_root = root.matrix_world.inverted() @ frozen_obj.matrix_world
                root.matrix_world = tmpl_obj.matrix_world @ local_in_root.inverted()
                bpy.context.view_layer.update()
                assert _mat_close(frozen_obj.matrix_world, tmpl_obj.matrix_world, tol=1e-4)

                # Hide baked copy, render template alone.
                frozen_obj.hide_render = True
                tmpl_obj.hide_render = False
                mask_tmpl = _render_mask(f"{style}_tmpl")

                # Hide template, render baked copy alone.
                tmpl_obj.hide_render = True
                frozen_obj.hide_render = False
                mask_copy = _render_mask(f"{style}_copy")

                tmpl_obj.hide_render = False
                fg_tmpl = int(mask_tmpl.sum())
                fg_copy = int(mask_copy.sum())
                assert fg_tmpl > 150 and fg_copy > 150, (
                    f"[{style}] empty foreground: tmpl={fg_tmpl} px, copy={fg_copy} px"
                )
                union = int((mask_tmpl | mask_copy).sum())
                iou = int((mask_tmpl & mask_copy).sum()) / max(union, 1)
                assert iou >= 0.95, f"[{style}] silhouette IoU {iou:.4f} < 0.95 (tmpl={fg_tmpl}, copy={fg_copy})"

        # 4b. Illustration outline toggle parity on cartoon.
        bake.clear(scene)
        _set_molecule_style(mid, "cartoon")
        assert bpy.ops.proteinblender.setup_lighting(
            preset="ILLUSTRATION", preview=False, outlines=True,
        ) == {"FINISHED"}
        assert bpy.ops.pb_sim.simulate("EXEC_DEFAULT") == {"FINISHED"}
        assert scene.compositing_node_group is not None, "Illustration outline compositor dropped by bake"
        root_ill = _baked_roots(scene, int(s.cast[0].uid))[0]
        frozen_ill = _first_drawable(root_ill)
        from proteinblender.agent_sim import cache as _sim_cache
        bake.restore_hidden_originals(scene, view_layer=bpy.context.view_layer)
        if s.output_collection is not None:
            s.output_collection[_sim_cache.BAKED_KEYS_PROP] = True
        root_ill.animation_data_clear()
        local_in_root = root_ill.matrix_world.inverted() @ frozen_ill.matrix_world
        root_ill.matrix_world = tmpl_obj.matrix_world @ local_in_root.inverted()
        bpy.context.view_layer.update()
        frozen_ill.hide_render = True
        tmpl_obj.hide_render = False
        mask_ill_t = _render_mask("illustration_tmpl")
        tmpl_obj.hide_render = True
        frozen_ill.hide_render = False
        mask_ill_c = _render_mask("illustration_copy")
        tmpl_obj.hide_render = False
        assert int(mask_ill_t.sum()) > 150 and int(mask_ill_c.sum()) > 150
        iou_ill = int((mask_ill_t & mask_ill_c).sum()) / max(int((mask_ill_t | mask_ill_c).sum()), 1)
        assert iou_ill >= 0.95, f"[illustration] silhouette IoU {iou_ill:.4f} < 0.95"

        # 4c. Explicit OBJECT-linked custom material override survives save + reopen in fresh Blender!
        bake.clear(scene)
        from proteinblender.core.illustration_outline import restore as _restore_outline
        _restore_outline(scene)
        scene.compositing_node_group = None
        _set_molecule_style(mid, "cartoon")
        custom_mat = bpy.data.materials.new("PB_Custom_Override_Mat")
        bsdf = custom_mat.node_tree.nodes.get("Principled BSDF")
        if bsdf is not None:
            bsdf.inputs["Base Color"].default_value = (0.9, 0.1, 0.2, 1.0)
        if len(tmpl_obj.data.materials) == 0:
            tmpl_obj.data.materials.append(None)
        tmpl_obj.material_slots[0].link = "OBJECT"
        tmpl_obj.material_slots[0].material = custom_mat
        bpy.context.view_layer.update()

        assert bpy.ops.pb_sim.simulate("EXEC_DEFAULT") == {"FINISHED"}
        root_mat = _baked_roots(scene, int(s.cast[0].uid))[0]
        frozen_mat_obj = _first_drawable(root_mat)
        assert frozen_mat_obj is not None
        assert len(frozen_mat_obj.material_slots) >= 1
        assert frozen_mat_obj.material_slots[0].link == "OBJECT"
        assert frozen_mat_obj.material_slots[0].material == custom_mat

        blend_path = tmp_path / "material_override.blend"
        out_json = tmp_path / "material_override.json"
        bpy.ops.wm.save_as_mainfile(filepath=str(blend_path))
        probe_code = (
            "import bpy, json, sys; "
            f"obj = bpy.data.objects.get({frozen_mat_obj.name!r}); "
            "slots = [(sl.link, sl.material.name if sl.material else None) for sl in obj.material_slots] if obj else []; "
            f"open({str(out_json)!r}, 'w').write(json.dumps({{'found': obj is not None, 'slots': slots}}))"
        )
        proc = subprocess.run(
            [bpy.app.binary_path, str(blend_path), "--background", "--factory-startup", "--python-expr", probe_code],
            capture_output=True, text=True, timeout=120,
        )
        assert proc.returncode == 0 and out_json.exists(), proc.stderr[-2000:]
        reopened = json.loads(out_json.read_text())
        assert reopened["found"] is True
        assert reopened["slots"], "reopened frozen copy lost all material slots"
        assert reopened["slots"][0] == ["OBJECT", "PB_Custom_Override_Mat"], (
            f"OBJECT-linked custom material lost on reopen: {reopened['slots']}"
        )

        # 4d. Hidden ligand (hide_set / hide_viewport) before baking does NOT appear in baked copies!
        bake.clear(scene)
        efc_mid = H.import_local("1efc.pdb.gz", "1efc_lig", style="spheres")
        H.show_groups(efc_mid, "ligands")
        H.scene_manager_module().build_outliner_hierarchy(bpy.context)
        lig_names = H.hetero_object_names(efc_mid, "Ligands")
        assert lig_names, "1efc should expose bound GDP ligand objects"
        chain_a_row = next(
            it for it in scene.outliner_items
            if it.item_type == "CHAIN" and it.parent_id == efc_mid and it.name == "Chain A"
        )
        lig_a_rows = [
            it for it in scene.outliner_items
            if it.item_type == "HETERO" and it.parent_id == chain_a_row.item_id
            and not it.reference_target_id
        ]
        assert lig_a_rows, "expected GDP ligand row under 1efc Chain A"
        wanted_ids = {chain_a_row.item_id} | {r.item_id for r in lig_a_rows}
        for it in scene.outliner_items:
            it.is_selected = (it.item_id in wanted_ids)
        assert bpy.ops.proteinblender.create_puppet("EXEC_DEFAULT", puppet_name="EFC_A") == {"FINISHED"}
        efc_pid = next(it.item_id for it in scene.outliner_items if it.item_type == "PUPPET" and it.name == "EFC_A")

        # Count baked pieces WITH ligand visible first.
        _members, _o2m, owners_all = geometry.resolve_puppet_drawables(bpy.context, efc_pid)
        chain_ligs = [o for o in owners_all if o.name in set(lig_names)]
        assert chain_ligs, f"no ligand attached to 1efc Chain A (all ligands={lig_names})"
        shape_vis = geometry.build_puppet_shape(bpy.context, efc_pid)
        try:
            pts_vis = sum(len(m.local_points_bu) for m in shape_vis.members)
            pieces_vis = sum(len(m.pieces) for m in shape_vis.members)
        finally:
            geometry.release_frozen_datablocks(shape_vis.frozen_datablocks)

        # Now hide the ligand via hide_set(True) AND hide_viewport = True before baking!
        for lig in chain_ligs:
            lig.hide_set(True)
            lig.hide_viewport = True
        bpy.context.view_layer.update()

        shape_hid = geometry.build_puppet_shape(bpy.context, efc_pid)
        try:
            pts_hid = sum(len(m.local_points_bu) for m in shape_hid.members)
            pieces_hid = sum(len(m.pieces) for m in shape_hid.members)
            hidden_sources = {
                p.source_name for m in shape_hid.members for p in m.pieces
                if p.source_name in {l.name for l in chain_ligs}
            }
        finally:
            geometry.release_frozen_datablocks(shape_hid.frozen_datablocks)

        assert not hidden_sources, f"hidden ligand leaked into baked pieces: {hidden_sources}"
        assert pieces_hid < pieces_vis, f"expected fewer pieces with ligand hidden ({pieces_hid} vs {pieces_vis})"
        assert pts_hid < pts_vis, f"expected fewer atom points with ligand hidden ({pts_hid} vs {pts_vis})"
    finally:
        for obj in (cam, light):
            if obj.name in bpy.data.objects:
                bpy.data.objects.remove(obj, do_unlink=True)
        for blk, coll in ((cam_data, bpy.data.cameras), (light_data, bpy.data.lights)):
            try:
                coll.remove(blk)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 5. M3: EcoRV duplex split cleavage, normal/flipped/Hold continuity, scrub & diffusion
# ---------------------------------------------------------------------------

def test_m3_ecorv_duplex_split_cleavage_scrub_and_reopen(scene, sm, no_thumbnails, monkeypatch):
    """Real ECORV (1RVA/1RVC): 2 dimer chains, 4 split duplex fragments (C:1-6, C:7-11,
    D:1-6, D:7-11), valid pose/dock UIDs, complementary P1+P2 partition, reproducible
    Bind -> ES -> TS -> React (Split) -> EP -> Release across Normal, Flipped 2-fold,
    and Hold modes with zero SETTLE_BLOCKED on TS, <0.05 nm cleavage-frame discontinuity,
    dimer invariance, bidirectional scrub visibility, and independent P1/P2 diffusion."""
    from proteinblender.agent_sim import bake, docking, engine as E, examples, geometry, props

    msg = examples.load_example(bpy.context, "ECORV")
    assert "1RVA/1RVC" in msg, f"EcoRV example did not use bundled 1rvc.cif.gz: {msg}"

    s = props.settings(scene)
    cast_by_name = {c.name: c for c in s.cast}
    assert {"EcoRV", "DNA", "DNA_P1", "DNA_P2"} <= set(cast_by_name), sorted(cast_by_name)
    enz_cast = cast_by_name["EcoRV"]
    dna_cast = cast_by_name["DNA"]
    p1_cast = cast_by_name["DNA_P1"]
    p2_cast = cast_by_name["DNA_P2"]
    enz_uid, dna_uid, p1_uid, p2_uid = int(enz_cast.uid), int(dna_cast.uid), int(p1_cast.uid), int(p2_cast.uid)

    # 5a. Validate EcoRV dimer (2 chains), DNA duplex (4 split fragments), UIDs & partition.
    enz_members, _, _ = geometry.resolve_puppet_drawables(bpy.context, enz_cast.puppet_id)
    dna_members, _, _ = geometry.resolve_puppet_drawables(bpy.context, dna_cast.puppet_id)
    assert len(enz_members) == 2, f"EcoRV must have 2 dimer chains, got {len(enz_members)}"
    assert len(dna_members) == 4, f"DNA must have 4 split fragments, got {len(dna_members)}"

    frag_specs = []
    for m in dna_members:
        info = docking.member_info(m)
        assert info is not None
        _mol, ch, lo, hi = info
        frag_specs.append((ch, lo, hi))
    assert set(frag_specs) == {("C", 1, 6), ("C", 7, 11), ("D", 1, 6), ("D", 7, 11)}, frag_specs

    # All Pose and Proximity UIDs in EcoRV brain resolve cleanly.
    tree = enz_cast.brain
    assert tree is not None
    pose_uids_lib = {p.uid for p in scene.pose_library if p.uid}
    pose_nodes = [n for n in tree.nodes if n.bl_idname == "PBNodePose"]
    prox_nodes = [n for n in tree.nodes if n.bl_idname == "PBNodeProximity"]
    assert len(pose_nodes) >= 4 and len(prox_nodes) == 1
    for n in pose_nodes:
        assert n.pose_uid and n.pose_uid in pose_uids_lib, f"invalid pose_uid on {n.name}: {n.pose_uid!r}"
    for n in prox_nodes:
        assert n.dock_pose_uid and n.dock_pose_uid in pose_uids_lib, f"invalid dock_pose_uid on {n.name}"
        assert n.two_fold_symmetry is True

    # Verify DNA_P1 + DNA_P2 partition conserves all 4 fragments with complementary strands & zero overlap.
    g1 = json.loads(p1_cast.source_member_indices_json)
    g2 = json.loads(p2_cast.source_member_indices_json)
    assert len(g1) == 2 and len(g2) == 2
    assert set(g1).isdisjoint(set(g2))
    assert set(g1) | set(g2) == {0, 1, 2, 3}
    p1_frags = {frag_specs[i] for i in g1}
    p2_frags = {frag_specs[i] for i in g2}
    assert {f[0] for f in p1_frags} == {"C", "D"}, f"P1 must pair complementary strands: {p1_frags}"
    assert {f[0] for f in p2_frags} == {"C", "D"}, f"P2 must pair complementary strands: {p2_frags}"
    assert p1_frags in ({("C", 1, 6), ("D", 7, 11)}, {("C", 7, 11), ("D", 1, 6)}), p1_frags

    # Measure authored dimer inter-monomer centroid distance across all EcoRV poses (for invariance gate).
    authored_dimer_dists = []
    enz_shape_ref = geometry.build_puppet_shape(bpy.context, enz_cast.puppet_id)
    try:
        for p_idx in range(len(enz_shape_ref.pose_member_transforms)):
            c_pair = []
            for m_idx in range(2):
                loc_bu, q_wxyz, _sc = enz_shape_ref.pose_member_transforms[p_idx][m_idx]
                mat = Matrix.Translation(Vector(loc_bu)) @ Quaternion(q_wxyz).to_matrix().to_4x4()
                pts = enz_shape_ref.members[m_idx].local_points_bu
                mat_np = np.array(mat, dtype=np.float64)
                c_pair.append((pts @ mat_np[:3, :3].T + mat_np[:3, 3]).mean(axis=0) * 10.0)
            authored_dimer_dists.append(float(np.linalg.norm(c_pair[1] - c_pair[0])))
    finally:
        geometry.release_frozen_datablocks(enz_shape_ref.frozen_datablocks)
    dimer_min = min(authored_dimer_dists) - 0.15
    dimer_max = max(authored_dimer_dists) + 0.15

    # Configure deterministic 1v1 cleavage brain timing.
    # Anchor EcoRV (mobility=0) while DNA/P1/P2 diffuse freely (mobility=1.5) so cleavage-frame
    # world discontinuity measures pure split continuity without enzyme Brownian drift, and P1/P2
    # still diffuse independently after release!
    enz_cast.count = 1
    enz_cast.mobility = 0.0
    enz_cast.tumbling = 0.0
    dna_cast.count = 1
    dna_cast.mobility = 1.5
    dna_cast.tumbling = 1.5
    p1_cast.mobility = 1.5
    p1_cast.tumbling = 1.5
    p2_cast.mobility = 1.5
    p2_cast.tumbling = 1.5

    bind_node = None
    ts_node_id = ""
    for node in tree.nodes:
        if node.bl_idname == "PBNodeChance":
            node.chance_pct = 100.0
        elif node.bl_idname == "PBNodeWait":
            if "Unbind" in (node.label or ""):
                node.wait_mode = "FIXED"
                node.wait_frames = 5000.0
            elif "Commit" in (node.label or ""):
                node.wait_mode = "FIXED"
                node.wait_frames = 4.0
            elif "Catalysis" in (node.label or ""):
                node.wait_mode = "FIXED"
                node.wait_frames = 4.0
            elif "Product" in (node.label or ""):
                node.wait_mode = "FIXED"
                node.wait_frames = 6.0
        elif node.bl_idname == "PBNodePose":
            node.blend_frames = 4
            if "TS" in (node.label or ""):
                ts_node_id = node.node_id
        elif node.bl_idname == "PBNodeBind":
            bind_node = node
    assert bind_node is not None and ts_node_id

    s.box_size_nm = (26.0, 26.0, 26.0)
    s.frames = 65
    s.ns_per_frame = 0.5
    s.skip_idle_wait = False
    s.seed = 23
    props.sync_box_from_props(scene)

    # Precompute feasible placements for normal, flipped 2-fold, and HOLD binds.
    cfg_probe, meta_probe = bake.build_sim_config(bpy.context)
    try:
        dock_id = next(iter(cfg_probe.docks))
        norm_p = _feasible_dock_placement(cfg_probe, dock_id, offset_nm=0.15, rot_deg=8.0, flipped=False)
        flip_p = _feasible_dock_placement(cfg_probe, dock_id, offset_nm=0.15, rot_deg=8.0, flipped=True)
        hold_p = _feasible_dock_placement(cfg_probe, dock_id, offset_nm=0.35, rot_deg=22.0, flipped=False)
    finally:
        geometry.release_frozen_datablocks(meta_probe["frozen_datablocks"])

    def _run_cleavage_mode(label: str, settle_mode: str, placement_tuple):
        bind_node.settle_mode = settle_mode
        pos_a, q_a, pos_p, q_p = placement_tuple
        with _override_initial_placement(monkeypatch, {0: (pos_a, q_a), 1: (pos_p, q_p)}):
            result = bake.simulate(bpy.context)

        binds = [e for e in result.events if e.kind == "BIND"]
        reacts = [e for e in result.events if e.kind == "REACT"]
        releases = [e for e in result.events if e.kind == "RELEASE"]
        assert len(binds) >= 1, f"[{label}] expected BIND, events={[e.kind for e in result.events]}"
        assert len(reacts) >= 1, f"[{label}] expected REACT, events={[e.kind for e in result.events]}"
        assert len(releases) >= 1, f"[{label}] expected RELEASE, events={[e.kind for e in result.events]}"

        f_react = int(reacts[0].frame)
        f_rel = int(releases[0].frame)
        # Zero SETTLE_BLOCKED on TS and throughout the entire bound catalytic cycle (Bind -> ES -> TS -> React -> EP -> Release).
        ts_or_bound_blocked = [
            e for e in result.events
            if e.kind == "SETTLE_BLOCKED" and (e.node_id == ts_node_id or e.partner >= 0 or e.frame < f_rel)
        ]
        assert not ts_or_bound_blocked, (
            f"[{label}] unexpected SETTLE_BLOCKED on TS/bound cycle: {[(e.frame, e.node_id, e.reason) for e in ts_or_bound_blocked]}"
        )
        assert 1 <= f_react < f_rel < s.frames - 3, (f_react, f_rel)

        # Baked roots: EcoRV, DNA, DNA_P1, DNA_P2.
        r_enz = _baked_roots(scene, enz_uid)[0]
        r_dna = _baked_roots(scene, dna_uid)[0]
        r_p1 = _baked_roots(scene, p1_uid)[0]
        r_p2 = _baked_roots(scene, p2_uid)[0]

        # Measure world centroid of each of the 4 DNA members on intact DNA at f_react - 1
        # vs matching member on DNA_P1 / DNA_P2 at f_react (< 0.05 nm jump!).
        dna_m = {int(o.name.rsplit("_m", 1)[1]): o for o in r_dna.children if "_m" in o.name}
        p1_m = {int(o.name.rsplit("_m", 1)[1]): o for o in r_p1.children if "_m" in o.name}
        p2_m = {int(o.name.rsplit("_m", 1)[1]): o for o in r_p2.children if "_m" in o.name}
        assert len(dna_m) == 4 and len(p1_m) == 2 and len(p2_m) == 2

        scene.frame_set(1 + f_react - 1)
        bpy.context.view_layer.update()
        before_c = {idx: _member_world_centroid_nm(dna_m[idx]) for idx in range(4)}

        scene.frame_set(1 + f_react)
        bpy.context.view_layer.update()
        after_c = {}
        for local_i, src_idx in enumerate(g1):
            after_c[src_idx] = _member_world_centroid_nm(p1_m[local_i])
        for local_i, src_idx in enumerate(g2):
            after_c[src_idx] = _member_world_centroid_nm(p2_m[local_i])

        max_jump_nm = max(float(np.linalg.norm(after_c[i] - before_c[i])) for i in range(4))
        assert max_jump_nm < 0.05, (
            f"[{label}] cleavage-frame discontinuity {max_jump_nm:.4f} nm >= 0.05 nm"
        )
        return result, f_react, f_rel, r_enz, r_dna, r_p1, r_p2

    # Run Flipped and Hold modes first, then finish on Normal mode for full scrub & dimer checks.
    _run_cleavage_mode("flipped_2fold", "AUTO", flip_p)
    _run_cleavage_mode("hold_settle", "HOLD", hold_p)
    result, f_react, f_rel, r_enz, r_dna, r_p1, r_p2 = _run_cleavage_mode("normal_auto", "AUTO", norm_p)

    # 5b. EcoRV dimer inter-monomer distance stays invariant / within authored range at every frame!
    enz_m = sorted(r_enz.children, key=lambda o: o.name)
    assert len(enz_m) == 2
    for f in range(1, s.frames + 1):
        scene.frame_set(f)
        bpy.context.view_layer.update()
        c0 = _member_world_centroid_nm(enz_m[0])
        c1 = _member_world_centroid_nm(enz_m[1])
        d_nm = float(np.linalg.norm(c1 - c0))
        assert dimer_min <= d_nm <= dimer_max, (
            f"frame {f}: EcoRV dimer distance {d_nm:.3f} nm outside authored range [{dimer_min:.3f}, {dimer_max:.3f}]"
        )

    # 5c. Bidirectional scrub across cleavage (1 -> f_react-1 -> f_react -> end -> f_react-1 -> 1):
    # assert EXACT viewport AND render visibility of intact DNA vs DNA_P1 + DNA_P2!
    def _assert_visibility(frame_1based: int, intact_visible: bool):
        scene.frame_set(frame_1based)
        bpy.context.view_layer.update()
        for obj in [r_dna] + _descendants(r_dna):
            assert bool(obj.hide_viewport) is (not intact_visible), (
                f"frame {frame_1based}: {obj.name}.hide_viewport={obj.hide_viewport}, expected {not intact_visible}"
            )
            assert bool(obj.hide_render) is (not intact_visible), (
                f"frame {frame_1based}: {obj.name}.hide_render={obj.hide_render}, expected {not intact_visible}"
            )
        for prod_root in (r_p1, r_p2):
            for obj in [prod_root] + _descendants(prod_root):
                assert bool(obj.hide_viewport) is intact_visible, (
                    f"frame {frame_1based}: {obj.name}.hide_viewport={obj.hide_viewport}, expected {intact_visible}"
                )
                assert bool(obj.hide_render) is intact_visible, (
                    f"frame {frame_1based}: {obj.name}.hide_render={obj.hide_render}, expected {intact_visible}"
                )

    scrub_sequence = [
        (1, True),
        (1 + f_react - 1, True),
        (1 + f_react, False),
        (s.frames, False),
        (1 + f_react - 1, True),
        (1, True),
    ]
    for f_num, expect_intact in scrub_sequence:
        _assert_visibility(f_num, expect_intact)

    # 5d. Independent post-release diffusion of DNA_P1 and DNA_P2.
    scene.frame_set(1 + f_rel)
    bpy.context.view_layer.update()
    p1_rel = np.array(r_p1.matrix_world.to_translation()) * 10.0
    p2_rel = np.array(r_p2.matrix_world.to_translation()) * 10.0
    sep_at_rel = float(np.linalg.norm(p2_rel - p1_rel))

    max_sep_delta = 0.0
    max_p1_disp = 0.0
    max_p2_disp = 0.0
    for f in range(f_rel + 1, s.frames):
        scene.frame_set(1 + f)
        bpy.context.view_layer.update()
        p1_now = np.array(r_p1.matrix_world.to_translation()) * 10.0
        p2_now = np.array(r_p2.matrix_world.to_translation()) * 10.0
        max_p1_disp = max(max_p1_disp, float(np.linalg.norm(p1_now - p1_rel)))
        max_p2_disp = max(max_p2_disp, float(np.linalg.norm(p2_now - p2_rel)))
        max_sep_delta = max(max_sep_delta, abs(float(np.linalg.norm(p2_now - p1_now)) - sep_at_rel))

    assert max_p1_disp > 0.2 and max_p2_disp > 0.2, (max_p1_disp, max_p2_disp)
    assert max_sep_delta > 0.15, f"P1 and P2 did not diffuse independently after release (delta={max_sep_delta:.4f} nm)"


# ---------------------------------------------------------------------------
# 6. Transactional 3D Dock Edit & DP2 Whole Protein / Face-to-Face / Fit-from-Complex
# ---------------------------------------------------------------------------

def test_dock_edit_transaction_and_dp2(scene, sm, no_thumbnails):
    """Dock Edit transactions (existing dock, empty Proximity, NEW_POSE -> Cancel,
    SAVE preserving tolerances & 3rd puppet, PREVIEW_WORST persistence/restore,
    FACE_TO_FACE clash-free + gap=0 + reversible twist, FIT_FROM_COMPLEX non-compounding
    & zero-match refusal), DP2 Whole Protein selection redirect on EcoRV dimer,
    and clean rollback on docking.unregister()."""
    from proteinblender.agent_sim import docking, examples, geometry, props

    # --- Part A: EFTU transaction, NEW_POSE, SAVE (3-puppet + tolerances), PREVIEW_WORST, F2F, FIT ---
    examples.load_example(bpy.context, "EFTU")
    s = props.settings(scene)
    de = props.dock_edit(scene)
    eftu_cast = next(c for c in s.cast if c.name == "EF-Tu")
    efts_cast = next(c for c in s.cast if c.name == "EF-Ts")
    tree = eftu_cast.brain
    prox = next(n for n in tree.nodes if n.bl_idname == "PBNodeProximity")
    mol_id = next(iter(sm.molecules.keys()))

    # Attach real animation F-curve AND PB Temperature Motion modifier so mutes are non-vacuous!
    ctrl_tu = geometry.find_puppet_controller(scene, eftu_cast.puppet_id)
    ctrl_ts = geometry.find_puppet_controller(scene, efts_cast.puppet_id)
    ctrl_ts.keyframe_insert(data_path="location", frame=1)
    assert bpy.ops.proteinblender.edit_protein_visuals(
        "EXEC_DEFAULT", item_id=mol_id, bfactor_motion=True,
    ) == {"FINISHED"}

    # Enable auto-key and set a known selection so restoration is strictly verified.
    scene.tool_settings.use_keyframe_insert_auto = True
    H.select_only(ctrl_tu)
    bpy.context.view_layer.update()

    def _capture_scene_state():
        from proteinblender.utils.animation import get_fcurves_from_action

        objs = {}
        for o in scene.objects:
            fc_mutes = []
            if o.animation_data and o.animation_data.action:
                fc_mutes = [
                    (fc.data_path, fc.array_index, bool(fc.mute))
                    for fc in get_fcurves_from_action(o.animation_data.action, o.animation_data)
                ]
            mod_vis = [(m.name, bool(m.show_viewport), bool(m.show_render)) for m in o.modifiers]
            objs[o.name] = {
                "mb": o.matrix_basis.copy(),
                "mw": o.matrix_world.copy(),
                "lock_loc": tuple(o.lock_location),
                "lock_rot": tuple(o.lock_rotation),
                "lock_scl": tuple(o.lock_scale),
                "hide_vp": bool(o.hide_viewport),
                "hide_rnd": bool(o.hide_render),
                "hide_get": bool(o.hide_get()),
                "hide_sel": bool(o.hide_select),
                "fc_mutes": fc_mutes,
                "mod_vis": mod_vis,
            }
        return {
            "pose_count": len(scene.pose_library),
            "pose_uids": [p.uid for p in scene.pose_library],
            "prox_uid": prox.dock_pose_uid,
            "auto_key": bool(scene.tool_settings.use_keyframe_insert_auto),
            "selected": sorted(o.name for o in bpy.context.selected_objects),
            "active": bpy.context.view_layer.objects.active.name if bpy.context.view_layer.objects.active else "",
            "objs": objs,
        }

    def _assert_state_equal(before, after, label):
        assert after["pose_count"] == before["pose_count"], f"[{label}] pose count changed"
        assert after["pose_uids"] == before["pose_uids"], f"[{label}] pose uids changed"
        assert after["prox_uid"] == before["prox_uid"], f"[{label}] node.dock_pose_uid changed"
        assert after["auto_key"] == before["auto_key"], f"[{label}] use_keyframe_insert_auto changed"
        assert after["selected"] == before["selected"], f"[{label}] selection changed"
        assert after["active"] == before["active"], f"[{label}] active object changed"
        for name, b in before["objs"].items():
            a = after["objs"][name]
            assert _mat_close(a["mb"], b["mb"], tol=1e-4), f"[{label}] {name} matrix_basis drifted"
            assert a["lock_loc"] == b["lock_loc"] and a["lock_rot"] == b["lock_rot"] and a["lock_scl"] == b["lock_scl"]
            assert a["hide_vp"] == b["hide_vp"] and a["hide_rnd"] == b["hide_rnd"]
            assert a["hide_get"] == b["hide_get"] and a["hide_sel"] == b["hide_sel"]
            assert a["fc_mutes"] == b["fc_mutes"], f"[{label}] {name} F-curve mutes not restored"
            assert a["mod_vis"] == b["mod_vis"], f"[{label}] {name} modifier visibility not restored"

    # 6a. Existing dock -> move partner -> Cancel restores EVERYTHING identically!
    before_existing = _capture_scene_state()
    assert bpy.ops.pb_sim.dock_enter(
        "EXEC_DEFAULT", tree_name=tree.name, node_name=prox.name,
    ) == {"FINISHED"}
    assert de.active is True
    assert scene.tool_settings.use_keyframe_insert_auto is False
    # Confirm F-curve and thermal modifier were actively muted during Dock Edit.
    from proteinblender.utils.animation import get_fcurves_from_action
    assert all(fc.mute for fc in get_fcurves_from_action(ctrl_ts.animation_data.action, ctrl_ts.animation_data))
    ctrl_ts.location.x += 0.4
    bpy.context.view_layer.update()
    assert bpy.ops.pb_sim.dock_action("EXEC_DEFAULT", action="CANCEL") == {"FINISHED"}
    assert de.active is False
    _assert_state_equal(before_existing, _capture_scene_state(), "existing_cancel")

    # 6b. Empty Proximity node -> dock_enter stages new pose -> Cancel rolls back pose & node UID!
    empty_prox = tree.nodes.new("PBNodeProximity")
    empty_prox.dock_pose_uid = ""
    empty_prox.partner_slot = efts_cast.puppet_id
    before_empty = _capture_scene_state()
    assert bpy.ops.pb_sim.dock_enter(
        "EXEC_DEFAULT", tree_name=tree.name, node_name=empty_prox.name,
    ) == {"FINISHED"}
    assert de.active is True
    assert len(scene.pose_library) == before_empty["pose_count"] + 1
    assert empty_prox.dock_pose_uid != ""
    assert bpy.ops.pb_sim.dock_action("EXEC_DEFAULT", action="CANCEL") == {"FINISHED"}
    assert de.active is False
    assert empty_prox.dock_pose_uid == ""
    _assert_state_equal(before_empty, _capture_scene_state(), "empty_prox_cancel")
    tree.nodes.remove(empty_prox)

    # 6c. NEW_POSE -> Cancel rolls back BOTH new pose AND untouched original pose!
    orig_pose = geometry.find_pose_by_uid(scene, prox.dock_pose_uid)
    orig_tfs = [(t.puppet_id, t.object_name, tuple(t.location), tuple(t.anchor_relative_location)) for t in orig_pose.transforms]
    before_newpose = _capture_scene_state()
    assert bpy.ops.pb_sim.dock_enter(
        "EXEC_DEFAULT", tree_name=tree.name, node_name=prox.name,
    ) == {"FINISHED"}
    ctrl_ts.location.x += 0.25
    bpy.context.view_layer.update()
    assert bpy.ops.pb_sim.dock_action("EXEC_DEFAULT", action="NEW_POSE") == {"FINISHED"}
    assert len(scene.pose_library) == before_newpose["pose_count"] + 1
    assert de.lock_partner is True
    assert bpy.ops.pb_sim.dock_action("EXEC_DEFAULT", action="CANCEL") == {"FINISHED"}
    _assert_state_equal(before_newpose, _capture_scene_state(), "new_pose_cancel")
    orig_pose_after = geometry.find_pose_by_uid(scene, prox.dock_pose_uid)
    after_tfs = [(t.puppet_id, t.object_name, tuple(t.location), tuple(t.anchor_relative_location)) for t in orig_pose_after.transforms]
    assert after_tfs == orig_tfs, "NEW_POSE -> Cancel mutated original pose!"

    # 6d. SAVE preserves authored tolerances AND untouched 3rd puppet in a 3-puppet pose!
    ub_mid = H.import_local("1ubq.pdb", "1ubq_third")
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    ub_ch = next(it.item_id for it in scene.outliner_items if it.item_type == "CHAIN" and it.parent_id == ub_mid)
    for it in scene.outliner_items:
        it.is_selected = (it.item_id == ub_ch)
    assert bpy.ops.proteinblender.create_puppet("EXEC_DEFAULT", puppet_name="Third") == {"FINISHED"}
    third_pid = next(it.item_id for it in scene.outliner_items if it.item_type == "PUPPET" and it.name == "Third")
    ctrl_third = geometry.find_puppet_controller(scene, third_pid)
    ctrl_third.location = Vector((1.2, -0.8, 0.5))
    bpy.context.view_layer.update()

    assert bpy.ops.proteinblender.create_pose(
        "EXEC_DEFAULT",
        pose_name="ThreePuppetComplex",
        puppet_ids=",".join([eftu_cast.puppet_id, efts_cast.puppet_id, third_pid]),
    ) == {"FINISHED"}
    geometry.backfill_pose_uids(scene)
    p3_uid = scene.pose_library[-1].uid
    p3 = geometry.find_pose_by_uid(scene, p3_uid)
    for t in p3.transforms:
        if t.puppet_id == efts_cast.puppet_id and t.is_controller:
            t.capture_offset_nm = 0.77
            t.capture_rotation_deg = 63.0
            t.two_fold_symmetry = True
    third_tfs_before = [
        (t.object_name, tuple(round(v, 5) for v in t.location), tuple(round(v, 5) for v in t.anchor_relative_location))
        for t in p3.transforms if t.puppet_id == third_pid
    ]
    assert third_tfs_before

    docking.enter_dock_edit(bpy.context, p3_uid, eftu_cast.puppet_id, efts_cast.puppet_id)
    ctrl_ts.location.y += 0.08
    bpy.context.view_layer.update()
    assert bpy.ops.pb_sim.dock_action("EXEC_DEFAULT", action="SAVE") == {"FINISHED"}
    p3_saved = geometry.find_pose_by_uid(scene, p3_uid)
    assert third_pid in p3_saved.puppet_ids.split(","), "3rd puppet was erased on Dock SAVE!"
    third_tfs_after = [
        (t.object_name, tuple(round(v, 5) for v in t.location), tuple(round(v, 5) for v in t.anchor_relative_location))
        for t in p3_saved.transforms if t.puppet_id == third_pid
    ]
    assert third_tfs_after == third_tfs_before, "3rd puppet transforms were altered on Dock SAVE!"
    partner_entry = next(t for t in p3_saved.transforms if t.puppet_id == efts_cast.puppet_id and t.is_controller)
    assert partner_entry.capture_offset_nm == pytest.approx(0.77)
    assert partner_entry.capture_rotation_deg == pytest.approx(63.0)
    assert partner_entry.two_fold_symmetry is True

    # 6e. PREVIEW_WORST: inside tolerances, persisted backup on PB_DockEditState, clean restore on Cancel & Save!
    assert bpy.ops.pb_sim.dock_enter("EXEC_DEFAULT", tree_name=tree.name, node_name=prox.name) == {"FINISHED"}
    tol_off, tol_rot, _ = docking._tolerances_for_pose(
        scene, geometry.find_pose_by_uid(scene, de.pose_uid), de.partner_puppet_id,
    )
    mat_before_wc = ctrl_ts.matrix_world.copy()
    assert bpy.ops.pb_sim.dock_action("EXEC_DEFAULT", action="PREVIEW_WORST") == {"FINISHED"}
    assert de.previewing_worst_case is True
    assert de.live_offset_nm <= tol_off + 1e-3, (de.live_offset_nm, tol_off)
    assert de.live_rot_deg <= tol_rot + 1e-1, (de.live_rot_deg, tol_rot)
    assert de.worst_case_backup_json and json.loads(de.worst_case_backup_json).get("partner_matrix")
    assert not _mat_close(ctrl_ts.matrix_world, mat_before_wc, tol=1e-3)
    # Toggling off restores exact pre-preview matrix.
    assert bpy.ops.pb_sim.dock_action("EXEC_DEFAULT", action="PREVIEW_WORST") == {"FINISHED"}
    assert de.previewing_worst_case is False
    assert _mat_close(ctrl_ts.matrix_world, mat_before_wc, tol=1e-4)
    # Turning preview on and calling SAVE saves the REAL dock (not the displaced preview!).
    assert bpy.ops.pb_sim.dock_action("EXEC_DEFAULT", action="PREVIEW_WORST") == {"FINISHED"}
    assert bpy.ops.pb_sim.dock_action("EXEC_DEFAULT", action="SAVE") == {"FINISHED"}
    saved_rel_after = geometry.extract_pose_controller_relative(
        scene, geometry.find_pose_by_uid(scene, prox.dock_pose_uid), eftu_cast.puppet_id, efts_cast.puppet_id,
    )
    expected_rel = docking._rigid(ctrl_tu.matrix_world).inverted() @ docking._rigid(mat_before_wc)
    assert _mat_close(docking._rigid(saved_rel_after), expected_rel, tol=1e-3)

    # 6f. FACE_TO_FACE (0 clashes, gap_nm = 0.0 honored, absolute twist_deg reversible) + FIT_FROM_COMPLEX!
    assert bpy.ops.pb_sim.dock_enter("EXEC_DEFAULT", tree_name=tree.name, node_name=prox.name) == {"FINISHED"}
    ctrl_ts.location += Vector((0.8, 0.3, -0.2))
    ctrl_ts.rotation_euler = Euler((0.4, -0.5, 0.7), "XYZ")
    bpy.context.view_layer.update()

    de.gap_nm = 0.0
    assert de.gap_nm == pytest.approx(0.0), "gap_nm = 0.0 was clamped above zero!"
    info_f2f = docking.face_to_face_align(bpy.context)
    assert info_f2f["clashes"] == 0, f"FACE_TO_FACE left {info_f2f['clashes']} clashes"
    assert de.live_clashes == 0
    # Verify absolute twist_deg is cleanly reversible back to exact starting matrix!
    mat_f2f = ctrl_ts.matrix_world.copy()
    de.twist_deg = 42.0
    assert not _mat_close(ctrl_ts.matrix_world, mat_f2f, tol=1e-3)
    de.twist_deg = -25.0
    de.twist_deg = 0.0
    assert _mat_close(ctrl_ts.matrix_world, mat_f2f, tol=1e-4), "twist_deg did not reverse to exact matrix!"

    # FIT_FROM_COMPLEX: accurate RMSD, non-compounding on repeat, refuses zero-match 1efc partner!
    ref_1efu = H.import_local("1efu.pdb.gz", "ref_1efu_fit")
    ref_1efc = H.import_local("1efc.pdb.gz", "ref_1efc_nomatch")
    ctrl_ts.location += Vector((1.0, -0.6, 0.5))
    ctrl_ts.rotation_euler = Euler((0.6, 0.4, -0.9), "XYZ")
    bpy.context.view_layer.update()

    fit1 = docking.fit_from_complex(bpy.context, reference_mol_id=ref_1efu)
    assert fit1.aligned and fit1.matched > 100 and fit1.rmsd < 0.5, fit1
    mat_fit1 = ctrl_ts.matrix_world.copy()
    fit2 = docking.fit_from_complex(bpy.context, reference_mol_id=ref_1efu)
    assert fit2.aligned and _mat_close(ctrl_ts.matrix_world, mat_fit1, tol=1e-4), (
        "repeated FIT_FROM_COMPLEX compounded transform!"
    )
    with pytest.raises(ValueError, match="0 matched atoms|ANCHOR_FALLBACK|failed"):
        docking.fit_from_complex(bpy.context, reference_mol_id=ref_1efc)
    with pytest.raises(RuntimeError, match="0 matched atoms|ANCHOR_FALLBACK|failed"):
        bpy.ops.pb_sim.dock_action(
            "EXEC_DEFAULT", action="FIT_FROM_COMPLEX", reference_mol_id=ref_1efc,
        )

    assert bpy.ops.pb_sim.dock_action("EXEC_DEFAULT", action="CANCEL") == {"FINISHED"}

    # --- Part B: DP2 Move: Whole Protein on EcoRV dimer + docking.unregister() rollback ---
    H.reset_scene()
    examples.load_example(bpy.context, "ECORV")
    s = props.settings(scene)
    de = props.dock_edit(scene)
    enz_cast = next(c for c in s.cast if c.name == "EcoRV")
    dna_cast = next(c for c in s.cast if c.name == "DNA")
    tree = enz_cast.brain
    prox = next(n for n in tree.nodes if n.bl_idname == "PBNodeProximity")

    enz_ctrl = geometry.find_puppet_controller(scene, enz_cast.puppet_id)
    enz_members, _, _ = geometry.resolve_puppet_drawables(bpy.context, enz_cast.puppet_id)
    assert len(enz_members) == 2
    before_ecorv = {
        "pose_count": len(scene.pose_library),
        "enz_mb": enz_ctrl.matrix_basis.copy(),
        "m0_mb": enz_members[0].matrix_basis.copy(),
        "m1_mb": enz_members[1].matrix_basis.copy(),
    }

    assert bpy.ops.pb_sim.dock_enter("EXEC_DEFAULT", tree_name=tree.name, node_name=prox.name) == {"FINISHED"}
    assert de.active is True and de.move_mode == "WHOLE"

    # Movable members stay selectable (hide_select == False) AND transform-locked!
    for m in enz_members:
        assert m.hide_select is False, f"{m.name} must remain clickable in Whole Protein mode"
        assert tuple(m.lock_location) == (True, True, True)
        assert tuple(m.lock_rotation) == (True, True, True)
        assert tuple(m.lock_scale) == (True, True, True)

    # Clicking/selecting a dimer member redirects selection to EcoRV's controller Empty!
    H.select_only(enz_members[0])
    changed = docking.redirect_selection(bpy.context)
    assert changed is True
    assert bpy.context.view_layer.objects.active == enz_ctrl
    assert [o.name for o in bpy.context.selected_objects] == [enz_ctrl.name]

    # Moving the redirected controller preserves the dimer inter-monomer relative matrix!
    rel_before = enz_members[0].matrix_world.inverted() @ enz_members[1].matrix_world
    bpy.context.view_layer.objects.active.location += Vector((0.35, -0.2, 0.15))
    bpy.context.view_layer.update()
    rel_after = enz_members[0].matrix_world.inverted() @ enz_members[1].matrix_world
    assert _mat_close(rel_before, rel_after, tol=1e-5), "EcoRV dimer tore during Whole Protein move!"

    # Test docking.unregister() cleanly rolls back an active Dock Edit (then re-register!).
    try:
        docking.unregister()
        assert de.active is False, "docking.unregister() left Dock Edit active"
        assert len(scene.pose_library) == before_ecorv["pose_count"]
        assert _mat_close(enz_ctrl.matrix_basis, before_ecorv["enz_mb"], tol=1e-4)
        assert _mat_close(enz_members[0].matrix_basis, before_ecorv["m0_mb"], tol=1e-4)
        assert _mat_close(enz_members[1].matrix_basis, before_ecorv["m1_mb"], tol=1e-4)
        for m in enz_members:
            assert tuple(m.lock_location) == (False, False, False)
    finally:
        docking.register()


# ---------------------------------------------------------------------------
# 7. Rebake rollback, ownership-safe Clear, DP1 visibility, staleness & Brain/undo
# ---------------------------------------------------------------------------

def test_rebake_rollback_ownership_clear_dp1_and_staleness(scene, sm, no_thumbnails, monkeypatch):
    """Atomic rebake rollback on injected late failure; ownership-safe Clear keeping
    artist Camera and cross-scene object; DP1 per-cast collections + toggle_visibility
    without mutating outliner_items or React keys; compute_signature staleness on every
    input; create_simulation empty selection, remove_cast React purge, test_on_puppet
    unwired FAIL + STOP restore, and Brain Editor equal-count molecular undo resync."""
    from proteinblender.agent_sim import bake, cache, examples, geometry, props
    from proteinblender.utils import scene_manager as smod
    from proteinblender.utils.animation import get_fcurves_from_action

    # Load EcoRV (compact sim) so we have multiple cast types, derived products, and React visibility!
    examples.load_example(bpy.context, "ECORV")
    s = props.settings(scene)
    cast_by_name = {c.name: c for c in s.cast}
    cast_by_name["EcoRV"].count = 1
    cast_by_name["DNA"].count = 1
    enz_uid = int(cast_by_name["EcoRV"].uid)
    dna_uid = int(cast_by_name["DNA"].uid)
    p1_uid = int(cast_by_name["DNA_P1"].uid)
    s.frames = 16
    s.ns_per_frame = 0.5
    s.seed = 9
    s.skip_idle_wait = False

    assert bpy.ops.pb_sim.simulate("EXEC_DEFAULT") == {"FINISHED"}
    assert s.output_collection is not None
    assert cache.has_cache(scene) and not cache.is_baked_keyframes(scene)
    assert not [a for a in bpy.data.actions if a.get(bake.ACTION_TAG)]

    # 7a. Inject exception in bake._build_event_log during re-simulate -> old run survives 100% intact!
    old_coll = s.output_collection
    old_coll_name = old_coll.name
    old_obj_names = sorted(o.name for o in old_coll.all_objects)
    old_cache_blob = bytes(old_coll[cache.CACHE_BLOB_PROP])
    old_summary = s.summary
    old_events = s.event_log_json
    old_sig = s.signature
    assert old_obj_names and old_cache_blob and old_summary

    def _boom(*_args, **_kwargs):
        raise RuntimeError("injected late rebake failure")

    with monkeypatch.context() as mp:
        mp.setattr(bake, "_build_event_log", _boom)
        with pytest.raises(RuntimeError, match="injected late rebake failure"):
            bpy.ops.pb_sim.simulate("EXEC_DEFAULT")

    assert s.output_collection == old_coll and old_coll.name == old_coll_name
    assert sorted(o.name for o in s.output_collection.all_objects) == old_obj_names
    assert bytes(old_coll[cache.CACHE_BLOB_PROP]) == old_cache_blob
    assert s.summary == old_summary
    assert s.event_log_json == old_events
    assert s.signature == old_sig

    # 7b. DP1 per-cast child collections + pb_sim.toggle_visibility without touching
    #     scene.outliner_items or React per-object visibility (cached AND baked)!
    child_by_uid = {
        int(c[bake.CAST_UID_TAG]): c
        for c in s.output_collection.children
        if bake.CAST_UID_TAG in c
    }
    assert {enz_uid, dna_uid, p1_uid} <= set(child_by_uid)

    outliner_before = [(it.item_id, it.item_type, bool(it.is_selected)) for it in scene.outliner_items]
    # Also test optional Bake Keyframes + React visibility F-curve preservation!
    assert bpy.ops.pb_sim.bake_keyframes("EXEC_DEFAULT") == {"FINISHED"}
    assert cache.is_baked_keyframes(scene)
    p1_root = _baked_roots(scene, p1_uid)[0]
    def _vis_keys(obj):
        if not (obj.animation_data and obj.animation_data.action):
            return []
        out = []
        for fc in get_fcurves_from_action(obj.animation_data.action, obj.animation_data):
            if fc.data_path in ("hide_viewport", "hide_render"):
                out.append((fc.data_path, [(round(kp.co[0], 3), round(kp.co[1], 3)) for kp in fc.keyframe_points]))
        return sorted(out)

    p1_vis_keys_before = _vis_keys(p1_root)
    assert p1_vis_keys_before, "expected React per-object visibility F-curves on DNA_P1 after Bake Keyframes"

    p1_coll = child_by_uid[p1_uid]
    p1_lc = _find_layer_collection(bpy.context.view_layer.layer_collection, p1_coll)
    assert p1_lc is not None and p1_lc.hide_viewport is False and p1_coll.hide_render is False

    assert bpy.ops.pb_sim.toggle_visibility("EXEC_DEFAULT", cast_uid=p1_uid) == {"FINISHED"}
    assert p1_lc.hide_viewport is True and p1_coll.hide_render is True
    assert [(it.item_id, it.item_type, bool(it.is_selected)) for it in scene.outliner_items] == outliner_before
    assert _vis_keys(p1_root) == p1_vis_keys_before

    # Toggle master off/on, restore p1 back to visible, and switch back to cached playback.
    master_lc = _find_layer_collection(bpy.context.view_layer.layer_collection, s.output_collection)
    assert bpy.ops.pb_sim.toggle_visibility("EXEC_DEFAULT", cast_uid=-1) == {"FINISHED"}
    assert master_lc.hide_viewport is True and s.output_collection.hide_render is True
    assert bpy.ops.pb_sim.toggle_visibility("EXEC_DEFAULT", cast_uid=-1) == {"FINISHED"}
    assert master_lc.hide_viewport is False and s.output_collection.hide_render is False
    assert bpy.ops.pb_sim.toggle_visibility("EXEC_DEFAULT", cast_uid=p1_uid) == {"FINISHED"}
    assert p1_lc.hide_viewport is False and p1_coll.hide_render is False
    assert bpy.ops.pb_sim.unbake_keyframes("EXEC_DEFAULT") == {"FINISHED"}
    assert not cache.is_baked_keyframes(scene)
    assert not [a for a in bpy.data.actions if a.get(bake.ACTION_TAG)]

    # 7c. Ownership-safe pb_sim.clear: artist Camera in output_collection AND tagged generated
    #     object linked into a second Scene must both survive!
    cam_data = bpy.data.cameras.new("ArtistCamData")
    artist_cam = bpy.data.objects.new("ArtistCam", cam_data)
    scene.collection.objects.link(artist_cam)
    s.output_collection.objects.link(artist_cam)

    other_scene = bpy.data.scenes.new("PB_Second_Scene")
    shared_gen = _baked_roots(scene, enz_uid)[0]
    shared_gen_name = shared_gen.name
    other_scene.collection.objects.link(shared_gen)

    try:
        assert bpy.ops.pb_sim.clear("EXEC_DEFAULT") == {"FINISHED"}
        assert s.output_collection is None
        assert artist_cam.name in bpy.data.objects, "pb_sim.clear deleted artist Camera!"
        assert shared_gen_name in bpy.data.objects, "pb_sim.clear deleted cross-scene shared object!"
        assert shared_gen_name in other_scene.objects
    finally:
        if shared_gen_name in bpy.data.objects:
            bpy.data.objects.remove(bpy.data.objects[shared_gen_name], do_unlink=True)
        if other_scene.name in bpy.data.scenes:
            bpy.data.scenes.remove(other_scene)
        if artist_cam.name in bpy.data.objects:
            bpy.data.objects.remove(artist_cam, do_unlink=True)
        if cam_data.name in bpy.data.cameras:
            bpy.data.cameras.remove(cam_data)

    # 7d. Staleness: compute_signature changes for node.mute, link.is_muted, release_all,
    #     parented box scale, AND material/style!
    tree = cast_by_name["EcoRV"].brain
    sig0 = bake.compute_signature(scene)
    assert sig0 and sig0 != "__ERROR__"

    # 1) node.mute
    rel_node = next(n for n in tree.nodes if n.bl_idname == "PBNodeRelease")
    rel_node.mute = True
    assert bake.compute_signature(scene) != sig0, "signature ignored node.mute"
    rel_node.mute = False
    assert bake.compute_signature(scene) == sig0

    # 2) link.is_muted
    lk = tree.links[0]
    lk.is_muted = True
    assert bake.compute_signature(scene) != sig0, "signature ignored link.is_muted"
    lk.is_muted = False
    assert bake.compute_signature(scene) == sig0

    # 3) release_all
    orig_rel_all = bool(rel_node.release_all)
    rel_node.release_all = not orig_rel_all
    assert bake.compute_signature(scene) != sig0, "signature ignored release_all"
    rel_node.release_all = orig_rel_all
    assert bake.compute_signature(scene) == sig0

    # 4) parented box scale
    box_parent = bpy.data.objects.new("BoxParentHelper", None)
    scene.collection.objects.link(box_parent)
    try:
        s.box.parent = box_parent
        box_parent.scale = (1.5, 1.0, 1.0)
        bpy.context.view_layer.update()
        assert bake.compute_signature(scene) != sig0, "signature ignored parented box scale"
    finally:
        s.box.parent = None
        bpy.data.objects.remove(box_parent, do_unlink=True)
        bpy.context.view_layer.update()

    # 5) material & visual style
    sig_before_mat = bake.compute_signature(scene)
    enz_members, _, _ = geometry.resolve_puppet_drawables(bpy.context, cast_by_name["EcoRV"].puppet_id)
    sig_mat = bpy.data.materials.new("PB_SigTest_Mat")
    if len(enz_members[0].data.materials) == 0:
        enz_members[0].data.materials.append(None)
    old_slot_link = enz_members[0].material_slots[0].link
    old_slot_mat = enz_members[0].material_slots[0].material
    enz_members[0].material_slots[0].link = "OBJECT"
    enz_members[0].material_slots[0].material = sig_mat
    assert bake.compute_signature(scene) != sig_before_mat, "signature ignored material change"
    enz_members[0].material_slots[0].link = old_slot_link
    enz_members[0].material_slots[0].material = old_slot_mat

    sig_before_style = bake.compute_signature(scene)
    mol_id = next(iter(sm.molecules.keys()))
    _set_molecule_style(mol_id, "spheres")
    assert bake.compute_signature(scene) != sig_before_style, "signature ignored visual style change"

    # 7e. remove_cast purges dangling React UIDs!
    react_node = next(n for n in tree.nodes if n.bl_idname == "PBNodeReact")
    assert str(dna_uid) in react_node.input_cast_uids
    assert react_node.output_cast_uids != ""
    assert bpy.ops.pb_sim.remove_cast("EXEC_DEFAULT", cast_uid=dna_uid) == {"FINISHED"}
    assert str(dna_uid) not in react_node.input_cast_uids
    assert react_node.output_cast_uids == "", f"dangling derived output UIDs remained: {react_node.output_cast_uids!r}"

    # 7f. pb_sim.test_on_puppet: unwired FAIL does NOT enter PASS, and STOP restores template transforms!
    enz_cast = next(c for c in s.cast if c.name == "EcoRV")
    test_tree = bpy.data.node_groups.new("PB_TestPuppet_Brain", "PBBrainTree")
    enz_cast.brain = test_tree
    poses = geometry.poses_for_puppet(scene, enz_cast.puppet_id)
    assert len(poses) >= 2
    n_p1 = test_tree.nodes.new("PBNodePose")
    n_p1.pose_uid = poses[0].uid
    n_p1.start_here = True
    n_ch = test_tree.nodes.new("PBNodeChance")
    n_ch.chance_pct = 50.0
    n_p2 = test_tree.nodes.new("PBNodePose")
    n_p2.pose_uid = poses[1].uid
    test_tree.links.new(n_p1.outputs["Next"], n_ch.inputs["In"])
    test_tree.links.new(n_ch.outputs["Pass"], n_p2.inputs["In"])
    # Deliberately leave n_ch.outputs["Fail"] UNWIRED!

    # Displace template so START/PASS definitely move it and STOP restoration is observable.
    enz_ctrl = geometry.find_puppet_controller(scene, enz_cast.puppet_id)
    enz_ctrl.location = Vector((2.5, -1.5, 0.75))
    bpy.context.view_layer.update()
    pre_test_ctrl = enz_ctrl.matrix_basis.copy()
    pre_test_members = {m.name: m.matrix_basis.copy() for m in enz_members}

    assert bpy.ops.pb_sim.test_on_puppet("EXEC_DEFAULT", action="START", cast_uid=enz_cast.uid) == {"FINISHED"}
    assert s.test_puppet_node_id == n_p1.node_id
    assert bpy.ops.pb_sim.test_on_puppet("EXEC_DEFAULT", action="NEXT", cast_uid=enz_cast.uid) == {"FINISHED"}
    assert s.test_puppet_node_id == n_ch.node_id
    # Unwired FAIL must stay on Chance and NEVER fall through to Pass (n_p2)!
    assert bpy.ops.pb_sim.test_on_puppet("EXEC_DEFAULT", action="FAIL", cast_uid=enz_cast.uid) == {"FINISHED"}
    assert s.test_puppet_node_id == n_ch.node_id, "unwired FAIL illegally entered PASS!"
    # Now step PASS into n_p2, then STOP and verify template transforms restore!
    assert bpy.ops.pb_sim.test_on_puppet("EXEC_DEFAULT", action="PASS", cast_uid=enz_cast.uid) == {"FINISHED"}
    assert s.test_puppet_node_id == n_p2.node_id
    assert bpy.ops.pb_sim.test_on_puppet("EXEC_DEFAULT", action="STOP", cast_uid=enz_cast.uid) == {"FINISHED"}
    assert s.test_puppet_active is False
    assert _mat_close(enz_ctrl.matrix_basis, pre_test_ctrl, tol=1e-4)
    for m in enz_members:
        assert _mat_close(m.matrix_basis, pre_test_members[m.name], tol=1e-4)

    # 7g. Undo of equal-count molecular edit from Brain Editor resyncs properly!
    calls = []
    real_build = smod.build_outliner_hierarchy
    with monkeypatch.context() as mp:
        def _counting_build(ctx):
            calls.append(1)
            return real_build(ctx)

        mp.setattr(smod, "build_outliner_hierarchy", _counting_build)
        mp.setattr(smod, "_brain_editor_active", lambda context=None: True)
        mp.setattr(smod, "_undo_molecule_signature", [None])

        # First confirm a no-op Brain Editor undo takes the fast path (0 resyncs).
        smod.capture_molecule_signature_before_undo()
        smod.sync_molecule_list_after_undo()
        assert len(calls) == 0

        # Now perform an equal-count molecular edit (domain end changed) between undo_pre and undo_post!
        item = next(i for i in scene.molecule_list_items if i.identifier == mol_id)
        assert len(item.domains) > 0
        smod.capture_molecule_signature_before_undo()
        dom = item.domains[0]
        old_end = dom.end
        dom.end = old_end + 1
        try:
            smod.sync_molecule_list_after_undo()
            assert len(calls) == 1, "equal-count molecular undo from Brain Editor skipped full resync!"
        finally:
            dom.end = old_end

    # 7h. create_simulation uses dialog puppet checkboxes (all checked by default)
    #     instead of PB Outliner selection!
    H.reset_scene()
    hb = H.import_local("4hhb.pdb", "4hhb_allsel")
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    chains = [it.item_id for it in scene.outliner_items if it.item_type == "CHAIN" and it.parent_id == hb]
    assert len(chains) >= 2
    for pname, cid in (("P_Alpha", chains[0]), ("P_Beta", chains[1])):
        for it in scene.outliner_items:
            it.is_selected = (it.item_id == cid)
        assert bpy.ops.proteinblender.create_puppet("EXEC_DEFAULT", puppet_name=pname) == {"FINISHED"}

    alpha_id = next(it.item_id for it in scene.outliner_items if it.item_type == "PUPPET" and it.name == "P_Alpha")
    beta_id = next(it.item_id for it in scene.outliner_items if it.item_type == "PUPPET" and it.name == "P_Beta")

    # Select ONLY P_Alpha in the PB Outliner: default create_simulation still includes ALL puppets.
    for it in scene.outliner_items:
        it.is_selected = (it.item_id == alpha_id)
    for o in bpy.context.view_layer.objects:
        o.select_set(False)
    bpy.context.view_layer.objects.active = None

    assert bpy.ops.pb_sim.create_simulation("INVOKE_DEFAULT", example="SCENE") == {"FINISHED"}
    s2 = props.settings(scene)
    assert s2.created is True
    assert {c.name for c in s2.cast} == {"P_Alpha", "P_Beta"}, [c.name for c in s2.cast]

    # Unchecking P_Alpha in the dialog includes ONLY P_Beta even though P_Alpha is selected in Outliner.
    s2.cast.clear()
    s2.created = False
    assert bpy.ops.pb_sim.create_simulation(
        "EXEC_DEFAULT",
        example="SCENE",
        puppets=[
            {"puppet_id": alpha_id, "name": "P_Alpha", "include": False},
            {"puppet_id": beta_id, "name": "P_Beta", "include": True},
        ],
    ) == {"FINISHED"}
    assert s2.created is True
    assert {c.name for c in s2.cast} == {"P_Beta"}, [c.name for c in s2.cast]

    # Unchecking every puppet creates an empty simulation box cleanly.
    s2.cast.clear()
    s2.created = False
    assert bpy.ops.pb_sim.create_simulation(
        "EXEC_DEFAULT",
        example="SCENE",
        puppets=[
            {"puppet_id": alpha_id, "name": "P_Alpha", "include": False},
            {"puppet_id": beta_id, "name": "P_Beta", "include": False},
        ],
    ) == {"FINISHED"}
    assert s2.created is True
    assert len(s2.cast) == 0
