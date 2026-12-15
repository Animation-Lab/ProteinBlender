"""Pose, ligand, alignment and workspace prerequisites of the Agent Simulation.

Each section pins one upgrade the agent simulation builds on:

1. ``PuppetTransform`` carries a stable member slot, an anchor-relative
   transform, and the dock tolerance of a complex pose.
2. Pose capture records slots and partner-relative-to-anchor transforms;
   poses have uids; Create Pose ticks only the selected puppets; pose edits
   wait for Dock Edit to finish; deleting a pose a brain uses warns; a puppet
   of split domains still finds its protein.
3. Thumbnails of poses with the same anchor puppet share their camera view.
4. A bound GDP/GNP is a ligand, not part of its protein's chain, while every
   base of a tRNA, modified or not, stays in the strand.
5. A partner is fitted from a reference complex by protein CA, nucleic
   backbone, ligand atoms, or carried along by the anchor's fit.
6. The workspace manager never clobbers the Agent Brains workspace, and an
   undo in the Brain Editor that changed no molecule skips the full resync.

Ground truth comes from mathutils on the live controllers, the PDB text, and
transforms the tests apply themselves - never from the helpers under test.
"""

import gzip
import math
import types

import bpy
import numpy as np
import pytest
from mathutils import Euler, Matrix, Quaternion, Vector

import helpers as H

pytestmark = pytest.mark.integration

#: Standard residues a MODRES record can modify into a nucleotide (1OB2 also
#: modifies its 3' aminoacyl PHE, which is no base).
NUCLEOTIDES = {"A", "C", "G", "U", "T", "DA", "DC", "DG", "DT", "DU"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _panel():
    from proteinblender.panels import pose_library_panel
    return pose_library_panel


@pytest.fixture
def no_thumbnails(monkeypatch):
    """Pose capture without rendering a picture (these tests read transforms)."""
    monkeypatch.setattr(_panel(), "capture_pose_preview", lambda context, pose: False)


def _chain_rows(mid):
    return [it for it in bpy.context.scene.outliner_items
            if it.item_type == "CHAIN" and it.parent_id == mid]


def _make_puppet(mid, n_members, name):
    """Puppet the first ``n_members`` chains of ``mid``; returns its id."""
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    rows = _chain_rows(mid)
    assert len(rows) >= n_members
    member_ids = [r.item_id for r in rows[:n_members]]
    for it in bpy.context.scene.outliner_items:
        it.is_selected = False
    for item_id in member_ids:
        assert bpy.ops.proteinblender.outliner_select(item_id=item_id) == {'FINISHED'}
    assert bpy.ops.proteinblender.create_puppet(
        'EXEC_DEFAULT', puppet_name=name) == {'FINISHED'}
    puppet = next(p for p in bpy.context.scene.outliner_items
                  if p.item_type == "PUPPET" and p.name == name)
    return puppet.item_id


def _puppet(pid):
    return next(p for p in bpy.context.scene.outliner_items
                if p.item_type == "PUPPET" and p.item_id == pid)


def _controller(pid):
    return bpy.data.objects[_puppet(pid).controller_object_name]


def _deselect_everything():
    for it in bpy.context.scene.outliner_items:
        it.is_selected = False
    for obj in bpy.context.view_layer.objects:
        obj.select_set(False)
    bpy.context.view_layer.objects.active = None


def _create_pose(name, puppet_ids):
    scene = bpy.context.scene
    before = len(scene.pose_library)
    assert bpy.ops.proteinblender.create_pose(
        'EXEC_DEFAULT', pose_name=name, puppet_ids=",".join(puppet_ids)) == {'FINISHED'}
    assert len(scene.pose_library) == before + 1
    return scene.pose_library[len(scene.pose_library) - 1]


@pytest.fixture
def enzyme_and_partner(no_thumbnails):
    """Two puppets on two separate proteins: 4hhb chains A+B ('Enzyme', the
    anchor) and 1ubq ('Partner')."""
    hb = H.import_local("4hhb.pdb", "4hhb")
    ub = H.import_local("1ubq.pdb", "1ubq")
    enzyme = _make_puppet(hb, 2, "Enzyme")
    partner = _make_puppet(ub, 1, "Partner")
    # Somewhere unambiguous, turned, so a relative transform is not identity.
    _controller(partner).matrix_world = (
        Matrix.Translation((1.5, -0.7, 0.4)) @ Euler((0.3, -0.5, 1.1)).to_matrix().to_4x4())
    _controller(enzyme).matrix_world = (
        Matrix.Translation((-0.2, 0.3, 0.1)) @ Euler((-0.4, 0.2, 0.6)).to_matrix().to_4x4())
    bpy.context.view_layer.update()
    return hb, ub, enzyme, partner


def _close(a, b, tol=1e-4):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def _same_rotation(qa, qb, tol=1e-4):
    return abs(abs(Quaternion(qa).normalized().dot(Quaternion(qb).normalized())) - 1.0) <= tol


# ---------------------------------------------------------------------------
# 1. PuppetTransform schema
# ---------------------------------------------------------------------------

def test_puppet_transform_has_slot_anchor_and_dock_fields(scene):
    pose = scene.pose_library.add()
    t = pose.transforms.add()
    assert t.slot_id == ""
    assert t.anchor_puppet_id == ""
    assert t.has_anchor_relative is False
    assert tuple(t.anchor_relative_location) == (0.0, 0.0, 0.0)
    assert tuple(t.anchor_relative_rotation) == (1.0, 0.0, 0.0, 0.0)
    assert t.capture_offset_nm == pytest.approx(0.55)
    assert t.capture_rotation_deg == pytest.approx(45.0)
    assert t.two_fold_symmetry is False
    assert t.dock_patches_json == "" and t.baseline_overlap_json == ""
    # Tolerances are clamped to sane ranges.
    t.capture_offset_nm = 0.0
    t.capture_rotation_deg = 500.0
    assert t.capture_offset_nm == pytest.approx(0.05)
    assert t.capture_rotation_deg == pytest.approx(180.0)


# ---------------------------------------------------------------------------
# 2. Pose capture, identity and guards
# ---------------------------------------------------------------------------

def test_capture_records_stable_unique_slot_ids(scene, enzyme_and_partner):
    _hb, _ub, enzyme, _partner = enzyme_and_partner
    pose = _create_pose("Free", [enzyme])
    slots = [t.slot_id for t in pose.transforms]
    assert all(slots), f"every entry needs a slot: {slots}"
    assert len(set(slots)) == len(slots), f"slots repeat: {slots}"
    controllers = [t for t in pose.transforms if t.is_controller]
    assert [t.slot_id for t in controllers] == [f"{enzyme}:controller"]

    # Every member slot names the outliner row of the object it stores.
    rows = {it.item_id: it for it in scene.outliner_items if "_ref_" not in it.item_id}
    for t in pose.transforms:
        if t.is_controller:
            continue
        puppet_id, item_id = t.slot_id.split(":", 1)
        assert puppet_id == enzyme
        assert item_id in rows, t.slot_id
        assert rows[item_id].object_name == t.object_name

    # A legacy pose (no slots) gets the same slots back when looked up.
    expected = {t.object_name: t.slot_id for t in pose.transforms}
    for t in pose.transforms:
        t.slot_id = ""
    found = _panel().find_transform_by_slot(scene, pose, f"{enzyme}:controller")
    assert found is not None and found.is_controller
    assert {t.object_name: t.slot_id for t in pose.transforms} == expected


def test_a_slot_finds_its_object_when_the_stored_name_is_stale(scene, enzyme_and_partner):
    _hb, _ub, enzyme, _partner = enzyme_and_partner
    pose = _create_pose("Free", [enzyme])
    member = next(t for t in pose.transforms if not t.is_controller)
    real_name = member.object_name
    member.object_name = "no such object any more"
    obj = _panel().resolve_transform_object(scene, member)
    assert obj is not None and obj.name == real_name


def test_single_puppet_pose_has_no_anchor_relative(scene, enzyme_and_partner):
    _hb, _ub, enzyme, _partner = enzyme_and_partner
    pose = _create_pose("Free", [enzyme])
    assert not any(t.has_anchor_relative for t in pose.transforms)
    assert all(t.anchor_puppet_id == "" for t in pose.transforms)


def test_complex_pose_stores_partner_relative_to_anchor(scene, enzyme_and_partner):
    _hb, _ub, enzyme, partner = enzyme_and_partner
    truth = _controller(enzyme).matrix_world.inverted() @ _controller(partner).matrix_world

    pose = _create_pose("Docked", [enzyme, partner])
    assert pose.puppet_ids.split(",")[0] == enzyme
    by_puppet = {t.puppet_id: t for t in pose.transforms if t.is_controller}
    assert set(by_puppet) == {enzyme, partner}
    assert by_puppet[enzyme].has_anchor_relative is False
    assert by_puppet[enzyme].anchor_puppet_id == enzyme
    entry = by_puppet[partner]
    assert entry.has_anchor_relative is True
    assert entry.anchor_puppet_id == enzyme
    assert _close(entry.anchor_relative_location, truth.to_translation())
    assert _same_rotation(entry.anchor_relative_rotation, truth.to_quaternion())
    # Members never carry a dock transform.
    assert not any(t.has_anchor_relative for t in pose.transforms if not t.is_controller)
    assert _panel().pose_partner_transforms(pose).keys() == {partner}


def test_the_first_named_puppet_is_the_anchor(scene, enzyme_and_partner):
    _hb, _ub, enzyme, partner = enzyme_and_partner
    pose = _create_pose("Reversed", [partner, enzyme])
    assert pose.puppet_ids.split(",") == [partner, enzyme]
    entry = next(t for t in pose.transforms if t.is_controller and t.puppet_id == enzyme)
    truth = _controller(partner).matrix_world.inverted() @ _controller(enzyme).matrix_world
    assert entry.has_anchor_relative and entry.anchor_puppet_id == partner
    assert _close(entry.anchor_relative_location, truth.to_translation())


def test_applying_the_dock_follows_the_moved_anchor(scene, enzyme_and_partner):
    _hb, _ub, enzyme, partner = enzyme_and_partner
    relative = _controller(enzyme).matrix_world.inverted() @ _controller(partner).matrix_world
    pose = _create_pose("Docked", [enzyme, partner])
    index = list(scene.pose_library).index(pose)

    # Move the anchor far away, and scatter the partner.
    moved = Matrix.Translation((4.0, 2.0, -3.0)) @ Euler((1.0, 0.2, -0.7)).to_matrix().to_4x4()
    _controller(enzyme).matrix_world = moved
    _controller(partner).matrix_world = Matrix.Translation((-5.0, 5.0, 5.0))
    bpy.context.view_layer.update()

    placed = _panel().apply_anchor_relative(bpy.context, scene.pose_library[index])
    assert placed == 1
    expected = moved @ relative
    got = _controller(partner).matrix_world
    assert _close(got.to_translation(), expected.to_translation())
    assert _same_rotation(got.to_quaternion(), expected.to_quaternion())

    # The Apply Pose operator does the same when asked to keep the dock.
    _controller(enzyme).matrix_world = moved
    bpy.context.view_layer.update()
    anchor_after = None
    assert bpy.ops.proteinblender.apply_pose(
        'EXEC_DEFAULT', pose_index=index, use_anchor_relative=True) == {'FINISHED'}
    anchor_after = _controller(enzyme).matrix_world.copy()
    got = _controller(partner).matrix_world
    expected = anchor_after @ relative
    assert _close(got.to_translation(), expected.to_translation(), 1e-3)


def test_update_pose_keeps_slots_and_anchor(scene, enzyme_and_partner):
    _hb, _ub, enzyme, partner = enzyme_and_partner
    pose = _create_pose("Docked", [enzyme, partner])
    index = list(scene.pose_library).index(pose)
    _controller(partner).location.x += 0.8
    bpy.context.view_layer.update()
    truth = _controller(enzyme).matrix_world.inverted() @ _controller(partner).matrix_world
    assert bpy.ops.proteinblender.capture_pose('EXEC_DEFAULT', pose_index=index) == {'FINISHED'}
    pose = scene.pose_library[index]
    assert all(t.slot_id for t in pose.transforms)
    entry = _panel().pose_partner_transforms(pose)[partner]
    assert _close(entry.anchor_relative_location, truth.to_translation())


def test_pose_uids_are_backfilled_and_found(scene):
    panel = _panel()
    a, b, c = (scene.pose_library.add() for _ in range(3))
    a.uid, b.uid, c.uid = "", "dup", "dup"
    assert panel.backfill_pose_uids(scene) == 2
    uids = [p.uid for p in scene.pose_library]
    assert all(uids) and len(set(uids)) == 3
    assert scene.pose_library[1].uid == "dup"
    assert panel.find_pose_by_uid(scene, uids[2]) == scene.pose_library[2]
    assert panel.find_pose_by_uid(scene, "missing") is None
    assert panel.find_pose_by_uid(scene, "") is None
    assert panel.backfill_pose_uids(scene) == 0


def test_create_pose_button_requires_a_puppet(scene):
    """The button stays visible and follows puppet availability, even with no selection."""
    from unittest.mock import Mock

    def button_enabled():
        panel = Mock()
        row = panel.layout.box.return_value.row.return_value
        row.enabled = True  # Blender's default for a new row
        _panel().PROTEINBLENDER_PT_pose_library.draw(panel, bpy.context)
        assert row.operator.call_args.args[0] == "proteinblender.create_pose"
        return row.enabled

    assert not button_enabled()
    mid = H.import_local("1ubq.pdb", "1ubq")
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    header = scene.outliner_items.add()
    header.item_type = "PUPPET"
    header.item_id = "puppets_separator"
    assert not button_enabled()

    pid = _make_puppet(mid, 1, "Partner")
    _deselect_everything()
    assert button_enabled()
    assert bpy.ops.proteinblender.delete_puppet(puppet_id=pid) == {'FINISHED'}
    assert not button_enabled()


def test_create_pose_ticks_only_the_selected_puppets(scene, enzyme_and_partner):
    _hb, _ub, enzyme, partner = enzyme_and_partner
    panel = _panel()

    _deselect_everything()
    ticked = panel.default_ticked_puppets(bpy.context)
    assert ticked == {enzyme: True, partner: True}, "nothing selected: all puppets"

    _puppet(partner).is_selected = True
    assert panel.default_ticked_puppets(bpy.context) == {enzyme: False, partner: True}

    _deselect_everything()
    ctrl = _controller(enzyme)
    ctrl.select_set(True)
    bpy.context.view_layer.objects.active = ctrl
    assert panel.default_ticked_puppets(bpy.context) == {enzyme: True, partner: False}


def _ensure_dock_edit_property():
    """A stand-in ``scene.pb_dock_edit`` when the Agent Simulation has not
    registered its own. Returns a cleanup callable."""
    if hasattr(bpy.types.Scene, "pb_dock_edit"):
        return lambda: None

    class PBTestDockEditState(bpy.types.PropertyGroup):
        active: bpy.props.BoolProperty(default=False)

    bpy.utils.register_class(PBTestDockEditState)
    bpy.types.Scene.pb_dock_edit = bpy.props.PointerProperty(type=PBTestDockEditState)

    def cleanup():
        del bpy.types.Scene.pb_dock_edit
        bpy.utils.unregister_class(PBTestDockEditState)
    return cleanup


def test_pose_edits_wait_for_dock_edit(scene, enzyme_and_partner):
    _hb, _ub, enzyme, partner = enzyme_and_partner
    pose = _create_pose("Docked", [enzyme, partner])
    index = list(scene.pose_library).index(pose)
    stored = [tuple(t.location) for t in pose.transforms]
    cleanup = _ensure_dock_edit_property()
    try:
        assert _panel().dock_edit_active(scene) is False
        scene.pb_dock_edit.active = True
        assert _panel().dock_edit_active(scene) is True
        _controller(partner).location.x += 1.0
        bpy.context.view_layer.update()
        count = len(scene.pose_library)
        assert bpy.ops.proteinblender.create_pose(
            'EXEC_DEFAULT', pose_name="Blocked", puppet_ids=enzyme) == {'CANCELLED'}
        assert bpy.ops.proteinblender.capture_pose(
            'EXEC_DEFAULT', pose_index=index) == {'CANCELLED'}
        assert bpy.ops.proteinblender.delete_pose(
            'EXEC_DEFAULT', pose_index=index) == {'CANCELLED'}
        assert len(scene.pose_library) == count
        assert [tuple(t.location) for t in scene.pose_library[index].transforms] == stored
        scene.pb_dock_edit.active = False
        assert bpy.ops.proteinblender.capture_pose(
            'EXEC_DEFAULT', pose_index=index) == {'FINISHED'}
    finally:
        if hasattr(scene, "pb_dock_edit") and hasattr(scene.pb_dock_edit, "active"):
            scene.pb_dock_edit.active = False
        cleanup()


def test_brain_nodes_using_a_pose_are_found():
    uid = "abc123"

    def node(name, **strings):
        props = [types.SimpleNamespace(type='STRING', identifier=k) for k in strings]
        props.append(types.SimpleNamespace(type='STRING', identifier='name'))
        return types.SimpleNamespace(name=name, bl_rna=types.SimpleNamespace(properties=props),
                                     **strings)

    trees = [
        types.SimpleNamespace(bl_idname='PBBrainTree', name="Enzyme Brain", nodes=[
            node("Pose", pose_uid=uid), node("Dock", dock_pose_uid="other"),
            node("React", input_cast_uids=f"x,{uid}")]),
        types.SimpleNamespace(bl_idname='GeometryNodeTree', name="GN", nodes=[
            node("Pose", pose_uid=uid)]),
    ]
    panel = _panel()
    found = panel.brain_nodes_using_pose(uid, node_groups=trees)
    assert found == [("Enzyme Brain", "Pose"), ("Enzyme Brain", "React")]
    assert panel.brain_nodes_using_pose("", node_groups=trees) == []
    # The real data has no brain trees here.
    if not any(getattr(t, "bl_idname", "") == 'PBBrainTree' for t in bpy.data.node_groups):
        assert panel.brain_nodes_using_pose(uid) == []


def test_a_puppet_of_a_domain_finds_its_protein(scene, multi_chain):
    """domain -> chain -> molecule: a domain row's parent is its CHAIN."""
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    chain = _chain_rows(multi_chain)[0]
    domain = scene.outliner_items.add()
    domain.item_type = 'DOMAIN'
    domain.item_id = f"{chain.item_id}_test_domain"
    domain.parent_id = chain.item_id
    puppet = scene.outliner_items.add()
    puppet.item_type = 'PUPPET'
    puppet.item_id = "test_domain_puppet"
    puppet.name = "Domain Puppet"
    puppet.puppet_memberships = domain.item_id
    obj = _panel().get_puppet_protein_object(bpy.context, "test_domain_puppet")
    expected = H.sm().molecules[multi_chain].object
    assert obj is not None and obj == expected


# ---------------------------------------------------------------------------
# 3. Anchor-matched thumbnail views
# ---------------------------------------------------------------------------

def _viewed(scene, ids, view):
    pose = scene.pose_library.add()
    pose.puppet_ids = ",".join(ids)
    pose.thumbnail_view = view
    pose.has_thumbnail_view = True
    # As a current capture records: the view is in the first puppet's frame.
    pose["pb_thumbnail_view_anchor"] = ids[0]
    return pose


def test_reference_view_prefers_exact_set_then_same_anchor(scene):
    from proteinblender.core.pose_thumbnail import _find_reference_view
    q_free = (1.0, 0.0, 0.0, 0.0)
    q_complex = tuple(Quaternion((0, 0, 1), 0.5))
    q_other = tuple(Quaternion((1, 0, 0), 1.0))
    _viewed(scene, ["E"], q_free)
    _viewed(scene, ["E", "D"], q_complex)
    _viewed(scene, ["D", "E"], q_other)       # same set, other anchor
    new = scene.pose_library.add()

    def view(ids):
        new.puppet_ids = ",".join(ids)
        got = _find_reference_view(scene, new, ids)
        return None if got is None else tuple(round(v, 6) for v in got)

    def r(q):
        return tuple(round(v, 6) for v in q)

    assert view(["E", "D"]) == r(q_complex)           # exact set, same anchor
    assert view(["E"]) == r(q_free)                   # exact set
    assert view(["E", "X"]) == r(q_complex)           # newest same-anchor sibling
    assert view(["D", "E"]) == r(q_other)
    assert view(["D"]) == r(q_other)                  # anchor D only
    assert view(["X", "E"]) is None                   # nobody anchored on X


def test_free_and_complex_poses_share_the_anchor_frame(scene, enzyme_and_partner):
    from proteinblender.core.pose_thumbnail import _anchor_rotation
    _hb, _ub, enzyme, partner = enzyme_and_partner
    e_rot = _controller(enzyme).matrix_world.to_quaternion().to_matrix()
    p_rot = _controller(partner).matrix_world.to_quaternion().to_matrix()
    for ids, expected in (([enzyme, partner], e_rot), ([partner, enzyme], p_rot),
                          ([enzyme], e_rot)):
        got = _anchor_rotation(scene, ids)
        assert all(abs(got[i][j] - expected[i][j]) < 1e-5
                   for i in range(3) for j in range(3)), ids


# ---------------------------------------------------------------------------
# 4. A bound nucleotide is a ligand
# ---------------------------------------------------------------------------

def _biotite(filename):
    import biotite.structure.io.pdb as pdb
    with gzip.open(H.data_path(filename), "rt") as handle:
        return pdb.PDBFile.read(handle).get_structure(model=1)


def _het_residues(filename, name):
    with gzip.open(H.data_path(filename), "rt") as handle:
        return {(line[21], int(line[22:26])) for line in handle
                if line.startswith("HETATM") and line[17:20].strip() == name}


def test_bound_gdp_is_not_polymer():
    from proteinblender.core.hetero_groups import polymer_mask
    array = _biotite("1efc.pdb.gz")
    mask = polymer_mask(array)
    gdp = array.res_name == "GDP"
    assert {(c, int(r)) for c, r in zip(array.chain_id[gdp], array.res_id[gdp])} == \
        _het_residues("1efc.pdb.gz", "GDP") == {("A", 513), ("B", 514)}
    assert not mask[gdp].any(), "a bound GDP was counted as a chain residue"
    protein = np.isin(array.res_name, ["ALA", "GLY", "LYS", "VAL", "LEU"])
    assert mask[protein].all()


def test_trna_bases_stay_in_the_strand_and_gnp_is_a_ligand():
    from proteinblender.core.hetero_groups import polymer_mask
    array = _biotite("1ob2.pdb.gz")
    mask = polymer_mask(array)
    with gzip.open(H.data_path("1ob2.pdb.gz"), "rt") as handle:
        modres = {int(line[18:22]) for line in handle
                  if line.startswith("MODRES") and line[16] == "B"
                  and line[24:27].strip() in NUCLEOTIDES}
    assert len(modres) >= 5
    strand = (array.chain_id == "B") & ~np.isin(array.res_name, ["HOH", "PHA"])
    in_b = array.chain_id == "B"
    for res_id in modres:
        here = in_b & (array.res_id == res_id)
        assert here.any() and mask[here].all(), f"modified base B{res_id} left the strand"
    canonical = in_b & np.isin(array.res_name, ["A", "C", "G", "U"])
    assert canonical.any() and mask[canonical].all()
    assert strand.any()
    gnp = array.res_name == "GNP"
    assert gnp.any() and not mask[gnp].any(), "bound GNP was counted as a chain residue"


def test_imported_ef_tu_chain_ends_at_its_protein(scene):
    """1EFC numbers EF-Tu 8-393 and its GDP 513: chain A must read 8-393."""
    with gzip.open(H.data_path("1efc.pdb.gz"), "rt") as handle:
        atoms = {int(line[22:26]) for line in handle
                 if line.startswith("ATOM  ") and line[21] == "A"}
    assert (min(atoms), max(atoms)) == (8, 393)
    mid = H.import_local("1efc.pdb.gz", "1efc")
    row = next(it for it in scene.outliner_items
               if it.item_type == "CHAIN" and it.parent_id == mid and it.name == "Chain A")
    assert (row.chain_start, row.chain_end) == (8, 393)


# ---------------------------------------------------------------------------
# 5. Fitting a partner from a reference complex
# ---------------------------------------------------------------------------

def _moved(coords, angle=0.9, axis=(0.3, -0.5, 0.8), shift=(12.0, -7.0, 3.5)):
    rot = np.array(Quaternion(Vector(axis).normalized(), angle).to_matrix())
    return coords @ rot.T + np.asarray(shift)


def _residual(fit, source, target, atoms):
    landed = target[atoms] @ fit.rotation + fit.translation
    return float(np.sqrt(np.mean(np.sum((landed - source[atoms]) ** 2, axis=1))))


def test_nucleic_and_ligand_groups_of_a_trna_complex():
    from proteinblender.core import structural_alignment as sa
    array = _biotite("1ob2.pdb.gz")
    identity = sa.AtomIdentity.from_array(array)
    strands = sa.nucleic_chains(identity)
    assert set(strands) == {"B"}, f"only the tRNA is nucleic: {set(strands)}"
    residues = strands["B"]
    with gzip.open(H.data_path("1ob2.pdb.gz"), "rt") as handle:
        modres = {int(line[18:22]) for line in handle
                  if line.startswith("MODRES") and line[16] == "B"
                  and line[24:27].strip() in NUCLEOTIDES}
    numbers = {r['key'][1] for r in residues}
    assert modres <= numbers, "modified bases belong to the strand"
    for r in residues:
        if 'c4' in r:
            assert identity.atom_name[r['c4']] == "C4'"
        if 'c1' in r:
            assert identity.atom_name[r['c1']] == "C1'"
        if 'p' in r:
            assert identity.atom_name[r['p']] == "P"
    ligands = sa.ligand_groups(identity)
    names = {key[3] for key in ligands}
    assert "GNP" in names and "HOH" not in names
    gnp = next(v for k, v in ligands.items() if k[3] == "GNP")
    assert all(str(identity.element[i]).upper() != "H" for i in gnp)
    assert len(gnp) == int(np.sum((array.res_name == "GNP") & (array.element != "H")))


def test_fit_partner_by_protein_nucleic_ligand_and_anchor():
    from proteinblender.core import structural_alignment as sa
    array = _biotite("1ob2.pdb.gz")
    identity = sa.AtomIdentity.from_array(array)
    source = array.coord.astype(np.float64)
    target = _moved(source)

    protein = sa.fit_partner(identity, source, identity, target, "A", "A")
    assert protein.method == 'PROTEIN_CA' and protein.matched > 300
    assert protein.rmsd < 1e-3
    assert _residual(protein, source, target, array.chain_id == "A") < 1e-3

    rna = sa.fit_partner(identity, source, identity, target, "B", "B")
    assert rna.method == 'NUCLEIC_BACKBONE' and rna.rmsd < 1e-3
    assert _residual(rna, source, target, array.chain_id == "B") < 1e-3

    # A truncated template strand still aligns by sequence.
    keep = ~((array.chain_id == "B") & (array.res_id < 8))
    short = array[keep]
    short_identity = sa.AtomIdentity.from_array(short)
    short_target = _moved(short.coord.astype(np.float64))
    fit = sa.fit_partner(identity, source, short_identity, short_target, "B", "B")
    assert fit.method == 'NUCLEIC_BACKBONE' and fit.rmsd < 1e-3

    # The fitted nucleic transform is the one the test applied.
    rot = np.array(Quaternion(Vector((0.3, -0.5, 0.8)).normalized(), 0.9).to_matrix())
    assert np.allclose(rna.rotation, rot, atol=1e-4)

    # Chain C holds only sugars (GLC/FRU): fitted by ligand heavy atoms.
    sugar = sa.fit_partner(identity, source, identity, target, "C", "C")
    assert sugar.method == 'LIGAND_ATOMS' and sugar.rmsd < 1e-3

    # Nothing to match: carried along by the anchor's fit, or refused.
    carried = sa.fit_partner(identity, source, identity, target, "Z", "Z",
                             anchor_fit=protein)
    assert carried.method == sa.ANCHOR_FALLBACK and carried.rmsd is None
    assert carried.matched_atoms == 0 and not carried.aligned
    assert protein.aligned and rna.aligned and sugar.aligned
    assert np.allclose(carried.rotation, protein.rotation)
    assert np.allclose(carried.translation, protein.translation)
    as_tuple = sa.fit_partner(identity, source, identity, target, "Z", "Z",
                              anchor_fit=(protein.rotation, protein.translation))
    assert as_tuple.method == 'ANCHOR_FALLBACK'
    with pytest.raises(ValueError):
        sa.fit_partner(identity, source, identity, target, "Z", "Z")

    m = sa.fit_matrix(rna.rotation, rna.translation)
    point = target[0] * sa.SCALE
    mapped = m[:3, :3] @ point + m[:3, 3]
    assert np.allclose(mapped, (target[0] @ rna.rotation + rna.translation) * sa.SCALE)


def test_fit_partner_from_imported_molecules(scene, sm):
    from proteinblender.core import structural_alignment as sa
    first = H.import_local("1ob2.pdb.gz", "1ob2")
    second = H.import_local("1ob2.pdb.gz", "1ob2_copy")
    fit = sa.fit_partner_from_complex(sm.molecules[first], sm.molecules[second], "B", "B")
    assert fit.method == 'NUCLEIC_BACKBONE'
    assert fit.rmsd < 1e-3 and np.allclose(fit.rotation, np.eye(3), atol=1e-4)


# ---------------------------------------------------------------------------
# 6. Agent Brains workspace and Brain Editor undo
# ---------------------------------------------------------------------------

def _fake_bpy(window, background=False):
    wm = types.SimpleNamespace(windows=[window])
    return types.SimpleNamespace(
        app=types.SimpleNamespace(background=background),
        context=types.SimpleNamespace(window=window, window_manager=wm,
                                      workspace=window.workspace),
        data=types.SimpleNamespace(workspaces={}),
        ops=types.SimpleNamespace(),
    )


def test_workspace_manager_never_switches_away_from_agent_brains(monkeypatch):
    from proteinblender.layout import workspace_setup
    pb_screen = types.SimpleNamespace(areas=[types.SimpleNamespace(
        type='VIEW_3D', width=800, height=600)])
    brains = types.SimpleNamespace(name="Agent Brains", screens=[types.SimpleNamespace(areas=[])])
    protein = types.SimpleNamespace(name="Protein Blender", screens=[pb_screen])
    window = types.SimpleNamespace(workspace=brains, screen=brains.screens[0], width=1000)
    monkeypatch.setattr(workspace_setup, "bpy", _fake_bpy(window))

    manager = workspace_setup.ProteinWorkspaceManager()
    manager.workspace = protein
    manager._bind_workspace_context()
    assert window.workspace == brains, "the Agent Brains tab was switched away"
    assert manager.screen == pb_screen, "screen must come from the managed workspace"
    assert manager.main_area == pb_screen.areas[0]
    assert manager.agent_brains_active()

    def explode(*_args, **_kwargs):
        raise AssertionError("rearranged editors while Agent Brains is shown")
    monkeypatch.setattr(manager, "_reduce_to_main_viewport", explode)
    monkeypatch.setattr(manager, "_split_area", explode)
    manager.add_panels_to_workspace()

    # Creating the workspace from Agent Brains must not duplicate that layout.
    fresh = workspace_setup.ProteinWorkspaceManager("PB Agent Probe")
    assert fresh.create_custom_workspace() is None

    # Any other workspace is switched to Protein Blender as before.
    layout = types.SimpleNamespace(name="Layout", screens=[])
    window.workspace = layout
    other = workspace_setup.ProteinWorkspaceManager()
    other.workspace = protein
    window.screen = pb_screen
    other._bind_workspace_context()
    assert window.workspace == protein


def test_brain_editor_detection():
    from proteinblender.utils import scene_manager as smod

    class Spaces:
        def __init__(self, tree_type):
            self.active = types.SimpleNamespace(tree_type=tree_type)

        def __len__(self):
            return 1

    def context(area_type, tree_type):
        return types.SimpleNamespace(area=types.SimpleNamespace(type=area_type,
                                                                spaces=Spaces(tree_type)))

    assert smod._brain_editor_active(context('NODE_EDITOR', 'PBBrainTree'))
    assert not smod._brain_editor_active(context('NODE_EDITOR', 'GeometryNodeTree'))
    assert not smod._brain_editor_active(context('VIEW_3D', ''))
    assert not smod._brain_editor_active(types.SimpleNamespace(area=None))


def test_brain_editor_undo_skips_the_full_resync(scene, sm, monkeypatch, single_chain):
    from proteinblender.utils import scene_manager as smod
    calls = []
    real_build = smod.build_outliner_hierarchy

    def counting_build(context):
        calls.append(1)
        return real_build(context)

    monkeypatch.setattr(smod, "build_outliner_hierarchy", counting_build)
    monkeypatch.setattr(smod, "_undo_molecule_signature", [None])

    def undo():
        # undo_pre then undo_post, as Blender runs them around a step.
        smod.capture_molecule_signature_before_undo()
        smod.sync_molecule_list_after_undo()

    # Outside the Brain Editor every undo resyncs.
    monkeypatch.setattr(smod, "_brain_editor_active", lambda context=None: False)
    undo()
    undo()
    assert len(calls) == 2

    # In the Brain Editor with no molecular change: fast.
    monkeypatch.setattr(smod, "_brain_editor_active", lambda context=None: True)
    undo()
    assert len(calls) == 2, "Brain Editor undo rebuilt the outliner"
    assert single_chain in sm.molecules

    # Without a pre-undo signature nothing is known: full sync.
    smod.sync_molecule_list_after_undo()
    assert len(calls) == 3

    # A molecular change made by the undo step itself forces the full sync.
    smod.capture_molecule_signature_before_undo()
    extra = bpy.data.objects.new("pb_prereq_extra", None)
    scene.collection.objects.link(extra)
    try:
        smod.sync_molecule_list_after_undo()
        assert len(calls) == 4
    finally:
        bpy.data.objects.remove(extra, do_unlink=True)

    # Equal signatures but a registry that lost a listed molecule: full sync.
    smod.capture_molecule_signature_before_undo()
    wrapper = sm.molecules.pop(single_chain)
    try:
        smod.sync_molecule_list_after_undo()
        assert len(calls) == 5
    finally:
        sm.molecules.setdefault(single_chain, wrapper)


def test_undo_pre_handlers_register_idempotently():
    from proteinblender.utils import scene_manager as smod
    fn = smod.capture_molecule_signature_before_undo
    had = fn in bpy.app.handlers.undo_pre
    try:
        smod.register_undo_pre_handlers()
        smod.register_undo_pre_handlers()
        assert bpy.app.handlers.undo_pre[:].count(fn) == 1
        assert bpy.app.handlers.redo_pre[:].count(fn) == 1
        smod.unregister_undo_pre_handlers()
        assert fn not in bpy.app.handlers.undo_pre and fn not in bpy.app.handlers.redo_pre
    finally:
        if had:
            smod.register_undo_pre_handlers()


def test_undo_signature_sees_domain_ranges_and_visibility(scene, sm, single_chain):
    """Equal-count edits (a domain's residue range, an object's visibility, a
    chain's residue ranges) change the signature."""
    from proteinblender.utils import scene_manager as smod
    item = next(i for i in scene.molecule_list_items if i.identifier == single_chain)
    base = smod._molecule_undo_signature(scene)
    assert smod._molecule_undo_signature(scene) == base

    if len(item.domains):
        domain = item.domains[0]
        domain.end = domain.end + 1
        assert smod._molecule_undo_signature(scene) != base
        domain.end = domain.end - 1
        old_id = domain.domain_id
        domain.domain_id = old_id + "_x"
        assert smod._molecule_undo_signature(scene) != base
        domain.domain_id = old_id
        assert smod._molecule_undo_signature(scene) == base

    obj = bpy.data.objects[item.object_name]
    obj.hide_set(not obj.hide_get())
    assert smod._molecule_undo_signature(scene) != base
    obj.hide_set(not obj.hide_get())
    assert smod._molecule_undo_signature(scene) == base

    ranges = item.chain_residue_ranges_json
    item.chain_residue_ranges_json = '{"Z": [1, 2]}'
    assert smod._molecule_undo_signature(scene) != base
    item.chain_residue_ranges_json = ranges
    assert smod._molecule_undo_signature(scene) == base


# ---------------------------------------------------------------------------
# 7. Red-team fixes: rigid anchor basis, Apply guard, dock preservation,
#    strand-only phosphorus links, incomplete nucleic backbones, legacy views
# ---------------------------------------------------------------------------

def test_scaled_anchor_dock_round_trips(scene, enzyme_and_partner):
    """Capture and apply use the same unscaled anchor basis: an unchanged,
    non-uniformly scaled anchor puts its partner back exactly."""
    _hb, _ub, enzyme, partner = enzyme_and_partner
    anchor = _controller(enzyme)
    anchor.matrix_world = anchor.matrix_world @ Matrix.Diagonal((2.0, 0.5, 1.5, 1.0))
    bpy.context.view_layer.update()
    truth = _controller(partner).matrix_world.copy()
    pose = _create_pose("Scaled", [enzyme, partner])
    index = list(scene.pose_library).index(pose)

    _controller(partner).matrix_world = Matrix.Translation((-5.0, 5.0, 5.0))
    bpy.context.view_layer.update()
    assert _panel().apply_anchor_relative(bpy.context, scene.pose_library[index]) == 1
    got = _controller(partner).matrix_world
    assert _close(got.to_translation(), truth.to_translation())
    assert _same_rotation(got.to_quaternion(), truth.to_quaternion())


def test_apply_pose_waits_for_dock_edit(scene, enzyme_and_partner):
    _hb, _ub, enzyme, partner = enzyme_and_partner
    pose = _create_pose("Docked", [enzyme, partner])
    index = list(scene.pose_library).index(pose)
    _controller(partner).location.x += 1.0
    bpy.context.view_layer.update()
    moved = _controller(partner).matrix_world.copy()
    cleanup = _ensure_dock_edit_property()
    try:
        scene.pb_dock_edit.active = True
        assert bpy.ops.proteinblender.apply_pose(
            'EXEC_DEFAULT', pose_index=index, use_anchor_relative=True) == {'CANCELLED'}
        assert _close(_controller(partner).matrix_world.to_translation(), moved.to_translation())
        scene.pb_dock_edit.active = False
        assert bpy.ops.proteinblender.apply_pose(
            'EXEC_DEFAULT', pose_index=index, use_anchor_relative=True) == {'FINISHED'}
    finally:
        if hasattr(scene, "pb_dock_edit") and hasattr(scene.pb_dock_edit, "active"):
            scene.pb_dock_edit.active = False
        cleanup()


def _entry(pose, pid):
    return next(t for t in pose.transforms if t.is_controller and t.puppet_id == pid)


def _entries(pose, pid):
    return [(t.slot_id, t.object_name, tuple(t.location), tuple(t.rotation_euler),
             tuple(t.scale), t.is_controller, t.has_anchor_relative,
             tuple(t.anchor_relative_location), tuple(t.anchor_relative_rotation),
             t.capture_offset_nm, t.capture_rotation_deg, t.two_fold_symmetry,
             t.dock_patches_json, t.baseline_overlap_json)
            for t in pose.transforms if t.puppet_id == pid]


def test_saving_one_dock_keeps_other_partners_and_tolerances(scene, enzyme_and_partner):
    _hb, _ub, enzyme, partner = enzyme_and_partner
    third_mol = H.import_local("1ubq.pdb", "1ubq_third")
    third = _make_puppet(third_mol, 1, "Third")
    _controller(third).matrix_world = (
        Matrix.Translation((0.4, 1.2, -0.9)) @ Euler((0.7, 0.1, -0.3)).to_matrix().to_4x4())
    bpy.context.view_layer.update()
    pose = _create_pose("Complex", [enzyme, partner, third])
    index = list(scene.pose_library).index(pose)

    for pid, offset, angle in ((partner, 1.25, 30.0), (third, 0.9, 60.0)):
        t = _entry(pose, pid)
        t.capture_offset_nm, t.capture_rotation_deg, t.two_fold_symmetry = offset, angle, True
        t.dock_patches_json, t.baseline_overlap_json = '{"p": 1}', '{"o": 2}'
    third_before = _entries(pose, third)

    # Re-dock the partner, then save only [anchor, partner].
    _controller(partner).location.y += 0.6
    _controller(third).location.z += 2.0   # moved, but not part of this save
    bpy.context.view_layer.update()
    truth = _panel().anchor_relative_transform(_controller(enzyme).matrix_world,
                                               _controller(partner).matrix_world)
    _panel().capture_pose_into(bpy.context, pose, [enzyme, partner],
                               preserve_other_puppets=True)
    pose = scene.pose_library[index]
    assert pose.puppet_ids.split(",") == [enzyme, partner, third]
    assert _entries(pose, third) == third_before, "untouched partner changed"
    p = _entry(pose, partner)
    assert p.has_anchor_relative and p.anchor_puppet_id == enzyme
    assert _close(p.anchor_relative_location, truth[0])
    assert p.capture_offset_nm == pytest.approx(1.25)
    assert p.capture_rotation_deg == pytest.approx(30.0)
    assert p.two_fold_symmetry is True
    # The dock moved, so its cached patches no longer describe it.
    assert p.dock_patches_json == "" and p.baseline_overlap_json == ""
    assert all(t.slot_id for t in pose.transforms)

    # Update Pose recaptures everything but keeps tolerances, and the caches
    # of an unchanged dock.
    p.dock_patches_json = '{"p": 3}'
    assert bpy.ops.proteinblender.capture_pose('EXEC_DEFAULT', pose_index=index) == {'FINISHED'}
    pose = scene.pose_library[index]
    p, t3 = _entry(pose, partner), _entry(pose, third)
    assert p.capture_offset_nm == pytest.approx(1.25) and p.dock_patches_json == '{"p": 3}'
    assert t3.capture_rotation_deg == pytest.approx(60.0) and t3.two_fold_symmetry
    assert t3.dock_patches_json == "", "the third partner moved: its cache is stale"

    # The default call still replaces the pose's puppets (Create Pose).
    _panel().capture_pose_into(bpy.context, pose, [enzyme, partner])
    assert scene.pose_library[index].puppet_ids.split(",") == [enzyme, partner]
    assert _entry(scene.pose_library[index], partner).capture_offset_nm == pytest.approx(1.25)


def _strand_array(residues):
    """An AtomArray of ``(chain, res_id, res_name, atom, xyz)`` atoms."""
    import biotite.structure as struc
    array = struc.AtomArray(len(residues))
    for i, (chain, res_id, res_name, atom, xyz) in enumerate(residues):
        array.chain_id[i] = chain
        array.res_id[i] = res_id
        array.res_name[i] = res_name
        array.atom_name[i] = atom
        array.element[i] = atom[0]
        array.hetero[i] = res_name not in {"A", "C", "G", "U"}
        array.coord[i] = xyz
    return array


def test_phosphorus_only_link_stays_on_its_strand():
    import biotite.structure as struc
    from proteinblender.core.hetero_groups import _free_nucleotides
    # A modified, phosphorus-only residue on strand A, with another strand's
    # phosphorus 6 A away and nothing of its own strand near.
    lonely = _strand_array([
        ("A", 1, "PSU", "P", (0.0, 0.0, 0.0)),
        ("B", 1, "U", "P", (6.0, 0.0, 0.0)),
    ])
    assert struc.filter_nucleotides(lonely)[0], "PSU must count as a nucleotide"
    assert _free_nucleotides(lonely)[0], "linked across strands"

    # Its own strand's neighbour 6 A away links it.
    linked = _strand_array([
        ("A", 1, "PSU", "P", (0.0, 0.0, 0.0)),
        ("A", 2, "U", "P", (6.0, 0.0, 0.0)),
        ("B", 1, "U", "P", (3.0, 3.0, 0.0)),
    ])
    assert not _free_nucleotides(linked)[0]


def test_nucleic_backbone_without_c1_still_fits():
    from proteinblender.core import structural_alignment as sa
    array = _biotite("1ob2.pdb.gz")
    array = array[~((array.chain_id == "B") & (array.atom_name == "C1'"))]
    identity = sa.AtomIdentity.from_array(array)
    strands = sa.nucleic_chains(identity)
    assert "B" in strands and all('c1' not in r for r in strands["B"])
    canonical = [r for r in strands["B"] if r['name'] in sa.NUCLEOTIDE_CODES]
    assert canonical, "plain bases without C1' must stay in the strand"
    source = array.coord.astype(np.float64)
    target = _moved(source)
    fit = sa.fit_partner(identity, source, identity, target, "B", "B")
    assert fit.method == 'NUCLEIC_BACKBONE' and fit.aligned and fit.rmsd < 1e-3
    # An incomplete plain base is no ligand.
    assert not any(key[0] == "B" and key[3] in sa.NUCLEOTIDE_CODES
                   for key in sa.ligand_groups(identity))


def test_legacy_thumbnail_view_keeps_its_orientation(scene, enzyme_and_partner):
    from proteinblender.core import pose_thumbnail as pt
    _hb, _ub, enzyme, partner = enzyme_and_partner
    lexical_first, other = sorted([enzyme, partner])
    q_old = Quaternion(Vector((0.2, 0.9, -0.4)).normalized(), 1.1)

    def legacy(ids):
        pose = scene.pose_library.add()
        pose.puppet_ids = ",".join(ids)
        pose.thumbnail_view = tuple(q_old)
        pose.has_thumbnail_view = True
        return pose

    # Listed anchor differs from the legacy (lexical) anchor: same world view.
    pose = legacy([other, lexical_first])
    world_before = _controller(lexical_first).matrix_world.to_quaternion() @ q_old
    assert pt.thumbnail_view_anchor(pose) == lexical_first
    assert pt.migrate_thumbnail_view(scene, pose) is True
    assert pose["pb_thumbnail_view_anchor"] == other
    world_after = (_controller(other).matrix_world.to_quaternion()
                   @ Quaternion(tuple(pose.thumbnail_view)))
    assert _same_rotation(world_after, world_before)
    # Once only.
    migrated = tuple(pose.thumbnail_view)
    assert pt.migrate_thumbnail_view(scene, pose) is False
    assert tuple(pose.thumbnail_view) == migrated
    assert pt._find_reference_view(scene, pose, [other, lexical_first]) == migrated

    # Same anchor either way: untouched, just recorded.
    same = legacy([lexical_first, other])
    assert pt.migrate_thumbnail_view(scene, same) is False
    assert _same_rotation(tuple(same.thumbnail_view), tuple(q_old))
    assert same["pb_thumbnail_view_anchor"] == lexical_first

    # The legacy anchor's controller is gone: the view is dropped, not misused.
    assert "aa_missing" < other
    gone = legacy([other, "aa_missing"])
    assert pt.migrate_thumbnail_view(scene, gone) is True
    assert gone.has_thumbnail_view is False
    assert gone["pb_thumbnail_view_anchor"] == other
