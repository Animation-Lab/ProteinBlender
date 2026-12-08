"""Integration tests for DNA/RNA Builder puppets, spline-bend poses, and Agent Simulation."""

import math
import bpy
import numpy as np
import pytest
from mathutils import Euler, Vector

import helpers as H

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _build_strand(
    nucleic_type="RNA",
    sequence="AUCGAUCGAUCGAUCGAUCG",
    double_stranded=False,
    style="ball_and_stick",
    name_prefix="RNA",
):
    scene = bpy.context.scene
    props = scene.dna_builder_props
    props.nucleic_type = nucleic_type
    props.input_mode = "MANUAL"
    props.sequence = sequence
    props.double_stranded = double_stranded
    props.winding_mode = "HELIX"
    props.style = style
    props.name_prefix = name_prefix
    before = set(H.sm().molecules)
    res = bpy.ops.proteinblender.build_dna("EXEC_DEFAULT")
    assert res == {"FINISHED"}
    (new_id,) = set(H.sm().molecules) - before
    return new_id, H.sm().molecules[new_id].object


def _select_outliner_only(item_ids):
    wanted = set(item_ids)
    for it in bpy.context.scene.outliner_items:
        it.is_selected = it.item_id in wanted


def _make_puppet(item_ids, name="StrandPuppet"):
    scene = bpy.context.scene
    _select_outliner_only(item_ids)
    res = bpy.ops.proteinblender.create_puppet("EXEC_DEFAULT", puppet_name=name)
    assert res == {"FINISHED"}
    puppet = next(
        it for it in scene.outliner_items
        if it.item_type == "PUPPET" and it.name == name
    )
    ctrl = bpy.data.objects[puppet.controller_object_name]
    return puppet.item_id, ctrl


def _add_bend(dna_obj):
    bpy.ops.object.select_all(action="DESELECT")
    dna_obj.select_set(True)
    bpy.context.view_layer.objects.active = dna_obj
    res = bpy.ops.proteinblender.dna_add_bend("EXEC_DEFAULT")
    assert res == {"FINISHED"}
    from proteinblender.dna_builder import bender
    return bender.get_bend_curve(dna_obj), bender.get_bend_nodes(dna_obj)


def _bend_arc(curve_obj, nodes, bow=0.28):
    """Bend a 3+ node rig into a smooth ~90-degree arc in curve-local +X/+Z,
    keeping curve arc length close to the strand's physical length."""
    rot = curve_obj.matrix_world.to_3x3().normalized()
    mid_idx = len(nodes) // 2
    delta_mid = rot @ Vector((bow, 0.0, -0.15 * abs(bow)))
    delta_top = rot @ Vector((1.4 * bow, 0.0, -1.0 * abs(bow)))
    nodes[mid_idx].matrix_world.translation = nodes[mid_idx].matrix_world.translation + delta_mid
    nodes[-1].matrix_world.translation = nodes[-1].matrix_world.translation + delta_top
    bpy.context.view_layer.update()


def _kabsch_rmsd(pts_a: np.ndarray, pts_b: np.ndarray) -> float:
    """Proper-rotation (SO(3)) Procrustes RMSD between two same-topology point clouds.

    Invariant to arbitrary rigid translation and rotation: 0.0 for identical shapes
    at any pose/position/orientation, and strictly positive for genuine non-rigid bending.
    """
    assert pts_a.shape == pts_b.shape and pts_a.ndim == 2 and pts_a.shape[1] == 3
    a = pts_a - pts_a.mean(axis=0)
    b = pts_b - pts_b.mean(axis=0)
    cov = a.T @ b
    u, _, vt = np.linalg.svd(cov)
    d = np.linalg.det(vt.T @ u.T)
    sign = np.diag([1.0, 1.0, -1.0 if d < 0.0 else 1.0])
    rot = vt.T @ sign @ u.T
    aligned = a @ rot.T
    diff = aligned - b
    return float(np.sqrt(np.mean(np.sum(diff * diff, axis=1))))


def _evaluated_mesh_local_points(obj):
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    dg.update()
    eo = obj.evaluated_get(dg)
    mesh = eo.to_mesh()
    try:
        n = len(mesh.vertices)
        assert n > 0, f"Evaluated mesh on {obj.name} has 0 vertices"
        co = np.empty(n * 3, dtype=np.float64)
        mesh.vertices.foreach_get("co", co)
        return co.reshape(-1, 3)
    finally:
        eo.to_mesh_clear()


def _evaluated_mesh_world_points(obj):
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    dg.update()
    eo = obj.evaluated_get(dg)
    mesh = eo.to_mesh()
    try:
        n = len(mesh.vertices)
        assert n > 0, f"Evaluated mesh on {obj.name} has 0 vertices"
        co = np.empty(n * 3, dtype=np.float64)
        mesh.vertices.foreach_get("co", co)
        pts = co.reshape(-1, 3)
        mat = np.array(eo.matrix_world, dtype=np.float64)
        return pts @ mat[:3, :3].T + mat[:3, 3]
    finally:
        eo.to_mesh_clear()


def _create_pose(name, puppet_ids):
    pids = ",".join(puppet_ids) if isinstance(puppet_ids, (list, tuple)) else str(puppet_ids)
    res = bpy.ops.proteinblender.create_pose("EXEC_DEFAULT", pose_name=name, puppet_ids=pids)
    assert res == {"FINISHED"}
    idx = len(bpy.context.scene.pose_library) - 1
    return idx, bpy.context.scene.pose_library[idx].uid


def _key_puppet(puppet_id, frame):
    scene = bpy.context.scene
    puppet = next(it for it in scene.outliner_items
                  if it.item_type == "PUPPET" and it.item_id == puppet_id)
    ctrl = bpy.data.objects[puppet.controller_object_name]
    return bpy.ops.proteinblender.create_keyframe(
        "EXEC_DEFAULT",
        frame_number=frame,
        puppet_items=[{
            "name": puppet.name,
            "puppet_id": puppet.item_id,
            "puppet_name": puppet.name,
            "controller_object_name": ctrl.name,
            "item_kind": "PUPPET",
            "use_puppet": True,
            "keyframe_location": True,
            "keyframe_rotation": True,
            "keyframe_scale": True,
            "keyframe_pose": True,
            "keyframe_color": True,
            "brownian_enabled": False,
        }],
    )


# ---------------------------------------------------------------------------
# 1. DNA / RNA Puppet Creation & Outliner Integration
# ---------------------------------------------------------------------------

def test_create_puppet_from_dna_and_rna(scene):
    """Both DNA and RNA Builder strands can be turned into puppets and moved via controller."""
    from proteinblender.core import puppets as puppet_core

    rna_id, rna_obj = _build_strand("RNA", "AUCGAUCGAUCG", False, "ball_and_stick", "RNA")
    dna_id, dna_obj = _build_strand("DNA", "ATCGATCGATCG", True, "cartoon", "DNA")

    rna_row = next(it for it in scene.outliner_items if it.item_id == rna_id)
    dna_row = next(it for it in scene.outliner_items if it.item_id == dna_id)
    assert rna_row.item_type == "DNA_RNA"
    assert dna_row.item_type == "DNA_RNA"
    assert puppet_core.is_component(rna_row)
    assert puppet_core.is_component(dna_row)

    rna_pid, rna_ctrl = _make_puppet([rna_id], "RNA Puppet")
    dna_pid, dna_ctrl = _make_puppet([dna_id], "DNA Puppet")

    assert rna_obj.parent == rna_ctrl
    assert dna_obj.parent == dna_ctrl

    # Reference rows exist under each puppet.
    assert any(it.item_id == f"{rna_pid}_ref_{rna_id}" for it in scene.outliner_items)
    assert any(it.item_id == f"{dna_pid}_ref_{dna_id}" for it in scene.outliner_items)

    # Moving the controller moves the strand rigidly.
    before = rna_obj.matrix_world.translation.copy()
    rna_ctrl.location += Vector((1.2, -0.5, 0.3))
    bpy.context.view_layer.update()
    after = rna_obj.matrix_world.translation.copy()
    assert (after - before - Vector((1.2, -0.5, 0.3))).length < 1e-4

    # Deleting the puppet unparents the strand without deleting it.
    assert bpy.ops.proteinblender.delete_puppet("EXEC_DEFAULT", puppet_id=rna_pid) == {"FINISHED"}
    assert rna_obj.name in bpy.data.objects
    assert rna_obj.parent is None


def test_add_bend_to_already_puppeted_and_moved_rna(scene):
    """Adding a bend rig after moving/rotating a puppeted RNA keeps the curve aligned."""
    rna_id, rna_obj = _build_strand("RNA", "AUCGAUCGAUCGAUCGAUCGAUCGAUCG", False, "ball_and_stick", "RNA")
    _pid, ctrl = _make_puppet([rna_id], "MovedRNA")

    ctrl.location = Vector((2.5, -1.0, 0.8))
    ctrl.rotation_mode = "QUATERNION"
    ctrl.rotation_quaternion = Euler((0.4, -0.3, 0.7)).to_quaternion()
    bpy.context.view_layer.update()

    pts_before = _evaluated_mesh_world_points(rna_obj)
    centroid_before = pts_before.mean(axis=0)

    curve_obj, nodes = _add_bend(rna_obj)
    assert curve_obj is not None and len(nodes) == 3
    assert curve_obj.parent == rna_obj

    # Adding the bend must NOT jump the strand away from the moved/rotated controller.
    pts_after_add = _evaluated_mesh_world_points(rna_obj)
    centroid_after_add = pts_after_add.mean(axis=0)
    assert float(np.linalg.norm(centroid_after_add - centroid_before)) < 0.025

    # Dragging the bend nodes non-rigidly bends the strand right where it stands.
    flat_pts = _evaluated_mesh_world_points(rna_obj)
    _bend_arc(curve_obj, nodes, bow=0.25)
    bent_pts = _evaluated_mesh_world_points(rna_obj)
    assert _kabsch_rmsd(bent_pts, flat_pts) > 0.025


# ---------------------------------------------------------------------------
# 2. Spline-Bend Pose Capture, Apply, Pivot Compensation & Resolution Changes
# ---------------------------------------------------------------------------

def test_rna_poses_restore_spline_bend_at_moved_controller_and_keep_colors(scene):
    """Straight and Bent RNA poses restore exact curvature even after moving/rotating the puppet."""
    rna_id, rna_obj = _build_strand("RNA", "AUCGAUCGAUCGAUCGAUCGAUCGAUCG", False, "ball_and_stick", "RNA")
    pid, ctrl = _make_puppet([rna_id], "FlexRNA")
    curve_obj, nodes = _add_bend(rna_obj)

    # Record initial per-base Color attribute values.
    color_attr = rna_obj.data.attributes.get("Color")
    assert color_attr is not None
    orig_colors = np.empty(len(rna_obj.data.vertices) * 4, dtype=np.float32)
    color_attr.data.foreach_get("color", orig_colors)

    straight_idx, _ = _create_pose("RNA Straight", [pid])
    straight_local = _evaluated_mesh_local_points(rna_obj)

    # Bend the strand into a strong arc and add twist on the middle node.
    _bend_arc(curve_obj, nodes, bow=0.28)
    nodes[1].rotation_euler.z += 0.6
    bpy.context.view_layer.update()
    bent_idx, _ = _create_pose("RNA Bent", [pid])
    bent_local = _evaluated_mesh_local_points(rna_obj)
    assert _kabsch_rmsd(bent_local, straight_local) > 0.025

    # Pose should NOT store bogus uniform color for nucleic-acid builder strands.
    pose_bent = scene.pose_library[bent_idx]
    assert pose_bent.dna_bend_states
    assert not any(t.has_color for t in pose_bent.transforms if not t.is_controller)

    # Move & rotate the puppet controller elsewhere in world space.
    target_loc = Vector((3.0, -2.0, 1.5))
    ctrl.location = target_loc.copy()
    ctrl.rotation_euler = Euler((0.5, 0.2, -0.8))
    bpy.context.view_layer.update()
    # Snapshot the bent strand at this rotated controller as ground truth (avoids
    # Blender's singular MINIMUM-twist 180° sign choice on a vertical +Z start handle).
    bent_at_moved = _evaluated_mesh_local_points(rna_obj)

    # Apply Straight pose: must straighten to exact geometry AND NOT drift the controller.
    assert bpy.ops.proteinblender.apply_pose(pose_index=straight_idx) == {"FINISHED"}
    assert (ctrl.matrix_world.translation - target_loc).length < 1e-4
    assert _kabsch_rmsd(_evaluated_mesh_local_points(rna_obj), straight_local) < 1e-3

    # Apply Bent pose: must bend right back vertex-for-vertex at the moved/rotated controller!
    assert bpy.ops.proteinblender.apply_pose(pose_index=bent_idx) == {"FINISHED"}
    assert (ctrl.matrix_world.translation - target_loc).length < 1e-4
    assert float(np.linalg.norm(_evaluated_mesh_local_points(rna_obj) - bent_at_moved, axis=1).max()) < 1e-3
    assert _kabsch_rmsd(_evaluated_mesh_local_points(rna_obj), straight_local) > 0.025

    # Verify per-base colors were not clobbered by pose application.
    after_colors = np.empty(len(rna_obj.data.vertices) * 4, dtype=np.float32)
    rna_obj.data.attributes["Color"].data.foreach_get("color", after_colors)
    assert np.allclose(orig_colors, after_colors, atol=1e-4)


def test_pose_before_add_bend_and_after_remove_bend(scene):
    """Unbent pose captured BEFORE Add Bend compensates pivot & straightens; Remove Bend recovers."""
    rna_id, rna_obj = _build_strand("RNA", "AUCGAUCGAUCGAUCGAUCGAUCGAUCG", False, "ball_and_stick", "RNA")
    pid, ctrl = _make_puppet([rna_id], "PreBendRNA")

    # Pose 1 captured BEFORE Add Bend (center pivot, no bend rig).
    pts_pre = _evaluated_mesh_world_points(rna_obj)
    center_pre = pts_pre.mean(axis=0)
    unbent_idx, _ = _create_pose("PreBend Straight", [pid])

    # Now add bend rig (shifts pivot to bottom by ~0.4 BU) and bend into a clear arc.
    curve_obj, nodes = _add_bend(rna_obj)
    _bend_arc(curve_obj, nodes, bow=0.28)
    pts_bent = _evaluated_mesh_world_points(rna_obj)
    assert _kabsch_rmsd(pts_bent, pts_pre) > 0.025
    bent_idx, _ = _create_pose("PostBend Curved", [pid])

    # Apply Pose 1: must straighten AND keep the strand centered where it started (pivot compensated!).
    assert bpy.ops.proteinblender.apply_pose(pose_index=unbent_idx) == {"FINISHED"}
    pts_restored_pre = _evaluated_mesh_world_points(rna_obj)
    assert _kabsch_rmsd(pts_restored_pre, pts_pre) < 2e-3
    center_restored = pts_restored_pre.mean(axis=0)
    assert abs(float(center_restored[2] - center_pre[2])) < 0.005
    assert float(np.linalg.norm(center_restored - center_pre)) < 0.025

    # Apply Pose 2: bends right back!
    assert bpy.ops.proteinblender.apply_pose(pose_index=bent_idx) == {"FINISHED"}
    assert _kabsch_rmsd(_evaluated_mesh_world_points(rna_obj), pts_bent) < 2e-3

    # Remove Bend completely, then Apply Pose 2: recreates bend rig and restores the bend!
    bpy.ops.object.select_all(action="DESELECT")
    rna_obj.select_set(True)
    bpy.context.view_layer.objects.active = rna_obj
    assert bpy.ops.proteinblender.dna_remove_bend("EXEC_DEFAULT") == {"FINISHED"}
    assert _kabsch_rmsd(_evaluated_mesh_world_points(rna_obj), pts_pre) < 2e-3

    assert bpy.ops.proteinblender.apply_pose(pose_index=bent_idx) == {"FINISHED"}
    assert _kabsch_rmsd(_evaluated_mesh_world_points(rna_obj), pts_bent) < 3e-3


def test_dna_pose_restores_across_bend_resolution_change(scene):
    """Changing bend node count between Pose 1 (3 nodes) and Pose 2 (5 nodes) still restores both."""
    from proteinblender.dna_builder import bender

    dna_id, dna_obj = _build_strand("DNA", "ATCGATCGATCGATCGATCG", True, "cartoon", "DNA")
    pid, _ctrl = _make_puppet([dna_id], "ResDNA")
    curve_obj, nodes3 = _add_bend(dna_obj)

    _bend_arc(curve_obj, nodes3, bow=0.22)
    pts_p1 = _evaluated_mesh_local_points(dna_obj)
    p1_idx, _ = _create_pose("Bend3Nodes", [pid])

    # Change resolution to 5 nodes and bend into a sharper curve.
    bpy.ops.object.select_all(action="DESELECT")
    dna_obj.select_set(True)
    bpy.context.view_layer.objects.active = dna_obj
    assert bpy.ops.proteinblender.dna_set_bend_resolution("EXEC_DEFAULT", n_points=5) == {"FINISHED"}
    nodes5 = bender.get_bend_nodes(dna_obj)
    assert len(nodes5) == 5
    nodes5[2].location += Vector((-0.45, 0.25, 0.0))
    bpy.context.view_layer.update()
    pts_p2 = _evaluated_mesh_local_points(dna_obj)
    assert _kabsch_rmsd(pts_p2, pts_p1) > 0.04
    p2_idx, _ = _create_pose("Bend5Nodes", [pid])

    assert bpy.ops.proteinblender.apply_pose(pose_index=p1_idx) == {"FINISHED"}
    assert _kabsch_rmsd(_evaluated_mesh_local_points(dna_obj), pts_p1) < 5e-3

    assert bpy.ops.proteinblender.apply_pose(pose_index=p2_idx) == {"FINISHED"}
    assert _kabsch_rmsd(_evaluated_mesh_local_points(dna_obj), pts_p2) < 5e-3


# ---------------------------------------------------------------------------
# 3. Keyframing & Edit-DNA Preservation Inside a Puppet
# ---------------------------------------------------------------------------

def test_keyframing_dna_puppet_animates_spline_bend(scene):
    """Applying Straight & Bent poses and keying the DNA puppet animates the bend smoothly."""
    rna_id, rna_obj = _build_strand("RNA", "AUCGAUCGAUCGAUCGAUCGAUCGAUCG", False, "ball_and_stick", "RNA")
    pid, _ctrl = _make_puppet([rna_id], "AnimRNA")
    curve_obj, nodes = _add_bend(rna_obj)

    straight_idx, _ = _create_pose("Straight", [pid])
    pts_flat = _evaluated_mesh_local_points(rna_obj)

    _bend_arc(curve_obj, nodes, bow=0.28)
    bent_idx, _ = _create_pose("Bent", [pid])
    pts_bent = _evaluated_mesh_local_points(rna_obj)
    full_rmsd = _kabsch_rmsd(pts_bent, pts_flat)
    assert full_rmsd > 0.025

    scene.frame_set(1)
    assert bpy.ops.proteinblender.apply_pose(pose_index=straight_idx) == {"FINISHED"}
    assert _key_puppet(pid, 1) == {"FINISHED"}

    scene.frame_set(30)
    assert bpy.ops.proteinblender.apply_pose(pose_index=bent_idx) == {"FINISHED"}
    assert _key_puppet(pid, 30) == {"FINISHED"}

    scene.frame_set(1)
    assert _kabsch_rmsd(_evaluated_mesh_local_points(rna_obj), pts_flat) < 2e-3

    scene.frame_set(30)
    assert _kabsch_rmsd(_evaluated_mesh_local_points(rna_obj), pts_bent) < 2e-3

    scene.frame_set(15)
    pts_mid = _evaluated_mesh_local_points(rna_obj)
    assert _kabsch_rmsd(pts_mid, pts_flat) > 0.2 * full_rmsd
    assert _kabsch_rmsd(pts_mid, pts_bent) > 0.2 * full_rmsd


def test_editing_dna_in_place_preserves_owning_puppet_and_bend(scene):
    """Editing a puppeted DNA/RNA strand's sequence keeps its puppet and bend rig intact."""
    from proteinblender.dna_builder import bender

    dna_id, dna_obj = _build_strand("DNA", "ATCGATCGATCG", True, "ball_and_stick", "DNA")
    pid, ctrl = _make_puppet([dna_id], "EditDNA")
    _curve, nodes = _add_bend(dna_obj)
    nodes[1].location += Vector((0.25, 0.0, 0.0))
    bpy.context.view_layer.update()

    # Edit sequence in-place via build_dna update mode.
    props = scene.dna_builder_props
    props.nucleic_type = "DNA"
    props.sequence = "ATCGATCGATCGATCG"
    props.double_stranded = True
    props.style = "cartoon"
    res = bpy.ops.proteinblender.build_dna("EXEC_DEFAULT", molecule_id_to_update=dna_id)
    assert res == {"FINISHED"}

    # Puppet and controller survived, and the rebuilt strand is parented to the controller.
    puppet = next((it for it in scene.outliner_items
                   if it.item_type == "PUPPET" and it.item_id == pid), None)
    assert puppet is not None
    assert ctrl.name in bpy.data.objects
    new_dna_obj = H.sm().molecules[dna_id].object
    assert new_dna_obj.parent == ctrl
    assert bender.get_bend_curve(new_dna_obj) is not None
    assert len(bender.get_bend_nodes(new_dna_obj)) == 3


# ---------------------------------------------------------------------------
# 4. Multi-Puppet Complex Docking & Dock Edit Mode with Protein + Bent RNA
# ---------------------------------------------------------------------------

def test_multi_puppet_dock_and_dock_edit_with_protein_and_bent_rna(scene):
    """A bent RNA puppet docks to a protein puppet via anchor-relative transforms and Dock Edit."""
    from proteinblender.agent_sim import docking

    mol_id = H.import_local("1ubq.pdb", "1ubq")
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    chain_row = next(
        it for it in scene.outliner_items
        if it.item_type == "CHAIN" and it.parent_id == mol_id
    )
    prot_pid, prot_ctrl = _make_puppet([chain_row.item_id], "Ubq")

    rna_id, rna_obj = _build_strand("RNA", "AUCGAUCGAUCGAUCG", False, "ball_and_stick", "RNA")
    rna_pid, rna_ctrl = _make_puppet([rna_id], "BoundRNA")
    curve_obj, nodes = _add_bend(rna_obj)
    _bend_arc(curve_obj, nodes, bow=0.18)
    rna_ctrl.location = prot_ctrl.location + Vector((0.45, 0.0, 0.0))
    bpy.context.view_layer.update()
    bent_local = _evaluated_mesh_local_points(rna_obj)

    # Capture multi-puppet docked pose [Protein, RNA].
    dock_idx, dock_uid = _create_pose("Ubq:RNA Dock", [prot_pid, rna_pid])
    dock_pose = scene.pose_library[dock_idx]
    rna_ctrl_entry = next(
        (t for t in dock_pose.transforms if t.puppet_id == rna_pid and t.is_controller),
        None,
    )
    assert rna_ctrl_entry is not None, "RNA puppet must emit an is_controller entry for docking"
    assert rna_ctrl_entry.has_anchor_relative
    assert rna_ctrl_entry.anchor_puppet_id == prot_pid

    # Move anchor protein & scramble RNA position + bend, then apply pose with use_anchor_relative.
    prot_ctrl.location += Vector((2.0, 1.0, -0.5))
    rna_ctrl.location += Vector((-3.0, 2.0, 1.0))
    nodes[1].location -= Vector((0.22, 0.0, 0.0))
    bpy.context.view_layer.update()

    assert bpy.ops.proteinblender.apply_pose(
        pose_index=dock_idx, use_anchor_relative=True
    ) == {"FINISHED"}
    expected_rna_loc = prot_ctrl.location + Vector((0.45, 0.0, 0.0))
    assert (rna_ctrl.matrix_world.translation - expected_rna_loc).length < 1e-3
    assert _kabsch_rmsd(_evaluated_mesh_local_points(rna_obj), bent_local) < 2e-3

    # Enter Dock Edit Mode, disturb RNA, then Cancel — must restore RNA transform & bend cleanly.
    before_loc = rna_ctrl.matrix_world.translation.copy()
    pose, _mode = docking.enter_dock_edit(bpy.context, dock_uid, prot_pid, rna_pid)
    assert pose is not None and scene.pb_dock_edit.active
    rna_ctrl.location += Vector((1.5, 0.0, 0.0))
    bpy.context.view_layer.update()
    docking.cancel_dock_edit(bpy.context)
    assert not scene.pb_dock_edit.active
    assert (rna_ctrl.matrix_world.translation - before_loc).length < 1e-3
    assert _kabsch_rmsd(_evaluated_mesh_local_points(rna_obj), bent_local) < 2e-3


# ---------------------------------------------------------------------------
# 5. Agent Simulation: Per-Pose Bent RNA Morphing (Shape Keys + Surface Swap)
# ---------------------------------------------------------------------------

def _wire_two_pose_brain(scene, cast_item, uid_a, uid_b, wait_frames=4.0, blend_frames=6):
    from proteinblender.agent_sim import brain_tree

    tree = brain_tree.create_default_brain(scene, cast_item, populate_poses=False)
    n1 = tree.nodes.new("PBNodePose").name
    n2 = tree.nodes.new("PBNodeWait").name
    n3 = tree.nodes.new("PBNodePose").name
    n4 = tree.nodes.new("PBNodeWait").name
    n5 = tree.nodes.new("PBNodeBackTo").name

    nodes = tree.nodes
    nodes[n1].pose_uid = uid_a
    nodes[n1].start_here = True
    nodes[n1].blend_frames = blend_frames
    nodes[n2].wait_mode = "FIXED"
    nodes[n2].wait_frames = wait_frames
    nodes[n3].pose_uid = uid_b
    nodes[n3].start_here = False
    nodes[n3].blend_frames = blend_frames
    nodes[n4].wait_mode = "FIXED"
    nodes[n4].wait_frames = wait_frames
    nodes[n5].target_node_id = nodes[n1].node_id

    for a, b in ((n1, n2), (n2, n3), (n3, n4), (n4, n5)):
        tree.links.new(nodes[a].outputs[0], nodes[b].inputs[0])
    return tree


def test_agent_sim_bent_rna_morphs_shape_keys_and_updates_beads(scene):
    """Bent RNA poses in Agent Simulation build per-pose beads, morph via Shape Keys, and clean up."""
    from proteinblender.agent_sim import bake, geometry, props as sim_props
    from proteinblender.dna_builder import bender

    rna_id, rna_obj = _build_strand("RNA", "AUCGAUCGAUCGAUCGAUCGAUCGAUCG", False, "ball_and_stick", "RNA")
    pid, _ctrl = _make_puppet([rna_id], "SimRNA")
    curve_obj, nodes = _add_bend(rna_obj)

    _s_idx, uid_straight = _create_pose("RNA Straight", [pid])
    live_straight = _evaluated_mesh_local_points(rna_obj)

    _bend_arc(curve_obj, nodes, bow=0.28)
    _b_idx, uid_bent = _create_pose("RNA Bent", [pid])
    live_bent = _evaluated_mesh_local_points(rna_obj)
    full_rmsd = _kabsch_rmsd(live_bent, live_straight)
    assert full_rmsd > 0.025

    # Leave the viewport on Bent to prove Pose 0 still snapshots Straight and restores live Bent!
    shape = geometry.build_puppet_shape(bpy.context, pid, [uid_straight, uid_bent])
    try:
        assert len(shape.members) == 1
        m = shape.members[0]
        assert m.deforms_across_poses is True
        assert len(m.pose_pieces) == 2
        assert len(shape.beads_per_pose) == 2
        assert shape.beads_per_pose[0].shape == shape.beads_per_pose[1].shape
        assert shape.bead_member_index is None  # uses per-pose linear bead blends
        # Per-pose collision beads must actually move between Straight and Bent!
        max_bead_shift = float(
            np.linalg.norm(shape.beads_per_pose[1] - shape.beads_per_pose[0], axis=1).max()
        )
        assert max_bead_shift > 0.8, f"Expected bent RNA beads to shift > 0.8 nm, got {max_bead_shift}"
    finally:
        geometry.release_frozen_datablocks(shape.frozen_datablocks)

    # Live authoring RNA must still be in its Bent state after build_puppet_shape!
    assert _kabsch_rmsd(_evaluated_mesh_local_points(rna_obj), live_bent) < 2e-3

    # Set up Agent Simulation with 2 copies switching Straight <-> Bent.
    _select_outliner_only([pid])
    assert bpy.ops.pb_sim.create_simulation("EXEC_DEFAULT", example="SCENE") == {"FINISHED"}
    s = sim_props.settings(scene)
    cast_item = s.cast[0]
    cast_item.count = 2
    _wire_two_pose_brain(scene, cast_item, uid_straight, uid_bent, wait_frames=4.0, blend_frames=6)
    s.frames = 35
    s.ns_per_frame = 0.5
    s.box_size_nm = (20.0, 20.0, 20.0)
    s.hide_originals = True
    sim_props.sync_box_from_props(scene)

    result = bake.simulate(bpy.context)
    assert result.position_nm.shape[0] == 35
    assert s.output_collection is not None

    # Hide Originals should have hidden the RNA strand AND its bend rig curve/nodes.
    assert rna_obj.hide_get()
    assert curve_obj.hide_get()
    assert all(n.hide_get() for n in nodes)

    # Inspect the first baked RNA instance: must have Relative Shape Keys animated across frames.
    baked_meshes = [
        o for o in s.output_collection.all_objects
        if o.type == "MESH" and o.data is not None and o.data.shape_keys is not None
    ]
    assert len(baked_meshes) == 2, f"Expected 2 shape-keyed RNA instances, got {len(baked_meshes)}"
    inst_obj = baked_meshes[0]
    sk = inst_obj.data.shape_keys
    assert "Basis" in sk.key_blocks and "PB_Pose_1" in sk.key_blocks

    # Verify the shape key actually animates through 0 -> intermediate -> 1 over the 35 frames!
    vals = []
    for f in range(1, 36):
        scene.frame_set(f)
        vals.append(float(sk.key_blocks["PB_Pose_1"].value))
    assert min(vals) < 0.05, f"Expected straight hold near 0.0, got min={min(vals)}"
    assert max(vals) > 0.95, f"Expected bent hold near 1.0, got max={max(vals)}"
    assert any(0.15 < v < 0.85 for v in vals), f"Expected smooth mid-blend weights, got {vals}"

    # Verify evaluated geometry on the baked instance matches live Straight & live Bent vertex-for-vertex!
    f_straight = 1 + int(np.argmin(vals))
    f_bent = 1 + int(np.argmax(vals))
    scene.frame_set(f_straight)
    baked_straight_pts = _evaluated_mesh_world_points(inst_obj)
    scene.frame_set(f_bent)
    baked_bent_pts = _evaluated_mesh_world_points(inst_obj)
    assert _kabsch_rmsd(baked_straight_pts, live_straight) < 3e-3
    assert _kabsch_rmsd(baked_bent_pts, live_bent) < 3e-3
    assert _kabsch_rmsd(baked_bent_pts, baked_straight_pts) > 0.025

    # Stale-bake signature changes when the RNA bend state is edited.
    sig_before = bake.compute_signature(scene)
    nodes[1].location += Vector((0.08, 0.0, 0.0))
    bpy.context.view_layer.update()
    sig_after = bake.compute_signature(scene)
    assert sig_after != sig_before

    # Clear simulation: originals + bend rig restored, zero orphan frozen datablocks or actions!
    bake.clear(scene)
    assert not rna_obj.hide_get()
    assert not all(n.hide_get() for n in bender.get_bend_nodes(rna_obj))
    leftover_meshes = [m for m in bpy.data.meshes if m.get(geometry.FROZEN_TAG)]
    leftover_actions = [a for a in bpy.data.actions if a.get(bake.ACTION_TAG)]
    assert leftover_meshes == [], f"Leaked frozen meshes: {leftover_meshes}"
    assert leftover_actions == [], f"Leaked sim actions: {leftover_actions}"


def test_agent_sim_bent_rna_surface_variable_topology_fallback(scene):
    """Variable-topology styles (Surface pre-bend vs post-bend) fall back to visibility swap."""
    from proteinblender.agent_sim import bake, geometry, props as sim_props
    from proteinblender.dna_builder import bender

    rna_id, rna_obj = _build_strand("RNA", "AUCGAUCGAUCGAUCGAUCG", False, "surface", "RNASurf")
    pid, _ctrl = _make_puppet([rna_id], "SurfRNA")

    # Pose 0 BEFORE Add Bend (center pivot -> marching-cubes vertex count A).
    _s_idx, uid_straight = _create_pose("Surf Straight", [pid])

    # Pose 1 AFTER Add Bend + curved (bottom pivot -> distinct marching-cubes vertex count B).
    curve_obj, nodes = _add_bend(rna_obj)
    _bend_arc(curve_obj, nodes, bow=0.22)
    _b_idx, uid_bent = _create_pose("Surf Bent", [pid])

    # Remove Bend before baking so Pose 0 snapshots pre-bend topology and Pose 1 temporarily
    # recreates the bent rig (distinct vertex count) and cleans it up afterwards.
    bpy.ops.object.select_all(action="DESELECT")
    rna_obj.select_set(True)
    bpy.context.view_layer.objects.active = rna_obj
    assert bpy.ops.proteinblender.dna_remove_bend("EXEC_DEFAULT") == {"FINISHED"}

    _select_outliner_only([pid])
    assert bpy.ops.pb_sim.create_simulation("EXEC_DEFAULT", example="SCENE") == {"FINISHED"}
    s = sim_props.settings(scene)
    cast_item = s.cast[0]
    cast_item.count = 1
    _wire_two_pose_brain(scene, cast_item, uid_straight, uid_bent, wait_frames=4.0, blend_frames=4)
    s.frames = 30
    s.ns_per_frame = 0.5
    s.box_size_nm = (18.0, 18.0, 18.0)
    sim_props.sync_box_from_props(scene)

    result = bake.simulate(bpy.context)
    assert result.position_nm.shape[0] == 30
    assert s.output_collection is not None
    # Live RNA had no bend rig before simulate(), so build_puppet_shape must leave it unbent.
    assert bender.get_bend_curve(rna_obj) is None

    # Confirm true variable-topology SWAP_OBJECTS path: 2 variant meshes with
    # mutually-exclusive visibility across frames and both poses shown during playback.
    mesh_objs = [o for o in s.output_collection.all_objects if o.type == "MESH"]
    assert len(mesh_objs) == 2, f"Expected 2 swapped surface variants, got {len(mesh_objs)}"
    assert all(o.data.shape_keys is None for o in mesh_objs)
    seen_visible = set()
    for f in range(1, 31):
        scene.frame_set(f)
        visible_now = [o for o in mesh_objs if not o.hide_viewport]
        assert len(visible_now) == 1, f"Frame {f}: expected 1 visible variant, got {len(visible_now)}"
        seen_visible.add(visible_now[0].name)
    assert len(seen_visible) == 2

    bake.clear(scene)
    assert [m for m in bpy.data.meshes if m.get(geometry.FROZEN_TAG)] == []
    assert [a for a in bpy.data.actions if a.get(bake.ACTION_TAG)] == []
