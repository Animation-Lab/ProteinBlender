"""Compressed trajectory cache playback and optional keyframe baking for agent_sim.

Verifies:
- Default Simulate produces zero simulation Actions (clean Dope Sheet) and stores
  a compact zlib-compressed cache blob on the PB Simulation collection.
- Cached playback matches Bake Keyframes across integer frames and subframes
  (root transforms, WALL_WRAP jumps, articulated poses, shape keys, React
  visibility, and per-copy pose colors).
- Bake Keyframes hands control to native Actions (so manual F-curve edits are
  preserved), and Remove Keyframes cleanly strips Actions back to cached playback.
- Compressed cache survives .blend save/reopen in a fresh Blender process and
  drives Cycles multi-frame animation renders without keyframes.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import bpy
import numpy as np
import pytest

import helpers as H

REPO_ROOT = Path(__file__).resolve().parents[2]


def _sim_actions():
    from proteinblender.agent_sim import bake
    return [a for a in bpy.data.actions if a.get(bake.ACTION_TAG)]


def _snapshot_objects(coll):
    """Capture observable transforms, visibility, shape keys, and color for every object."""
    bpy.context.view_layer.update()
    snap = {}
    for obj in sorted(coll.all_objects, key=lambda o: o.name):
        sk_vals = {}
        if obj.type == "MESH" and obj.data is not None and obj.data.shape_keys is not None:
            for kb in obj.data.shape_keys.key_blocks:
                if kb.name.startswith("PB_Pose_"):
                    sk_vals[kb.name] = float(kb.value)
        snap[obj.name] = {
            "loc": tuple(float(v) for v in obj.location),
            "quat": tuple(float(v) for v in obj.rotation_quaternion),
            "scale": tuple(float(v) for v in obj.scale),
            "hide_vp": bool(obj.hide_viewport),
            "hide_r": bool(obj.hide_render),
            "color": tuple(float(v) for v in obj.color),
            "sk": sk_vals,
        }
    return snap


def _assert_snapshots_close(a, b, tol=1e-3):
    assert set(a.keys()) == set(b.keys())
    for name in sorted(a.keys()):
        sa, sb = a[name], b[name]
        assert sa["hide_vp"] == sb["hide_vp"], f"{name} hide_viewport mismatch"
        assert sa["hide_r"] == sb["hide_r"], f"{name} hide_render mismatch"
        assert np.allclose(sa["loc"], sb["loc"], atol=tol), f"{name} loc {sa['loc']} != {sb['loc']}"
        # Quaternions q and -q (and unnormalized F-curve blends) represent the same rotation.
        qa = np.asarray(sa["quat"], dtype=np.float64)
        qb = np.asarray(sb["quat"], dtype=np.float64)
        qa = qa / max(float(np.linalg.norm(qa)), 1e-12)
        qb = qb / max(float(np.linalg.norm(qb)), 1e-12)
        assert abs(float(np.dot(qa, qb))) > 1.0 - 1e-4, f"{name} quat {qa} != {qb}"
        assert np.allclose(sa["scale"], sb["scale"], atol=tol), f"{name} scale mismatch"
        assert np.allclose(sa["color"], sb["color"], atol=tol), f"{name} color mismatch"
        assert set(sa["sk"].keys()) == set(sb["sk"].keys())
        for kb_name in sa["sk"]:
            assert sa["sk"][kb_name] == pytest.approx(sb["sk"][kb_name], abs=tol), (
                f"{name} shape key {kb_name} mismatch"
            )


def _setup_simple_sim(scene, count=4, frames=40, wall_mode="BOUNCE", seed=7):
    from proteinblender.agent_sim import props
    from proteinblender.panels import pose_library_panel

    mid = H.import_local("1ubq.pdb", "ubq")
    mol = H.sm().molecules[mid]
    for it in scene.outliner_items:
        it.is_selected = (it.item_type == "CHAIN" and it.parent_id == mid)
    assert bpy.ops.proteinblender.create_puppet(puppet_name="Ubq") == {"FINISHED"}
    pid = next(it.item_id for it in scene.outliner_items
               if it.item_type == "PUPPET" and it.name == "Ubq")

    assert bpy.ops.proteinblender.create_pose(pose_name="Free", puppet_ids=pid) == {"FINISHED"}
    assert bpy.ops.pb_sim.create_simulation("EXEC_DEFAULT") == {"FINISHED"}
    for it in scene.outliner_items:
        it.is_selected = (it.item_id == pid)
    assert bpy.ops.pb_sim.add_selected_puppets("EXEC_DEFAULT") == {"FINISHED"}

    s = props.settings(scene)
    s.cast[0].count = count
    s.frames = frames
    s.ns_per_frame = 1.0
    s.seed = seed
    s.wall_mode = wall_mode
    s.box_size_nm = (16.0, 16.0, 16.0)
    return s, mol


def test_default_simulate_creates_zero_actions_and_smaller_blend(scene, sm, monkeypatch, tmp_path):
    """Default Simulate uses compressed cache (0 Actions) and produces a smaller .blend."""
    from proteinblender.agent_sim import cache
    from proteinblender.panels import pose_library_panel

    monkeypatch.setattr(pose_library_panel, "capture_pose_preview", lambda *a, **k: False)
    s, _ = _setup_simple_sim(scene, count=8, frames=200, seed=3)

    assert bpy.ops.pb_sim.simulate("EXEC_DEFAULT") == {"FINISHED"}
    assert s.output_collection is not None
    assert _sim_actions() == []
    assert cache.has_cache(scene) is True
    assert cache.is_baked_keyframes(scene) is False
    assert cache.cache_size_bytes(scene) > 0
    for obj in s.output_collection.all_objects:
        assert not (obj.animation_data and obj.animation_data.action)

    cached_blend = tmp_path / "sim_cached.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(cached_blend))
    cached_size = cached_blend.stat().st_size

    assert bpy.ops.pb_sim.bake_keyframes("EXEC_DEFAULT") == {"FINISHED"}
    assert cache.is_baked_keyframes(scene) is True
    assert len(_sim_actions()) >= 1

    baked_blend = tmp_path / "sim_baked.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(baked_blend))
    baked_size = baked_blend.stat().st_size

    assert cached_size < baked_size, (
        f"expected cached .blend ({cached_size} B) smaller than baked ({baked_size} B)"
    )

    # Remove Keyframes switches cleanly back to cached playback with zero Actions.
    assert bpy.ops.pb_sim.unbake_keyframes("EXEC_DEFAULT") == {"FINISHED"}
    assert cache.is_baked_keyframes(scene) is False
    assert _sim_actions() == []
    for obj in s.output_collection.all_objects:
        assert not (obj.animation_data and obj.animation_data.action)


def test_cached_and_baked_playback_match_across_frames_subframes_and_ecorv(scene, sm, monkeypatch):
    """Cached playback matches native baked F-curves on EcoRV (articulated + React + DNA)."""
    from proteinblender.agent_sim import cache, examples, props
    from proteinblender.panels import pose_library_panel

    monkeypatch.setattr(pose_library_panel, "capture_pose_preview", lambda *a, **k: False)
    examples.load_example(bpy.context, "ECORV")
    s = props.settings(scene)
    for c in s.cast:
        if c.name == "EcoRV":
            c.count = 1
        elif c.name == "DNA":
            c.count = 1
    s.frames = 24
    s.ns_per_frame = 0.5
    s.seed = 9
    s.skip_idle_wait = False

    assert bpy.ops.pb_sim.simulate("EXEC_DEFAULT") == {"FINISHED"}
    assert _sim_actions() == []
    assert cache.has_cache(scene) and not cache.is_baked_keyframes(scene)

    probe_times = [(1, 0.0), (5, 0.0), (5, 0.4), (12, 0.0), (12, 0.75), (24, 0.0)]
    cached_snaps = {}
    for f, sub in probe_times:
        scene.frame_set(f, subframe=sub)
        cached_snaps[(f, sub)] = _snapshot_objects(s.output_collection)

    # Verify agents actually moved between frame 1 and frame 24 under cached playback.
    roots = [o.name for o in s.output_collection.all_objects
             if o.parent is None and "pb_sim_instance_idx" in o]
    moved = any(
        float(np.linalg.norm(
            np.array(cached_snaps[(24, 0.0)][r]["loc"])
            - np.array(cached_snaps[(1, 0.0)][r]["loc"])
        )) > 1e-3
        for r in roots
    )
    assert moved, "cached simulation roots did not move across frames"

    # Now bake keyframes and assert exact parity across every frame and subframe.
    assert bpy.ops.pb_sim.bake_keyframes("EXEC_DEFAULT") == {"FINISHED"}
    assert cache.is_baked_keyframes(scene) and len(_sim_actions()) >= 1
    for f, sub in probe_times:
        scene.frame_set(f, subframe=sub)
        baked_snap = _snapshot_objects(s.output_collection)
        _assert_snapshots_close(cached_snaps[(f, sub)], baked_snap, tol=1e-3)

    # Unbake and assert playback returns identically to cached snapshots.
    assert bpy.ops.pb_sim.unbake_keyframes("EXEC_DEFAULT") == {"FINISHED"}
    assert _sim_actions() == []
    for f, sub in [(1, 0.0), (12, 0.75), (24, 0.0)]:
        scene.frame_set(f, subframe=sub)
        unbaked_snap = _snapshot_objects(s.output_collection)
        _assert_snapshots_close(cached_snaps[(f, sub)], unbaked_snap, tol=1e-3)


def test_baked_mode_does_not_overwrite_manual_fcurve_edits(scene, sm, monkeypatch):
    """Once baked to keyframes, the cache handler steps aside so user F-curve edits win."""
    from proteinblender.agent_sim import cache
    from proteinblender.panels import pose_library_panel
    from proteinblender.utils.animation import get_fcurves_from_action

    monkeypatch.setattr(pose_library_panel, "capture_pose_preview", lambda *a, **k: False)
    s, _ = _setup_simple_sim(scene, count=2, frames=15, seed=4)
    assert bpy.ops.pb_sim.simulate("EXEC_DEFAULT") == {"FINISHED"}
    assert bpy.ops.pb_sim.bake_keyframes("EXEC_DEFAULT") == {"FINISHED"}
    assert cache.is_baked_keyframes(scene) is True

    root = next(o for o in s.output_collection.all_objects
                if o.parent is None and "pb_sim_instance_idx" in o)
    loc_x = next(
        fc for fc in get_fcurves_from_action(root.animation_data.action, root.animation_data)
        if fc.data_path == "location" and fc.array_index == 0
    )
    for kp in loc_x.keyframe_points:
        if round(kp.co[0]) == 5:
            kp.co[1] = 12.345
    loc_x.update()

    scene.frame_set(5)
    assert root.location.x == pytest.approx(12.345, abs=1e-4)


def test_wall_wrap_subframe_holds_constant_across_boundary(scene, sm, monkeypatch):
    """WALL_WRAP cached playback holds constant across wrap jumps just like baked F-curves."""
    from proteinblender.agent_sim import cache
    from proteinblender.panels import pose_library_panel

    monkeypatch.setattr(pose_library_panel, "capture_pose_preview", lambda *a, **k: False)
    s, _ = _setup_simple_sim(scene, count=6, frames=80, wall_mode="WRAP", seed=11)
    s.ns_per_frame = 4.0
    s.box_size_nm = (8.0, 8.0, 8.0)

    assert bpy.ops.pb_sim.simulate("EXEC_DEFAULT") == {"FINISHED"}
    decoded = cache.get_decoded_cache(scene)
    assert decoded is not None
    crossing_pair = None
    for inst in decoded.instances:
        if inst.wrap_crossings:
            crossing_pair = (inst.root_name, decoded.frame_start + inst.wrap_crossings[0])
            break
    assert crossing_pair is not None, "expected at least one WALL_WRAP crossing"

    root_name, cross_frame = crossing_pair
    root = bpy.data.objects[root_name]
    scene.frame_set(cross_frame, subframe=0.0)
    p0 = tuple(root.location)
    scene.frame_set(cross_frame, subframe=0.5)
    p_mid = tuple(root.location)
    assert np.allclose(p_mid, p0, atol=1e-5), "WALL_WRAP subframe interpolated across box interior"


def test_cached_playback_survives_blend_save_and_reopen(scene, sm, monkeypatch, tmp_path):
    """A saved .blend with 0 Actions replays the exact cached trajectory in a fresh Blender."""
    from proteinblender.agent_sim import cache
    from proteinblender.panels import pose_library_panel

    monkeypatch.setattr(pose_library_panel, "capture_pose_preview", lambda *a, **k: False)
    s, _ = _setup_simple_sim(scene, count=3, frames=20, seed=5)
    assert bpy.ops.pb_sim.simulate("EXEC_DEFAULT") == {"FINISHED"}
    assert _sim_actions() == []

    expected = {}
    for f in (1, 10, 20):
        scene.frame_set(f)
        expected[str(f)] = {
            o.name: list(o.location)
            for o in s.output_collection.all_objects
            if o.parent is None and "pb_sim_instance_idx" in o
        }

    blend_path = tmp_path / "cached_reopen.blend"
    out_json = tmp_path / "cached_reopen.json"
    probe_py = tmp_path / "probe_cached.py"
    bpy.ops.wm.save_as_mainfile(filepath=str(blend_path))

    probe_py.write_text(
        "import bpy, json, sys\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "import proteinblender\n"
        "proteinblender._test_register()\n"
        "from proteinblender.agent_sim import bake, cache\n"
        "scene = bpy.context.scene\n"
        "coll = scene.pb_agent_sim.output_collection\n"
        "out = {\n"
        "    'actions': [a.name for a in bpy.data.actions if a.get(bake.ACTION_TAG)],\n"
        "    'has_cache': cache.has_cache(scene),\n"
        "    'baked': cache.is_baked_keyframes(scene),\n"
        "    'frames': {},\n"
        "}\n"
        "for f in (1, 10, 20):\n"
        "    scene.frame_set(f)\n"
        "    out['frames'][str(f)] = {\n"
        "        o.name: list(o.location) for o in coll.all_objects\n"
        "        if o.parent is None and 'pb_sim_instance_idx' in o\n"
        "    }\n"
        f"open({str(out_json)!r}, 'w').write(json.dumps(out))\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            bpy.app.binary_path, "--background", "--factory-startup",
            "--python-exit-code", "1",
            str(blend_path), "--python", str(probe_py),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"subprocess failed:\n{proc.stdout}\n{proc.stderr}"
    reloaded = json.loads(out_json.read_text())
    assert reloaded["actions"] == []
    assert reloaded["has_cache"] is True
    assert reloaded["baked"] is False
    for f_str, roots_expected in expected.items():
        for name, loc in roots_expected.items():
            assert np.allclose(reloaded["frames"][f_str][name], loc, atol=1e-4)


def test_cached_playback_drives_cycles_animation_render(scene, sm, monkeypatch, tmp_path):
    """Multi-frame Cycles animation render updates object positions with 0 keyframes."""
    from proteinblender.panels import pose_library_panel

    monkeypatch.setattr(pose_library_panel, "capture_pose_preview", lambda *a, **k: False)
    s, _ = _setup_simple_sim(scene, count=2, frames=10, seed=2)
    s.ns_per_frame = 5.0
    assert bpy.ops.pb_sim.simulate("EXEC_DEFAULT") == {"FINISHED"}
    assert _sim_actions() == []

    cam_data = bpy.data.cameras.new("CacheAnimCam")
    cam = bpy.data.objects.new("CacheAnimCam", cam_data)
    scene.collection.objects.link(cam)
    cam.location = (0.0, -4.5, 0.0)
    cam.rotation_euler = (1.5707963, 0.0, 0.0)
    scene.camera = cam

    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 1
    scene.render.resolution_x = 48
    scene.render.resolution_y = 48
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.frame_start = 1
    scene.frame_end = 3
    scene.render.filepath = str(tmp_path / "frame_")

    bpy.ops.render.render(animation=True)

    imgs = []
    for f in (1, 2, 3):
        p = tmp_path / f"frame_{f:04d}.png"
        assert p.is_file(), f"missing rendered frame {p}"
        img = bpy.data.images.load(str(p))
        try:
            arr = np.array(img.pixels[:], dtype=np.float32).reshape(-1, 4)
            imgs.append(arr)
        finally:
            bpy.data.images.remove(img)

    # Foreground is visible and moves across frames during animation render.
    assert all(int((a[:, 3] > 0.01).sum()) > 10 for a in imgs)
    assert not np.allclose(imgs[0], imgs[2], atol=1e-2), "rendered frames did not animate under cached playback"


def test_resimulate_and_clear_clean_up_baked_actions_and_cache(scene, sm, monkeypatch):
    """Simulate Again and Clear leave zero stray Actions or stale memory caches."""
    from proteinblender.agent_sim import cache
    from proteinblender.panels import pose_library_panel

    monkeypatch.setattr(pose_library_panel, "capture_pose_preview", lambda *a, **k: False)
    s, _ = _setup_simple_sim(scene, count=2, frames=12, seed=8)
    assert bpy.ops.pb_sim.simulate("EXEC_DEFAULT") == {"FINISHED"}
    assert bpy.ops.pb_sim.bake_keyframes("EXEC_DEFAULT") == {"FINISHED"}
    assert len(_sim_actions()) >= 1

    # Simulate Again replaces baked Actions with a fresh cached run.
    assert bpy.ops.pb_sim.simulate("EXEC_DEFAULT") == {"FINISHED"}
    assert _sim_actions() == []
    assert cache.has_cache(scene) and not cache.is_baked_keyframes(scene)

    # Bake again, then Clear: zero Actions and zero cache remain.
    assert bpy.ops.pb_sim.bake_keyframes("EXEC_DEFAULT") == {"FINISHED"}
    assert len(_sim_actions()) >= 1
    assert bpy.ops.pb_sim.clear("EXEC_DEFAULT") == {"FINISHED"}
    assert _sim_actions() == []
    assert cache.has_cache(scene) is False
    assert s.output_collection is None
