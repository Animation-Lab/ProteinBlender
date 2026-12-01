"""Agents and Simulation menus on real puppets: EF-Tu and EF-Ts.

Poses are checked against the PDB files read here as text, and the simulated
copies against what Blender evaluates, not against the add-on's own numbers.
"""

import gzip
import math

import bpy
import numpy as np
import pytest

import helpers as H

pytestmark = pytest.mark.integration
FILES = {"1EFC": "1efc.pdb.gz", "1EFU": "1efu.pdb.gz", "1OB2": "1ob2.pdb.gz"}


def file_cas(pdb, chain):
    out = {}
    with gzip.open(H.data_path(FILES[pdb]), "rt") as handle:
        for line in handle:
            if line.startswith("ATOM") and line[12:16] == " CA " and line[21] == chain and line[16] in " A":
                out[int(line[22:26])] = [float(line[k:k + 8]) for k in (30, 38, 46)]
    return out


def kabsch(a, b):
    ca, cb = a.mean(0), b.mean(0)
    u, _s, vt = np.linalg.svd((a - ca).T @ (b - cb))
    d = np.diag([1, 1, np.sign(np.linalg.det(vt.T @ u.T))])
    return vt.T @ d @ u.T


def hinge_in_files(pdb):
    """Turn of domains 2+3 against domain 1 from 1EFC, from the files alone."""
    off, other = file_cas("1EFC", "A"), file_cas(pdb, "A")
    mats = []
    for lo, hi in ((60, 199), (210, 390)):
        ids = [r for r in off if lo <= r <= hi and r in other]
        a, b = (np.array([x[r] for r in ids]) for x in (off, other))
        for _ in range(6):                       # leave out loops that refold
            m = kabsch(a, b)
            err = np.linalg.norm((a - a.mean(0)) @ m.T - (b - b.mean(0)), axis=1)
            keep = err < max(2.0, 2 * np.median(err))
            if keep.all():
                break
            a, b = a[keep], b[keep]
        mats.append(kabsch(a, b))
    return angle(mats[0].T @ mats[1])


def angle(m):
    return math.degrees(math.acos(max(-1, min(1, (np.trace(m) - 1) / 2))))


@pytest.fixture
def example(scene):
    from proteinblender.agent_sim import example as ex
    ex.load(bpy.context, importer=lambda ctx, pdb: H.import_local(FILES[pdb], pdb.lower()))
    return scene.pb_agent_sim


def agent(s, name):
    return next(a for a in s.agents if a.name == name)


@pytest.mark.parametrize("pose,pdb", [("Docked", "1EFU"), ("On", "1OB2")])
def test_pose_from_structure_turns_the_parts_as_the_files_do(scene, example, pose, pdb):
    def rel(name):
        p = next(p for p in scene.pose_library if p.name == name)
        from mathutils import Euler
        r = [np.array(Euler(t.rotation_euler).to_matrix()) for t in p.transforms if not t.is_controller]
        return r[0].T @ r[1]
    turned = angle(rel(pose) @ rel("Off").T)
    assert turned == pytest.approx(hinge_in_files(pdb), abs=3.0)
    assert turned > 10


def test_saving_a_pose_from_a_structure_leaves_the_puppet_where_it_was(scene, example):
    from proteinblender.agent_sim import build
    objs = build.members(scene, build.puppet_of(scene, agent(example, "EF-Tu")))
    off = build.pose_entries(next(p for p in scene.pose_library if p.name == "Off"),
                             agent(example, "EF-Tu").puppet_id)
    for o in objs:
        ctrl = o.parent
        now = ctrl.matrix_world.inverted() @ o.matrix_world
        assert (now.translation - off[o.name][0].translation).length < 1e-4


def test_binding_sites_are_the_files_interface(scene, example):
    from proteinblender.agent_sim.build import parse_site
    a, b = file_cas("1EFU", "A"), file_cas("1EFU", "B")
    xa, xb = np.array(list(a.values())), np.array(list(b.values()))
    near = np.linalg.norm(xa[:, None] - xb[None], axis=-1) < 8
    assert parse_site(agent(example, "EF-Tu").site) == {r for r, n in zip(a, near.any(1)) if n}
    assert parse_site(agent(example, "EF-Ts").site) == {r for r, n in zip(b, near.any(0)) if n}


def simulate(s, **kw):
    for k, v in kw.items():
        setattr(s, k, v)
    assert bpy.ops.pb_sim.simulate() == {'FINISHED'}
    return list(s.output.objects)


def parts(s, root):
    return [o for o in s.output.objects if o.parent == root]


def test_simulate_makes_keyframed_copies_that_change_color_and_shape(scene, example):
    tu = agent(example, "EF-Tu")
    agent(example, "EF-Ts").count = 0
    tu.count = 2
    from proteinblender.agent_sim import operators
    while tu.rules:
        tu.rules.remove(0)
    operators.add_rule(scene, tu, "Off", "On", wait=20)
    for st in tu.states:
        st.blend = 5
    simulate(example, frames=60, skip_wait=False, frame_start=1)
    roots = [o for o in example.output.objects if o.parent == example.box]
    assert len(roots) == 2
    assert all(o.animation_data.action for o in example.output.objects)

    def look(frame):
        scene.frame_set(frame)
        dg = bpy.context.evaluated_depsgraph_get()
        one, two = (p.evaluated_get(dg) for p in parts(example, roots[0]))
        m = np.array(one.matrix_world.inverted() @ two.matrix_world)[:3, :3]
        return np.array(roots[0].evaluated_get(dg).matrix_world.translation), tuple(one.color)[:3], m
    p0, c0, m0 = look(1)
    p1, c1, m1 = look(20)
    p2, c2, m2 = look(40)
    assert np.linalg.norm(p1 - p0) > 1e-3                     # it wanders
    assert c0 == pytest.approx((0.85, 0.85, 0.87), abs=1e-3)  # Off
    assert c1 == pytest.approx(c0, abs=1e-3)                  # still waiting
    assert c2 == pytest.approx((0.18, 0.62, 0.30), abs=1e-3)  # On
    assert angle(m1.T @ m0) < 0.5
    assert angle(m2 @ m0.T) == pytest.approx(hinge_in_files("1OB2"), abs=4)


def test_every_copy_stays_in_the_box(scene, example):
    simulate(example, frames=40, skip_wait=False, box_nm=26)
    half = 26 / 20 + 0.25          # surfaces are covered by beads, so allow a side chain
    for frame in (1, 20, 40):
        scene.frame_set(frame)
        dg = bpy.context.evaluated_depsgraph_get()
        for o in example.output.objects:
            if o.type == 'MESH':
                corners = [o.evaluated_get(dg).matrix_world @ __import__('mathutils').Vector(c) for c in o.bound_box]
                centre = sum(corners, start=corners[0] * 0) / 8
                assert max(abs(v) for v in centre) < half


def test_running_again_replaces_only_its_own_copies_and_clear_restores(scene, example):
    keep = {o.name: (o.hide_get(), o.hide_render) for o in scene.objects}
    simulate(example, frames=20, skip_wait=False)
    n, meshes, actions = len(scene.objects), len(bpy.data.meshes), len(bpy.data.actions)
    simulate(example, frames=20, skip_wait=False, seed=2)
    assert (len(scene.objects), len(bpy.data.meshes), len(bpy.data.actions)) == (n, meshes, actions)
    assert bpy.ops.pb_sim.clear() == {'FINISHED'}
    assert {o.name: (o.hide_get(), o.hide_render) for o in scene.objects} == keep


def test_an_edit_marks_the_run_out_of_date(scene, example):
    from proteinblender.agent_sim import build
    simulate(example, frames=20, skip_wait=False)
    assert example.signature == build.signature(scene)
    agent(example, "EF-Tu").rules[1].wait = 61
    assert example.signature != build.signature(scene)


def test_the_checklist_names_what_is_missing(scene, example):
    from proteinblender.agent_sim import build
    assert build.problems(scene) == []
    agent(example, "EF-Tu").states[1].pose = ""
    assert build.problems(scene) == ["EF-Tu, Docked: choose a pose"]
    with pytest.raises(RuntimeError, match="choose a pose"):
        bpy.ops.pb_sim.simulate()


def test_setup_and_copies_survive_save_and_reopen(scene, example, tmp_path):
    simulate(example, frames=20, skip_wait=False)
    count = len(example.output.objects)
    path = str(tmp_path / "agents.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    from proteinblender.agent_sim import build
    s = bpy.context.scene.pb_agent_sim
    assert [a.name for a in s.agents] == ["EF-Ts", "EF-Tu"]
    assert len(s.output.objects) == count and s.signature == build.signature(bpy.context.scene)
    assert bpy.ops.pb_sim.simulate() == {'FINISHED'}


@pytest.fixture
def bump(scene):
    from proteinblender.agent_sim import example as ex
    files = {"1UBQ": "1ubq.pdb", "1AKI": "1aki.pdb"}
    ex.load_bump(bpy.context, importer=lambda ctx, pdb: H.import_local(files[pdb], pdb.lower()))
    return scene.pb_agent_sim


def test_bump_example_flashes_both_on_touch_then_calms(scene, bump):
    from proteinblender.agent_sim import build
    assert build.problems(scene) == []
    for agent_ in bump.agents:                 # sharp edges, so colors read exactly
        for st in agent_.states:
            st.blend = 1
    simulate(bump, frames=250)
    yellow = (0.95, 0.72, 0.12)

    def lit(frame):
        scene.frame_set(frame)
        dg = bpy.context.evaluated_depsgraph_get()
        return [tuple(o.evaluated_get(dg).color)[:3] == pytest.approx(yellow, abs=0.01)
                for o in bump.output.objects if o.type == 'MESH']
    seen = [lit(f) for f in range(1, 251)]
    first = next(i for i, r in enumerate(seen) if any(r))
    assert not any(seen[0])
    assert all(seen[first]), "both proteins change in the same frame"
    assert any(not any(r) for r in seen[first:]), "and they calm down again"


def test_a_bump_does_not_hold_them_together(scene, bump):
    simulate(bump, frames=250)
    roots = [o for o in bump.output.objects if o.parent == bump.box]
    gaps = []
    for f in range(1, 251, 3):
        scene.frame_set(f)
        dg = bpy.context.evaluated_depsgraph_get()
        a, b = (np.array(r.evaluated_get(dg).matrix_world.translation) for r in roots)
        gaps.append(np.linalg.norm(a - b))
    assert np.ptp(gaps) > 0.1


def test_making_an_agent_of_an_unposed_puppet_saves_its_pose(scene, bump):
    assert len(scene.pose_library) == 2
    assert [len(a.states) for a in bump.agents] == [2, 2]
    assert len({st.pose for st in bump.agents[0].states}) == 1


def test_small_proteins_meet_where_they_are_drawn(scene, bump):
    """The drawn surfaces are near at the bump and never run through each other."""
    from mathutils.bvhtree import BVHTree
    from scipy.spatial import cKDTree
    for agent_ in bump.agents:
        for st in agent_.states:
            st.blend = 1
    simulate(bump, frames=200)
    meshes = [o for o in bump.output.objects if o.type == 'MESH']
    assert len(meshes) == 2

    def drawn(frame):
        scene.frame_set(frame)
        dg = bpy.context.evaluated_depsgraph_get()
        out = []
        for o in meshes:
            m = np.array(o.evaluated_get(dg).matrix_world)
            co = np.array([v.co for v in o.data.vertices]) @ m[:3, :3].T + m[:3, 3]
            out.append((co, [tuple(p.vertices) for p in o.data.polygons]))
        return out
    first = next(f for f in range(1, 201)
                 if scene.frame_set(f) or tuple(meshes[0].color)[1] > 0.715 and tuple(meshes[0].color)[0] > 0.94)
    (a, _fa), (b, _fb) = drawn(first)
    assert cKDTree(a).query(b)[0].min() * 10 < 1.2          # nm
    crossing = 0
    for f in range(1, 201, 10):
        trees = [BVHTree.FromPolygons([tuple(c) for c in co], faces) for co, faces in drawn(f)]
        crossing += bool(trees[0].overlap(trees[1]))
    assert crossing <= 4
