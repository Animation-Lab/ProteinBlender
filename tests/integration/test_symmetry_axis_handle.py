"""Draggable and rotatable symmetry axis handle for generated assemblies.

Reproduces the user workflow that motivated this feature: importing 1ATN,
building a C5 ring from Chain A alone (whose PDB origin sits far from the
chain, creating a wide ring with gaps), toggling the axis handle, dragging it
closer to Chain A to tighten the ring live, and rotating it to tilt the ring
plane.

Every assertion reads the actual evaluated geometry out of Blender's depsgraph
rather than trusting internal helper outputs.
"""

import math

import bpy
import numpy as np
import pytest
from mathutils import Euler, Vector

import helpers as H

WORLD_SCALE = 0.01  # Blender units per Angstrom


def _handle_mod():
    from proteinblender.core import symmetry_axis_handle
    return symmetry_axis_handle


def _axes_mod():
    from proteinblender.core import symmetry_axes
    return symmetry_axes


def _assembly_core():
    from proteinblender.core import assembly
    return assembly


def _import(fixture, ident):
    mol_id = H.import_local(fixture, ident)
    bpy.context.view_layer.update()
    return H.sm().molecules[mol_id]


def _chain_target(molecule, chain_letter):
    for row in bpy.context.scene.outliner_items:
        if (row.item_type == "CHAIN" and row.parent_id == molecule.identifier
                and chain_letter in row.name):
            return row.item_id
    raise AssertionError(f"Chain {chain_letter!r} row not found for {molecule.identifier}")


def _domain_object(molecule, chain_letter=None):
    for domain in molecule.domains.values():
        if domain.object is None:
            continue
        if chain_letter is None or str(domain.chain_id) == str(chain_letter):
            return domain.object
    raise AssertionError(f"No domain object for {molecule.identifier} chain={chain_letter}")


def _sync_depsgraph():
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    depsgraph.update()
    return depsgraph


def _copy_centroids(obj_name):
    """True world-space geometric centroid of every drawn copy of ``obj_name``."""
    depsgraph = _sync_depsgraph()
    centroids = []
    for instance in depsgraph.object_instances:
        if not (instance.is_instance and instance.parent is not None
                and instance.parent.original.name == obj_name):
            continue
        inst_obj = instance.object
        mat = np.array(instance.matrix_world, dtype=np.float64)
        coords = None
        if inst_obj.type == "MESH" and len(inst_obj.data.vertices):
            flat = np.empty(len(inst_obj.data.vertices) * 3, dtype=np.float64)
            inst_obj.data.vertices.foreach_get("co", flat)
            coords = flat.reshape(-1, 3)
        elif inst_obj.type == "POINTCLOUD" and len(inst_obj.data.points):
            flat = np.empty(len(inst_obj.data.points) * 3, dtype=np.float64)
            inst_obj.data.attributes["position"].data.foreach_get("vector", flat)
            coords = flat.reshape(-1, 3)
        if coords is not None and len(coords):
            local_mean = coords.mean(axis=0)
            world_mean = mat[:3, :3] @ local_mean + mat[:3, 3]
        else:
            world_mean = mat[:3, 3]
        centroids.append(world_mean)
    return np.array(centroids, dtype=np.float64)


def _plain_centroid(obj):
    """True world-space geometric centroid of a non-instanced object."""
    depsgraph = _sync_depsgraph()
    eval_obj = obj.evaluated_get(depsgraph)
    mat = np.array(eval_obj.matrix_world, dtype=np.float64)
    if eval_obj.type == "MESH" and len(eval_obj.data.vertices):
        flat = np.empty(len(eval_obj.data.vertices) * 3, dtype=np.float64)
        eval_obj.data.vertices.foreach_get("co", flat)
        local_mean = flat.reshape(-1, 3).mean(axis=0)
        return mat[:3, :3] @ local_mean + mat[:3, 3]
    return mat[:3, 3]


def _radial_distances(points, axis_origin, axis_dir):
    """Perpendicular distance of each point from the line (axis_origin, axis_dir)."""
    d = np.asarray(axis_dir, dtype=np.float64)
    d = d / np.linalg.norm(d)
    rel = points - np.asarray(axis_origin, dtype=np.float64)
    along = (rel @ d)[:, None] * d[None, :]
    perp = rel - along
    return np.linalg.norm(perp, axis=1)


def _same_line(a, b, tol=1e-3):
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    a /= np.linalg.norm(a)
    b /= np.linalg.norm(b)
    return float(np.linalg.norm(a - b)) < tol or float(np.linalg.norm(a + b)) < tol


def _build_generated(scene, target_id, kind="C", order=5, axis=(0.0, 0.0, 1.0),
                     centre=(0.0, 0.0, 0.0), count=6, rise=27.5, twist=-166.7):
    scene.pb_symmetry_kind = kind
    scene.pb_symmetry_order = order
    scene.pb_symmetry_count = count
    scene.pb_symmetry_rise = rise
    scene.pb_symmetry_twist = twist
    scene.pb_symmetry_axis = axis
    scene.pb_symmetry_centre = centre
    assert bpy.ops.molecule.symmetry_dialog(
        "EXEC_DEFAULT", target_id=target_id, source="GENERATED") == {"FINISHED"}


def _stranded_handle_objects():
    mod = _handle_mod()
    return [
        obj.name for obj in bpy.data.objects
        if obj.get(mod.IS_HANDLE_PROP, False) or obj.get(mod.IS_LINE_PROP, False)
    ]


# --------------------------------------------------------------------------
# Core 1ATN C5 workflow: spawn without jumping, drag to tighten, rotate to tilt
# --------------------------------------------------------------------------

def test_spawning_the_axis_handle_moves_nothing(scene, sm):
    """Turning the handle on must place it on the current axis without jumping copies."""
    mol = _import("1atn.pdb", "atn")
    chain_a_id = _chain_target(mol, "A")
    chain_a_obj = _domain_object(mol, "A")
    _build_generated(scene, chain_a_id, kind="C", order=5)

    before = _copy_centroids(chain_a_obj.name)
    assert len(before) == 5

    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}

    mod = _handle_mod()
    handle = mod.get_axis_handle(mol)
    line = mod.get_axis_line(handle)
    assert handle is not None and handle.type == "EMPTY"
    assert handle.hide_render is True and handle.show_in_front is True
    assert line is not None and line.type == "CURVE"
    assert line.hide_render is True and line.hide_select is True
    assert line.parent == handle
    assert handle.select_get() is True
    assert bpy.context.view_layer.objects.active == handle

    after = _copy_centroids(chain_a_obj.name)
    assert len(after) == 5
    for a, b in zip(before, after):
        assert float(np.linalg.norm(a - b)) < 1e-4


def test_dragging_axis_handle_tightens_1atn_chain_a_into_a_small_c5_ring(scene, sm):
    """Janet's exact scenario: drag the C5 axis handle near 1ATN Chain A live."""
    mol = _import("1atn.pdb", "atn")
    chain_a_id = _chain_target(mol, "A")
    chain_a_obj = _domain_object(mol, "A")
    _build_generated(scene, chain_a_id, kind="C", order=5)

    initial = _copy_centroids(chain_a_obj.name)
    assert len(initial) == 5
    initial_radius_a = float(np.linalg.norm(initial - initial.mean(axis=0), axis=1).mean()) / WORLD_SCALE
    # 1ATN Chain A's atoms sit far from the PDB origin, so the default ring is wide.
    assert initial_radius_a > 50.0, f"expected wide default 1ATN ring, got {initial_radius_a:.1f} A"

    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    handle = _handle_mod().get_axis_handle(mol)

    # Copy 0 is the original Chain A; place the handle 25 A away in +X from it.
    copy0_world = initial[0]
    target_world = Vector(copy0_world) + Vector((25.0 * WORLD_SCALE, 0.0, 0.0))
    target_local = chain_a_obj.matrix_world.inverted() @ target_world
    handle.location = target_local
    # Live update via depsgraph only -- no build operator call.
    _sync_depsgraph()

    after = _copy_centroids(chain_a_obj.name)
    assert len(after) == 5
    axis_world = np.array(handle.matrix_world.translation, dtype=np.float64)
    axis_dir = np.array(handle.matrix_world.to_3x3() @ Vector((0.0, 0.0, 1.0)), dtype=np.float64)

    radii_a = _radial_distances(after, axis_world, axis_dir) / WORLD_SCALE
    # Every one of the 5 copies now sits on a tight 25 A ring around the handle.
    assert np.allclose(radii_a, 25.0, atol=0.5), f"expected 25 A ring, got {radii_a}"
    assert radii_a.mean() < initial_radius_a * 0.6

    # Verify the 5 copies span 72-degree steps around the axis.
    rel = after - axis_world
    angles = np.sort(np.degrees(np.arctan2(rel[:, 1], rel[:, 0])))
    gaps = np.diff(np.append(angles, angles[0] + 360.0))
    assert np.allclose(gaps, 72.0, atol=0.5), f"expected 72 deg C5 steps, got {gaps}"

    # Recorded build parameters must reflect the dragged centre.
    params = _assembly_core().built_build_params(mol)
    assert "centre" in params
    assert float(np.linalg.norm(np.array(params["centre"]))) > 1.0


def test_rotating_axis_handle_tilts_the_ring_plane_live(scene, sm):
    """Rotating the handle tilts the symmetry axis and the ring plane live."""
    mol = _import("1atn.pdb", "atn")
    chain_a_id = _chain_target(mol, "A")
    chain_a_obj = _domain_object(mol, "A")
    _build_generated(scene, chain_a_id, kind="C", order=5)

    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    handle = _handle_mod().get_axis_handle(mol)

    # First tighten the ring, then tilt the axis 90 degrees about X (Z -> -Y).
    initial = _copy_centroids(chain_a_obj.name)
    target_world = Vector(initial[0]) + Vector((30.0 * WORLD_SCALE, 0.0, 0.0))
    handle.location = chain_a_obj.matrix_world.inverted() @ target_world
    handle.rotation_mode = "XYZ"
    handle.rotation_euler = Euler((math.pi / 2.0, 0.0, 0.0), "XYZ")
    _sync_depsgraph()

    after = _copy_centroids(chain_a_obj.name)
    assert len(after) == 5
    axis_world = np.array(handle.matrix_world.translation, dtype=np.float64)
    axis_dir = np.array(
        (handle.matrix_world.to_3x3() @ Vector((0.0, 0.0, 1.0))).normalized(),
        dtype=np.float64,
    )
    assert _same_line(axis_dir, (0.0, -1.0, 0.0), tol=1e-4)

    # All 5 copies must lie in a single plane perpendicular to the tilted axis.
    projections = (after - axis_world) @ axis_dir
    assert float(np.ptp(projections)) < 1e-3, f"ring is not planar perpendicular to axis: {projections}"
    radii_a = _radial_distances(after, axis_world, axis_dir) / WORLD_SCALE
    assert np.allclose(radii_a, radii_a[0], atol=0.5)

    # Flip 180 degrees to -Z to exercise the anti-parallel quaternion case too.
    handle.rotation_euler = Euler((math.pi, 0.0, 0.0), "XYZ")
    _sync_depsgraph()
    params = _assembly_core().built_build_params(mol)
    assert np.allclose(params["axis"], (0.0, 0.0, -1.0), atol=1e-4)


# --------------------------------------------------------------------------
# Dihedral (Dn) and Helical (H)
# --------------------------------------------------------------------------

def test_dragging_and_rotating_handle_works_for_dihedral_and_helical(scene, sm):
    """Both Dn double-rings and H filaments follow the handle live."""
    mol = _import("1ubq.pdb", "ubq")
    domain_obj = _domain_object(mol)

    # Dihedral D4
    _build_generated(scene, mol.identifier, kind="D", order=4)
    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    handle = _handle_mod().get_axis_handle(mol)

    before_d4 = _copy_centroids(domain_obj.name)
    assert len(before_d4) == 8
    handle.location = handle.location + Vector((0.4, 0.0, 0.0))
    handle.rotation_mode = "XYZ"
    handle.rotation_euler = Euler((math.pi / 4.0, 0.0, 0.0), "XYZ")
    _sync_depsgraph()

    after_d4 = _copy_centroids(domain_obj.name)
    assert len(after_d4) == 8
    axis_world = np.array(handle.matrix_world.translation, dtype=np.float64)
    axis_dir = np.array(
        (handle.matrix_world.to_3x3() @ Vector((0.0, 0.0, 1.0))).normalized(),
        dtype=np.float64,
    )
    # In Dn, the centroid of all 2n copies sits on the principal symmetry axis
    # at the rotation centre.
    assert float(np.linalg.norm(after_d4.mean(axis=0) - axis_world)) < 1e-2

    # Switch to Helical (6 subunits, 30 A rise, 60 deg twist)
    _build_generated(
        scene, mol.identifier, kind="H", count=6, rise=30.0, twist=60.0,
        axis=(0.0, 0.0, 1.0), centre=(0.0, 0.0, 0.0))
    # Handle stays alive and snapped to the new build's axis/centre.
    handle = _handle_mod().get_axis_handle(mol)
    assert handle is not None

    # Tilt the helix 90 degrees about Y so local +Z points along +X.
    handle.rotation_mode = "XYZ"
    handle.rotation_euler = Euler((0.0, math.pi / 2.0, 0.0), "XYZ")
    _sync_depsgraph()

    after_h = _copy_centroids(domain_obj.name)
    assert len(after_h) == 6
    helix_dir = np.array(
        (handle.matrix_world.to_3x3() @ Vector((0.0, 0.0, 1.0))).normalized(),
        dtype=np.float64,
    )
    assert _same_line(helix_dir, (1.0, 0.0, 0.0), tol=1e-4)
    # Subunits advance along +X by 30 A (= 0.30 BU) per step.
    steps = np.diff(after_h @ helix_dir) / WORLD_SCALE
    assert np.allclose(steps, 30.0, atol=0.5), f"expected 30 A rise along rotated axis, got {steps}"


# --------------------------------------------------------------------------
# Parent transform invariance
# --------------------------------------------------------------------------

def test_moving_or_rotating_the_parent_chain_carries_the_handle_rigidly(scene, sm):
    """Moving the protein/chain must move the handle and ring rigidly together."""
    mol = _import("1atn.pdb", "atn")
    chain_a_id = _chain_target(mol, "A")
    chain_a_obj = _domain_object(mol, "A")
    _build_generated(scene, chain_a_id, kind="C", order=5)

    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    handle = _handle_mod().get_axis_handle(mol)

    initial = _copy_centroids(chain_a_obj.name)
    target_world = Vector(initial[0]) + Vector((25.0 * WORLD_SCALE, 0.0, 0.0))
    handle.location = chain_a_obj.matrix_world.inverted() @ target_world
    _sync_depsgraph()

    params_before = dict(_assembly_core().built_build_params(mol))
    copies_before = _copy_centroids(chain_a_obj.name)
    pairwise_before = np.linalg.norm(
        copies_before[:, None, :] - copies_before[None, :, :], axis=2)

    # Translate and rotate the parent Chain A object itself.
    chain_a_obj.location = chain_a_obj.location + Vector((2.0, -1.5, 0.75))
    chain_a_obj.rotation_euler = Euler((0.3, -0.4, 0.8), "XYZ")
    _sync_depsgraph()

    params_after = _assembly_core().built_build_params(mol)
    assert np.allclose(params_after["axis"], params_before["axis"], atol=1e-4)
    assert np.allclose(params_after["centre"], params_before["centre"], atol=1e-3)

    copies_after = _copy_centroids(chain_a_obj.name)
    pairwise_after = np.linalg.norm(
        copies_after[:, None, :] - copies_after[None, :, :], axis=2)
    assert np.allclose(pairwise_after, pairwise_before, atol=1e-3)


# --------------------------------------------------------------------------
# Persistence, dialog seeding, Reset, Cancel
# --------------------------------------------------------------------------

def test_hiding_the_handle_keeps_the_custom_axis_and_reopening_dialog_seeds_it(scene, sm):
    """Toggling off removes the handle while keeping the ring; later edits keep the axis."""
    from proteinblender.operators.assembly_operators import apply_symmetry_settings

    mol = _import("1atn.pdb", "atn")
    chain_a_id = _chain_target(mol, "A")
    chain_a_obj = _domain_object(mol, "A")
    _build_generated(scene, chain_a_id, kind="C", order=5)

    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    handle = _handle_mod().get_axis_handle(mol)
    handle.location = handle.location + Vector((0.3, -0.2, 0.1))
    handle.rotation_mode = "XYZ"
    handle.rotation_euler = Euler((0.4, 0.2, 0.0), "XYZ")
    _sync_depsgraph()

    placed = _copy_centroids(chain_a_obj.name)
    saved_params = dict(_assembly_core().built_build_params(mol))

    # Toggle handle OFF.
    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    assert _handle_mod().has_axis_handle(mol) is False
    assert _stranded_handle_objects() == []

    # Copies stay put.
    after_hide = _copy_centroids(chain_a_obj.name)
    assert np.allclose(after_hide, placed, atol=1e-4)

    # Seed controls as Edit Assembly does and bump Order to 6: centre & axis survive.
    apply_symmetry_settings(scene, _assembly_core().built_build_params(mol))
    assert np.allclose(tuple(scene.pb_symmetry_axis), saved_params["axis"], atol=1e-4)
    assert np.allclose(tuple(scene.pb_symmetry_centre), saved_params["centre"], atol=1e-3)

    scene.pb_symmetry_order = 6
    assert bpy.ops.molecule.symmetry_dialog(
        "EXEC_DEFAULT", target_id=chain_a_id, source="GENERATED") == {"FINISHED"}
    updated = _assembly_core().built_build_params(mol)
    assert updated["order"] == 6
    assert np.allclose(updated["axis"], saved_params["axis"], atol=1e-4)
    assert np.allclose(updated["centre"], saved_params["centre"], atol=1e-3)
    assert len(_copy_centroids(chain_a_obj.name)) == 6


def test_reset_axis_restores_default_axis_and_moves_handle_back(scene, sm):
    mol = _import("1atn.pdb", "atn")
    chain_a_id = _chain_target(mol, "A")
    chain_a_obj = _domain_object(mol, "A")
    _build_generated(scene, chain_a_id, kind="C", order=5)
    default_copies = _copy_centroids(chain_a_obj.name)

    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    handle = _handle_mod().get_axis_handle(mol)
    default_loc = handle.location.copy()

    handle.location = handle.location + Vector((0.5, 0.2, 0.0))
    handle.rotation_mode = "XYZ"
    handle.rotation_euler = Euler((0.6, 0.0, 0.0), "XYZ")
    _sync_depsgraph()
    assert float(np.linalg.norm(_copy_centroids(chain_a_obj.name) - default_copies)) > 0.1

    assert bpy.ops.molecule.reset_symmetry_axis(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}

    params = _assembly_core().built_build_params(mol)
    assert np.allclose(params["axis"], (0.0, 0.0, 1.0), atol=1e-4)
    assert np.allclose(params["centre"], (0.0, 0.0, 0.0), atol=1e-3)
    assert np.allclose(_copy_centroids(chain_a_obj.name), default_copies, atol=1e-3)
    assert float((handle.location - default_loc).length) < 1e-4


def test_edit_assembly_cancel_restores_moved_axis_and_handle(scene, sm):
    """Cancel in Edit Assembly must put both the copies and handle back."""
    from proteinblender.operators import symmetry_dialog

    mol = _import("1ubq.pdb", "ubq")
    domain_obj = _domain_object(mol)
    _build_generated(scene, mol.identifier, kind="C", order=4)

    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    handle = _handle_mod().get_axis_handle(mol)
    handle.location = handle.location + Vector((0.35, 0.0, 0.0))
    _sync_depsgraph()

    before_copies = _copy_centroids(domain_obj.name)
    before_loc = handle.location.copy()
    before_centre = tuple(_assembly_core().built_build_params(mol)["centre"])

    # Simulate an Edit Assembly live preview changing pb_symmetry_centre, then Cancel.
    from proteinblender.operators.assembly_operators import apply_symmetry_settings
    apply_symmetry_settings(scene, _assembly_core().built_build_params(mol))
    symmetry_dialog.start_live(scene, mol.identifier, "GENERATED")
    try:
        scene.pb_symmetry_centre = (80.0, -40.0, 0.0)
        assert float((handle.location - before_loc).length) > 0.1
    finally:
        symmetry_dialog.stop_live()
        symmetry_dialog.discard_previews()

    assert np.allclose(
        _assembly_core().built_build_params(mol)["centre"], before_centre, atol=1e-3)
    assert np.allclose(_copy_centroids(domain_obj.name), before_copies, atol=1e-3)
    assert float((handle.location - before_loc).length) < 1e-4


# --------------------------------------------------------------------------
# Renderable Show Symmetry Axes, Realize Copies, Cleanup, Deposited refusal
# --------------------------------------------------------------------------

def test_shown_renderable_axes_align_with_moved_handle_and_follow_it_live(scene, sm):
    mol = _import("1atn.pdb", "atn")
    chain_a_id = _chain_target(mol, "A")
    _build_generated(scene, chain_a_id, kind="C", order=5)

    assert bpy.ops.molecule.toggle_symmetry_axes(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    handle = _handle_mod().get_axis_handle(mol)

    handle.location = handle.location + Vector((0.4, -0.3, 0.0))
    handle.rotation_mode = "XYZ"
    handle.rotation_euler = Euler((0.5, -0.3, 0.0), "XYZ")
    _sync_depsgraph()

    shown = _axes_mod().symmetry_axis_objects(mol)
    assert len(shown) == 1
    axis_obj = shown[0]
    _sync_depsgraph()

    assert float((axis_obj.matrix_world.translation - handle.matrix_world.translation).length) < 1e-3
    shown_dir = axis_obj.matrix_world.to_quaternion() @ Vector((0.0, 0.0, 1.0))
    handle_dir = (handle.matrix_world.to_3x3() @ Vector((0.0, 0.0, 1.0))).normalized()
    assert _same_line(tuple(shown_dir), tuple(handle_dir), tol=1e-3)


def test_realize_copies_lands_on_moved_and_rotated_instances_and_removes_handle(scene, sm):
    mol = _import("1ubq.pdb", "ubq")
    domain_obj = _domain_object(mol)
    _build_generated(scene, mol.identifier, kind="C", order=4)

    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    handle = _handle_mod().get_axis_handle(mol)
    handle.location = handle.location + Vector((0.35, -0.15, 0.0))
    handle.rotation_mode = "XYZ"
    handle.rotation_euler = Euler((0.4, 0.25, 0.0), "XYZ")
    _sync_depsgraph()

    expected = _copy_centroids(domain_obj.name)
    assert len(expected) == 4

    assert bpy.ops.molecule.realize_copies(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}

    assert _handle_mod().has_axis_handle(mol) is False
    assert _stranded_handle_objects() == []

    realized_centroids = np.array([
        _plain_centroid(_domain_object(m)) for m in H.sm().molecules.values()
    ])
    assert len(realized_centroids) == 4
    # Every realized protein centroid matches one of the pre-realize instances.
    for pt in expected:
        dists = np.linalg.norm(realized_centroids - pt, axis=1)
        assert dists.min() < 1e-2, f"realized copy missed instance by {dists.min():.4f} BU"


def test_clearing_deleting_protein_or_deleting_source_chain_cleans_up_handle(scene, sm):
    # 1. clear_assembly
    mol = _import("1ubq.pdb", "ubq")
    _build_generated(scene, mol.identifier, kind="C", order=3)
    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    assert len(_stranded_handle_objects()) == 2  # Empty + guide Curve
    assert bpy.ops.molecule.clear_assembly(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    assert _stranded_handle_objects() == []

    # 2. delete protein
    _build_generated(scene, mol.identifier, kind="C", order=3)
    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    assert bpy.ops.molecule.delete(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    assert _stranded_handle_objects() == []

    # 3. delete source chain on multi-chain protein (1ATN)
    atn = _import("1atn.pdb", "atn")
    chain_a_id = _chain_target(atn, "A")
    _build_generated(scene, chain_a_id, kind="C", order=5)
    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=atn.identifier) == {"FINISHED"}
    assert len(_stranded_handle_objects()) == 2
    assert bpy.ops.molecule.delete_chain(
        "EXEC_DEFAULT", molecule_id=atn.identifier, chain_id="A") == {"FINISHED"}
    assert _stranded_handle_objects() == []


def test_deposited_assembly_refuses_handle_and_switching_to_deposited_removes_it(scene, sm):
    mol = _import("4ins.pdb", "4ins")

    # Deposited biological assembly refuses the handle.
    assert bpy.ops.molecule.build_assembly(
        "EXEC_DEFAULT", molecule_id=mol.identifier, assembly_id="3") == {"FINISHED"}
    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"CANCELLED"}
    assert _stranded_handle_objects() == []

    # Generated symmetry allows handle; switching back to deposited removes it.
    _build_generated(scene, mol.identifier, kind="C", order=4)
    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    assert _handle_mod().has_axis_handle(mol) is True

    assert bpy.ops.molecule.build_assembly(
        "EXEC_DEFAULT", molecule_id=mol.identifier, assembly_id="3") == {"FINISHED"}
    assert _handle_mod().has_axis_handle(mol) is False
    assert _stranded_handle_objects() == []


# --------------------------------------------------------------------------
# Select operator and keyframed handle animation
# --------------------------------------------------------------------------

def test_select_axis_operator_and_keyframed_handle_playback(scene, sm):
    mol = _import("1ubq.pdb", "ubq")
    domain_obj = _domain_object(mol)
    _build_generated(scene, mol.identifier, kind="C", order=4)

    # Select Axis creates and selects the handle if it isn't shown yet.
    assert bpy.ops.molecule.select_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    handle = _handle_mod().get_axis_handle(mol)
    assert handle is not None and handle.select_get() is True

    # Keyframe location at frame 1 (20 A from copy 0) and frame 11 (80 A from copy 0).
    copy0_world = _copy_centroids(domain_obj.name)[0]
    ref_inv = mol.object.matrix_world.inverted()

    scene.frame_set(1)
    handle.location = ref_inv @ (Vector(copy0_world) + Vector((20.0 * WORLD_SCALE, 0.0, 0.0)))
    handle.keyframe_insert(data_path="location", frame=1)
    _sync_depsgraph()
    r1_a = float(_radial_distances(
        _copy_centroids(domain_obj.name),
        np.array(handle.matrix_world.translation),
        (0.0, 0.0, 1.0),
    ).mean()) / WORLD_SCALE
    assert r1_a == pytest.approx(20.0, abs=0.5)

    scene.frame_set(11)
    handle.location = ref_inv @ (Vector(copy0_world) + Vector((80.0 * WORLD_SCALE, 0.0, 0.0)))
    handle.keyframe_insert(data_path="location", frame=11)
    _sync_depsgraph()
    r11_a = float(_radial_distances(
        _copy_centroids(domain_obj.name),
        np.array(handle.matrix_world.translation),
        (0.0, 0.0, 1.0),
    ).mean()) / WORLD_SCALE
    assert r11_a == pytest.approx(80.0, abs=0.5)

    assert _handle_mod().has_keyframes(mol) is True

    # Scrub back to frame 1 and frame 6 (midpoint): copies must follow the keyed handle.
    scene.frame_set(1)
    r1_back = float(_radial_distances(
        _copy_centroids(domain_obj.name),
        np.array(handle.matrix_world.translation),
        (0.0, 0.0, 1.0),
    ).mean()) / WORLD_SCALE
    assert r1_back == pytest.approx(20.0, abs=0.5)

    scene.frame_set(6)
    r6_a = float(_radial_distances(
        _copy_centroids(domain_obj.name),
        np.array(handle.matrix_world.translation),
        (0.0, 0.0, 1.0),
    ).mean()) / WORLD_SCALE
    assert 35.0 < r6_a < 65.0, f"expected frame 6 radius near 50 A, got {r6_a:.1f} A"


def test_undo_redo_sync_restores_copies_to_handle(scene, sm):
    """When Undo/Redo restores a handle transform without firing depsgraph, sync matches it."""
    from proteinblender.operators.symmetry_axis_operators import (
        symmetry_axis_undo_redo_handler,
    )

    mol = _import("1ubq.pdb", "ubq")
    domain_obj = _domain_object(mol)
    _build_generated(scene, mol.identifier, kind="C", order=4)

    assert bpy.ops.molecule.toggle_symmetry_axis_handle(
        "EXEC_DEFAULT", molecule_id=mol.identifier) == {"FINISHED"}
    handle = _handle_mod().get_axis_handle(mol)
    initial_loc = handle.location.copy()
    initial_copies = _copy_centroids(domain_obj.name)

    # Move handle to a new location so copies move.
    handle.location = initial_loc + Vector((0.45, 0.0, 0.0))
    _sync_depsgraph()
    moved_copies = _copy_centroids(domain_obj.name)
    assert float(np.linalg.norm(moved_copies - initial_copies)) > 0.1

    # Simulate Undo restoring handle.location while depsgraph follow is suspended,
    # then firing undo_post.
    with _handle_mod().suspend_follow():
        handle.location = initial_loc.copy()
        _sync_depsgraph()
    symmetry_axis_undo_redo_handler(scene)

    restored_copies = _copy_centroids(domain_obj.name)
    assert np.allclose(restored_copies, initial_copies, atol=1e-3)
