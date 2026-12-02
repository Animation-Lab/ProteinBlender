"""Ligands show on import, and each is a child of its own with its own name.

A structure's ligands are listed under the chain each follows, one row and one
object each, named from the PDB: "ligand: NAD", or "ligand: HEM A 142" where
the same code occurs more than once. Each can be hidden, deleted, recolored,
restyled, resized, renamed, selected, moved and keyed without touching the
others; the protein's pencil shows and hides all of them at once, and Create
Keyframe keys them together or one by one. Ions and water stay off.

Ground truth is the structure files' own text (residue names, numbers, chains
and coordinates) against what Blender draws.
"""

import gzip

import bpy
import numpy as np
import pytest

import helpers as H

FIXTURE = "4bv3.cif.gz"
#: 4BV3's ligand residues, from its HETATM records by eye.
SIRT3 = {"ligand: NAD": 1392, "ligand: APR": 1393, "ligand: OCZ": 1394,
         "ligand: GOL A 1397": 1397, "ligand: GOL A 1398": 1398}

RED = (1.0, 0.0, 0.0, 1.0)
BLUE = (0.0, 0.0, 1.0, 1.0)


def _file_atoms():
    """Author chain A of 4BV3: (group_PDB, res_name, auth_seq_id)."""
    with gzip.open(H.data_path(FIXTURE), "rt") as handle:
        fields = [line.split() for line in handle if line.startswith(("ATOM ", "HETATM"))]
    return [(f[0], f[5], int(f[16])) for f in fields if f[18] == "A"]


def _polymer_res_ids():
    return {a[2] for a in _file_atoms() if a[0] == "ATOM"}


def _drawn(names=None):
    """(res_id, world position) of every vertex Blender draws."""
    bpy.context.view_layer.update()
    ids, points = [np.zeros(0, int)], [np.zeros((0, 3))]
    for instance in bpy.context.evaluated_depsgraph_get().object_instances:
        owner = (instance.parent.original if instance.is_instance
                 else instance.object.original)
        if names is not None and owner.name not in names:
            continue
        if instance.object.type not in ("MESH", "POINTCLOUD"):
            continue
        data = instance.object.data
        attr = data.attributes.get("res_id")
        if attr is None or attr.domain != "POINT" or not len(attr.data):
            continue
        n = len(attr.data)
        res = np.zeros(n, dtype=np.int32)
        attr.data.foreach_get("value", res)
        co = np.zeros(n * 3, dtype=np.float32)
        data.attributes["position"].data.foreach_get("vector", co)
        matrix = np.array(instance.matrix_world)
        ids.append(res)
        points.append(co.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3])
    return np.concatenate(ids), np.concatenate(points)


def _drawn_ids(names=None):
    return {int(i) for i in _drawn(names)[0]}


def _colors(name):
    """The distinct colors Blender draws an object in."""
    bpy.context.view_layer.update()
    found = []
    for instance in bpy.context.evaluated_depsgraph_get().object_instances:
        owner = (instance.parent.original if instance.is_instance
                 else instance.object.original)
        attr = (instance.object.data.attributes.get("Color")
                if owner.name == name and instance.object.type in ("MESH", "POINTCLOUD")
                else None)
        if attr is not None and len(attr.data):
            values = np.zeros(len(attr.data) * 4, dtype=np.float32)
            attr.data.foreach_get("color", values)
            found.append(values.reshape(-1, 4)[:, :3])
    assert found, f"{name} draws nothing with a color"
    return {tuple(float(v) for v in c)
            for c in np.unique(np.round(np.concatenate(found), 2), axis=0)}


def _groups(mid):
    return [r for r in bpy.context.scene.outliner_items
            if r.item_type == "HETERO" and r.parent_id == mid]


def _one_ligands_row(mid):
    """The row of a protein saved while its ligands were one object."""
    return next(r for r in _groups(mid) if r.name.startswith("Ligands"))


def _ligands(mid):
    """{row name: row} of the protein's ligands, under whichever row they are
    listed: each ligand's row id is its protein's id, "_hetero_ligand_" and
    its number. Not a puppet's row for one."""
    prefix = f"{mid}_hetero_ligand_"
    return {r.name: r for r in bpy.context.scene.outliner_items
            if r.item_type == "HETERO" and r.item_id.startswith(prefix)
            and not r.reference_target_id}


def _object(mid, name):
    return bpy.data.objects[_ligands(mid)[name].object_name]


def _edit(item_id, **fields):
    assert bpy.ops.proteinblender.edit_hetero_group(
        'EXEC_DEFAULT', item_id=item_id, **fields) == {"FINISHED"}


def _eye(item_id):
    assert bpy.ops.proteinblender.toggle_visibility(item_id=item_id) == {"FINISHED"}


def _delete(item_id):
    assert bpy.ops.proteinblender.delete_ligand('EXEC_DEFAULT', item_id=item_id) == {"FINISHED"}


def _duplicate(mid):
    before = set(H.sm().molecules)
    assert bpy.ops.molecule.duplicate_protein(molecule_id=mid) == {"FINISHED"}
    return (set(H.sm().molecules) - before).pop()


@pytest.fixture
def sirt3(scene):
    return H.import_local(FIXTURE, "4bv3")


# ---------------------------------------------------------------------------
# Import: shown, one child each, named from the PDB
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_import_shows_the_ligands_and_not_the_ions_or_water(sirt3):
    """Each under chain A; nothing under the protein but its chain."""
    assert _groups(sirt3) == []
    assert set(_ligands(sirt3)) == set(SIRT3)
    chains = {r.item_id for r in bpy.context.scene.outliner_items if r.item_type == "CHAIN"}
    assert {r.parent_id for r in _ligands(sirt3).values()} <= chains
    assert _drawn_ids() == _polymer_res_ids() | set(SIRT3.values())


@pytest.mark.integration
def test_each_ligand_is_a_named_child_drawing_only_itself(sirt3):
    chain, = (d.object for d in H.sm().molecules[sirt3].domains.values())
    assert set(_ligands(sirt3)) == set(SIRT3)
    for name, res_id in SIRT3.items():
        obj = _object(sirt3, name)
        assert obj.parent == chain
        assert name in obj.name
        assert _drawn_ids([obj.name]) == {res_id}, name
    objects = {row.object_name for row in _ligands(sirt3).values()}
    assert len(objects) == len(SIRT3)


@pytest.mark.integration
def test_the_same_code_twice_is_told_apart_by_chain_and_number(scene):
    """4HHB HET records: HEM in A 142, B 148, C 142 and D 148. Its PO4 are ions."""
    mid = H.import_local("4hhb.pdb", "4hhb")
    with open(H.data_path("4hhb.pdb")) as handle:
        hemes = {(line[12], int(line[13:17])) for line in handle
                 if line.startswith("HET ") and line[7:10] == "HEM"}
    assert hemes == {("A", 142), ("B", 148), ("C", 142), ("D", 148)}
    assert set(_ligands(mid)) == {f"ligand: HEM {c} {n}" for c, n in hemes}
    # A and C (and B and D) share a number, so each is told apart by its place.
    centers = [_drawn([r.object_name])[1].mean(axis=0) for r in _ligands(mid).values()]
    gaps = [np.linalg.norm(a - b) for i, a in enumerate(centers) for b in centers[:i]]
    assert min(gaps) > 0.1, gaps


@pytest.mark.integration
@pytest.mark.parametrize("fixture", ["1atn.pdb", "1atn.cif.gz"])
def test_a_linked_sugar_chain_is_one_ligand(scene, fixture):
    """1ATN's HETATM: ATP A 375 and the sugars NAG B 1, NAG B 2 and BMA B 3,
    joined O4-C1 (its CONECT records). ACE A 0 is the first residue of chain
    A's sequence (its SEQRES), so no ligand (test_chain_sequence.py)."""
    mid = H.import_local(fixture, "1atn")
    drawn = {name: _drawn_ids([row.object_name]) for name, row in _ligands(mid).items()}
    assert drawn == {"ligand: ATP": {375}, "ligand: NAG-NAG-BMA": {1, 2, 3}}


@pytest.mark.integration
def test_the_tooltip_gives_the_full_name_and_the_place(sirt3):
    """_chem_comp.name of OCZ in 4BV3's own file, and its chain and number."""
    with gzip.open(H.data_path(FIXTURE), "rt") as handle:
        assert "chloro-2,3,4,9-tetrahydro-1H-carbazole" in handle.read()
    tooltip = _ligands(sirt3)["ligand: OCZ"].tooltip
    assert "carbazole" in tooltip
    assert "Chain A" in tooltip and "1394" in tooltip


@pytest.mark.integration
def test_a_structure_with_no_ligand_has_no_ligands_row(scene):
    mid = H.import_local("1ubq.pdb", "1ubq")
    assert _groups(mid) == []


@pytest.mark.integration
def test_a_ligand_stands_where_the_file_puts_it(scene):
    """1AKE's AP5: its offset from CA of chain A's residue 1, in the PDB text."""
    mid = H.import_local("1ake.pdb", "1ake")
    atoms, anchor = {"A": [], "B": []}, None
    with open(H.data_path("1ake.pdb")) as handle:
        for line in handle:
            xyz = [float(line[a:b]) for a, b in ((30, 38), (38, 46), (46, 54))] \
                if line.startswith(("ATOM", "HETATM")) else None
            if line.startswith("HETATM") and line[17:20] == "AP5":
                atoms[line[21]].append(xyz)
            if (line.startswith("ATOM") and line[12:16].strip() == "CA"
                    and line[21] == "A" and int(line[22:26]) == 1):
                anchor = np.array(xyz)
    domain = next(d.object for d in H.sm().molecules[mid].domains.values()
                  if d.chain_id == "A")
    bpy.context.view_layer.update()
    mesh = domain.data
    alpha = np.zeros(len(mesh.vertices), bool)
    mesh.attributes["is_alpha_carbon"].data.foreach_get("value", alpha)
    res = np.zeros(len(mesh.vertices), np.int32)
    mesh.attributes["res_id"].data.foreach_get("value", res)
    first = next(i for i in np.flatnonzero(alpha & (res == 1)))     # chain A comes first
    from proteinblender.core.domain_space import local_to_world
    origin = np.array(local_to_world(domain, mesh.vertices[first].co))
    for chain in "AB":
        row = _ligands(mid)[f"ligand: AP5 {chain} 215"]
        _ids, points = _drawn([row.object_name])
        wanted = (np.mean(atoms[chain], axis=0) - anchor) * 0.01
        np.testing.assert_allclose(points.mean(axis=0) - origin, wanted, atol=5e-3)


# ---------------------------------------------------------------------------
# One ligand at a time
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_one_eye_hides_one_ligand(sirt3):
    row = _ligands(sirt3)["ligand: NAD"]
    _eye(row.item_id)
    assert _drawn_ids() == _polymer_res_ids() | (set(SIRT3.values()) - {1392})
    _eye(row.item_id)
    assert _drawn_ids() == _polymer_res_ids() | set(SIRT3.values())


@pytest.mark.integration
def test_deleting_one_ligand_takes_only_that_one(sirt3):
    doomed = _ligands(sirt3)["ligand: APR"]
    name = doomed.object_name
    trees = len(bpy.data.node_groups)
    _delete(doomed.item_id)
    assert bpy.data.objects.get(name) is None
    assert len(bpy.data.node_groups) == trees - 1, "its node tree was left behind"
    assert set(_ligands(sirt3)) == set(SIRT3) - {"ligand: APR"}
    assert _drawn_ids() == _polymer_res_ids() | (set(SIRT3.values()) - {1393})
    # A copy of the protein, and a tick off and on, leave it deleted.
    copy = _duplicate(sirt3)
    assert set(_ligands(copy)) == set(SIRT3) - {"ligand: APR"}
    for show in (False, True):
        bpy.ops.proteinblender.edit_protein_visuals(
            'EXEC_DEFAULT', item_id=sirt3, show_ligands=show)
    assert set(_ligands(sirt3)) == set(SIRT3) - {"ligand: APR"}


@pytest.mark.integration
def test_deleting_every_ligand_takes_the_row_and_the_checkbox(sirt3):
    from proteinblender.core import hetero_groups
    for name in SIRT3:
        _delete(_ligands(sirt3)[name].item_id)
    assert _groups(sirt3) == []
    assert _drawn_ids() == _polymer_res_ids()
    assert hetero_groups.LIGAND not in hetero_groups.counts(H.sm().molecules[sirt3])
    assert bpy.ops.molecule.delete(molecule_id=sirt3) == {"FINISHED"}


@pytest.mark.integration
def test_only_a_ligand_can_be_deleted(sirt3):
    H.show_groups(sirt3, "ions")
    objects = len(bpy.data.objects)
    for row in _groups(sirt3):
        with pytest.raises(RuntimeError, match="Could not find the ligand"):
            bpy.ops.proteinblender.delete_ligand('EXEC_DEFAULT', item_id=row.item_id)
    assert len(bpy.data.objects) == objects


@pytest.mark.integration
def test_a_color_and_a_style_reach_one_ligand(sirt3):
    others = {n: _colors(r.object_name) for n, r in _ligands(sirt3).items()
              if n != "ligand: NAD"}
    nad = _ligands(sirt3)["ligand: NAD"]
    _edit(nad.item_id, vs_color=RED, vs_by_element=False, vs_style='sticks')
    assert _colors(_object(sirt3, "ligand: NAD").name) == {RED[:3]}
    from proteinblender.core.visual_style import get_object_style
    styles = {n: get_object_style(_object(sirt3, n)) for n in SIRT3}
    assert styles == {n: 'sticks' if n == "ligand: NAD" else 'spheres' for n in SIRT3}
    assert {n: _colors(_object(sirt3, n).name) for n in others} == others
    np.testing.assert_allclose(_ligands(sirt3)["ligand: NAD"].row_color, RED, atol=0.01)


@pytest.mark.integration
def test_a_size_reaches_one_ligand(sirt3):
    widths = {n: np.ptp(_drawn([_object(sirt3, n).name])[1], axis=0) for n in SIRT3}
    _edit(_ligands(sirt3)["ligand: OCZ"].item_id, vs_size=2.0)
    after = {n: np.ptp(_drawn([_object(sirt3, n).name])[1], axis=0) for n in SIRT3}
    assert (after["ligand: OCZ"] > widths["ligand: OCZ"] + 1e-3).all()
    for name in set(SIRT3) - {"ligand: OCZ"}:
        np.testing.assert_allclose(after[name], widths[name], atol=1e-5)


@pytest.mark.integration
def test_a_swatch_recolors_one_ligand(sirt3):
    others = {n: _colors(_object(sirt3, n).name) for n in SIRT3 if n != "ligand: GOL A 1398"}
    _ligands(sirt3)["ligand: GOL A 1398"].row_color = BLUE
    assert BLUE[:3] in _colors(_object(sirt3, "ligand: GOL A 1398").name)
    assert {n: _colors(_object(sirt3, n).name) for n in others} == others


@pytest.mark.integration
def test_a_ligand_can_be_renamed_and_stays_unique(sirt3):
    _edit(_ligands(sirt3)["ligand: OCZ"].item_id, new_name="EX-527")
    assert set(_ligands(sirt3)) == set(SIRT3) - {"ligand: OCZ"} | {"EX-527"}
    assert _drawn_ids([_object(sirt3, "EX-527").name]) == {1394}
    # The name outlives a rebuild, and a name already taken is not doubled.
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    _edit(_ligands(sirt3)["ligand: NAD"].item_id, new_name="EX-527")
    names = list(_ligands(sirt3))
    assert len(names) == len(set(names)) == 5
    # An empty name is no name.
    _edit(_ligands(sirt3)["ligand: APR"].item_id, new_name="  ")
    assert "ligand: APR" in _ligands(sirt3)


@pytest.mark.integration
def test_a_ligand_turns_about_its_own_center_and_follows_the_protein(sirt3):
    nad = _object(sirt3, "ligand: NAD")
    _ids, before = _drawn([nad.name])
    nad.rotation_euler.z += np.pi
    _ids, turned = _drawn([nad.name])
    np.testing.assert_allclose(turned.mean(axis=0), before.mean(axis=0), atol=0.02)
    assert np.abs(turned - before).max() > 0.05     # it did turn
    nad.rotation_euler.z -= np.pi

    protein = H.sm().molecules[sirt3].object
    protein.location.x += 3.0
    _ids, after = _drawn([nad.name])
    np.testing.assert_allclose(after - before, np.tile((3.0, 0, 0), (len(after), 1)), atol=1e-4)


@pytest.mark.integration
def test_selecting_goes_both_ways(sirt3):
    from proteinblender.handlers.selection_sync import update_outliner_from_blender_selection
    nad = _ligands(sirt3)["ligand: NAD"]
    assert bpy.ops.proteinblender.outliner_select(item_id=nad.item_id) == {"FINISHED"}
    assert [o.name for o in bpy.context.selected_objects] == [nad.object_name]
    assert bpy.context.view_layer.objects.active.name == nad.object_name

    bpy.ops.object.select_all(action='DESELECT')
    update_outliner_from_blender_selection()
    assert not any(r.is_selected for r in _ligands(sirt3).values())
    _object(sirt3, "ligand: APR").select_set(True)
    update_outliner_from_blender_selection()
    assert [n for n, r in _ligands(sirt3).items() if r.is_selected] == ["ligand: APR"]
    for name in SIRT3:
        _object(sirt3, name).select_set(True)
    update_outliner_from_blender_selection()
    assert all(r.is_selected for r in _ligands(sirt3).values())


@pytest.mark.integration
def test_a_ligand_deleted_in_the_viewport_is_no_longer_listed(sirt3):
    bpy.ops.object.select_all(action='DESELECT')
    obj = _object(sirt3, "ligand: OCZ")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.delete()
    # The timer that follows a deletion calls this; it does not run headless.
    H.scene_manager_module().purge_orphaned_molecules()
    assert set(_ligands(sirt3)) == set(SIRT3) - {"ligand: OCZ"}


# ---------------------------------------------------------------------------
# All of them at once: the protein's row and its pencil
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_a_chains_row_opens_and_closes_over_its_ligands(sirt3):
    """Each ligand is listed under the chain the file puts it in."""
    from proteinblender.panels.protein_outliner_panel import PROTEINBLENDER_UL_outliner as UL
    items = bpy.context.scene.outliner_items
    chain_id = _ligands(sirt3)["ligand: NAD"].parent_id
    chain = next(r for r in items if r.item_id == chain_id)
    assert chain.item_type == "CHAIN" and chain.name == "Chain A" and chain.is_expanded
    mine = {name for name, row in _ligands(sirt3).items() if row.parent_id == chain_id}
    assert "ligand: NAD" in mine

    class Probe:
        _should_show_item_by_parent = UL._should_show_item_by_parent

    def shown():
        return {items[i].name for i in range(len(items))
                if Probe()._should_show_item_by_parent(items, i)}

    assert mine <= shown()
    assert bpy.ops.proteinblender.toggle_expand(item_id=chain_id) == {"FINISHED"}
    assert not mine & shown()
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    assert not mine & shown(), "a rebuild opened it again"


@pytest.mark.integration
def test_no_row_stands_for_all_the_ligands(sirt3):
    """Every ligand row is one ligand: no row without an object of its own."""
    hetero = [r for r in bpy.context.scene.outliner_items if r.item_type == "HETERO"]
    assert hetero and all(r.object_name for r in hetero)
    assert not [r.name for r in hetero if r.name.startswith("Ligands")]


@pytest.mark.integration
def test_ticking_the_protein_ticks_every_ligand(sirt3):
    assert bpy.ops.proteinblender.outliner_select(item_id=sirt3) == {"FINISHED"}
    assert all(r.is_selected for r in _ligands(sirt3).values())
    assert ({r.object_name for r in _ligands(sirt3).values()}
            <= {o.name for o in bpy.context.selected_objects})


@pytest.mark.integration
def test_the_checkbox_takes_them_all_off_and_brings_back_what_was_shown(sirt3):
    _eye(_ligands(sirt3)["ligand: NAD"].item_id)
    _ligands(sirt3)["ligand: OCZ"].row_color = RED
    bpy.ops.proteinblender.edit_protein_visuals('EXEC_DEFAULT', item_id=sirt3, show_ligands=False)
    assert _groups(sirt3) == []
    assert _drawn_ids() == _polymer_res_ids()
    bpy.ops.proteinblender.edit_protein_visuals('EXEC_DEFAULT', item_id=sirt3, show_ligands=True)
    assert set(_ligands(sirt3)) == set(SIRT3)
    # Ticking is asking to see them all, as it always was for a group.
    assert _drawn_ids() == _polymer_res_ids() | set(SIRT3.values())
    assert RED[:3] in _colors(_object(sirt3, "ligand: OCZ").name)


@pytest.mark.integration
def test_the_pencil_opens_ticked_and_counts_the_ligands(sirt3):
    from proteinblender.core import hetero_groups
    assert hetero_groups.counts(H.sm().molecules[sirt3]) == {
        hetero_groups.LIGAND: 5, hetero_groups.ION: 4, hetero_groups.WATER: 123}
    # An edit that does not name them leaves them shown.
    assert bpy.ops.proteinblender.edit_protein_visuals(
        'EXEC_DEFAULT', item_id=sirt3, vs_style='sticks') == {"FINISHED"}
    assert set(_ligands(sirt3)) == set(SIRT3)


# ---------------------------------------------------------------------------
# Copies: duplicates, assemblies, Realize
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_a_duplicate_keeps_each_ligand_as_it_is(sirt3):
    _ligands(sirt3)["ligand: NAD"].row_color = RED
    _eye(_ligands(sirt3)["ligand: APR"].item_id)
    _edit(_ligands(sirt3)["ligand: OCZ"].item_id, new_name="EX-527")
    moved = _object(sirt3, "ligand: GOL A 1397")
    moved.location.x += 0.7
    moved.rotation_euler.z += 1.0
    _ids, there = _drawn([moved.name])

    copy = _duplicate(sirt3)
    assert set(_ligands(copy)) == set(SIRT3) - {"ligand: OCZ"} | {"EX-527"}
    assert RED[:3] in _colors(_object(copy, "ligand: NAD").name)
    assert _drawn_ids([_object(copy, "ligand: APR").name]) == set()
    _ids, copied = _drawn([_object(copy, "ligand: GOL A 1397").name])
    np.testing.assert_allclose(copied, there, atol=1e-4)
    # Two proteins, two sets: one's edit is not the other's.
    _delete(_ligands(copy)["ligand: NAD"].item_id)
    assert "ligand: NAD" in _ligands(sirt3)
    assert 1392 in _drawn_ids([_object(sirt3, "ligand: NAD").name])


def _placed(name):
    """World centers of every copy of an object Blender draws."""
    bpy.context.view_layer.update()
    centers = []
    for instance in bpy.context.evaluated_depsgraph_get().object_instances:
        owner = (instance.parent.original if instance.is_instance
                 else instance.object.original)
        if owner.name != name or instance.object.type not in ("MESH", "POINTCLOUD"):
            continue
        attr = instance.object.data.attributes.get("position")
        if attr is None or not len(attr.data):
            continue
        co = np.zeros(len(attr.data) * 3, dtype=np.float32)
        attr.data.foreach_get("vector", co)
        matrix = np.array(instance.matrix_world)
        centers.append(co.reshape(-1, 3).mean(axis=0) @ matrix[:3, :3].T + matrix[:3, 3])
    return np.array(sorted(map(tuple, np.round(centers, 4))))


def _remark_350(path):
    """{assembly id: (chains, transform count)} by REMARK 350 text."""
    found, current = {}, None
    with open(H.data_path(path)) as handle:
        for line in handle:
            if line.startswith("REMARK 350 BIOMOLECULE:"):
                current = line.split(":")[1].strip()
                found[current] = [set(), 0]
            elif line.startswith("REMARK 350 APPLY") or line.startswith("REMARK 350                    AND CHAINS"):
                found[current][0] |= set(line.split(":")[1].replace(" ", "").strip().split(",")) - {""}
            elif line.startswith("REMARK 350   BIOMT1"):
                found[current][1] += 1
    return found


@pytest.mark.integration
def test_an_assembly_of_one_chain_draws_only_its_own_ligand(scene):
    """1AKE REMARK 350: biomolecule 1 is chain A, 2 is chain B, once each."""
    from proteinblender.core import assembly
    assert _remark_350("1ake.pdb") == {"1": [{"A"}, 1], "2": [{"B"}, 1]}
    mid = H.import_local("1ake.pdb", "1ake")
    home = {c: _placed(_object(mid, f"ligand: AP5 {c} 215").name) for c in "AB"}
    for assembly_id, chain, other in (("1", "A", "B"), ("2", "B", "A")):
        assert assembly.build_assembly(H.sm().molecules[mid], assembly_id)
        np.testing.assert_allclose(
            _placed(_object(mid, f"ligand: AP5 {chain} 215").name), home[chain], atol=2e-3)
        assert len(_placed(_object(mid, f"ligand: AP5 {other} 215").name)) == 0
    assembly.clear_assembly(H.sm().molecules[mid])
    for chain in "AB":
        np.testing.assert_allclose(
            _placed(_object(mid, f"ligand: AP5 {chain} 215").name), home[chain], atol=1e-4)


def _make_c3(mid):
    scene = bpy.context.scene
    scene.pb_symmetry_kind, scene.pb_symmetry_order = "C", 3
    assert bpy.ops.molecule.symmetry_dialog(
        target_id=mid, source="GENERATED") == {"FINISHED"}


@pytest.mark.integration
def test_every_symmetry_copy_carries_every_ligand(sirt3):
    """A made C3: each ligand is drawn three times, a third of a turn apart
    about the axis, so as far from it as the first one is."""
    homes = {n: _placed(_object(sirt3, n).name)[0] for n in SIRT3}
    _make_c3(sirt3)
    for name in SIRT3:
        places = _placed(_object(sirt3, name).name)
        assert len(places) == 3, name
        assert np.linalg.norm(places - homes[name], axis=1).min() < 2e-3
        sides = [np.linalg.norm(places[i] - places[i - 1]) for i in range(3)]
        np.testing.assert_allclose(sides, np.mean(sides), rtol=1e-2)


@pytest.mark.integration
def test_a_hidden_subunit_takes_its_ligands_with_it(sirt3):
    """Hidden in the Subunits list, then realized: a copy that cannot be seen
    leaves no ligand floating where it was."""
    from proteinblender.core import subunit_colors
    _make_c3(sirt3)
    molecule = H.sm().molecules[sirt3]
    places = {n: _placed(_object(sirt3, n).name) for n in SIRT3}
    assert subunit_colors.set_hidden(molecule, ["1:A"], True) == 1
    for name in SIRT3:
        left = _placed(_object(sirt3, name).name)
        assert len(left) == 2, name
        assert all(np.linalg.norm(places[name] - p, axis=1).min() < 1e-3 for p in left)
    assert subunit_colors.set_hidden(molecule, ["1:A"], False) == 1
    assert len(_placed(_object(sirt3, "ligand: NAD").name)) == 3
    subunit_colors.set_hidden(molecule, ["1:A"], True)

    before = set(H.sm().molecules)
    assert bpy.ops.molecule.realize_copies('EXEC_DEFAULT', molecule_id=sirt3) == {"FINISHED"}
    copies = set(H.sm().molecules) - before
    assert len(copies) == 2
    proteins = [sirt3, *copies]
    drawn = {mid: sum(len(_placed(r.object_name)) for r in _ligands(mid).values())
             for mid in proteins}
    assert sorted(drawn.values()) == [0, 5, 5]
    hidden = next(mid for mid, count in drawn.items() if count == 0)
    assert all(d.object.hide_get() for d in H.sm().molecules[hidden].domains.values())


@pytest.mark.integration
def test_deleting_a_ligand_from_an_assembly_leaves_nothing_of_it(scene):
    from proteinblender.core import assembly
    mid = H.import_local("4hhb.pdb", "4hhb")
    molecule = H.sm().molecules[mid]
    assert assembly.build_assembly(molecule, "1")
    name = _ligands(mid)["ligand: HEM A 142"].object_name
    clouds = {o.name for o in bpy.data.objects if name in o.name and o.name != name}
    assert clouds       # sanity: the assembly made something for it
    _delete(_ligands(mid)["ligand: HEM A 142"].item_id)
    assert not [o.name for o in bpy.data.objects if o.name in clouds]
    assert assembly.is_assembly_built(molecule)
    assert len(_ligands(mid)) == 3
    assembly.clear_assembly(molecule)
    for row in _ligands(mid).values():
        assert len(_placed(row.object_name)) == 1


@pytest.mark.integration
@pytest.mark.parametrize("ticked_first", [True, False])
def test_a_realized_protein_has_ligands_of_its_own(scene, ticked_first):
    """Two placements of all of 4HHB, home and 1 unit along x, realized with its
    ligands ticked and unticked: the copy's are ticked as the source's are."""
    mid = H.import_local("4hhb.pdb", "4hhb")
    molecule = H.sm().molecules[mid]
    from proteinblender.core import assembly
    from mathutils import Matrix
    moves = [(np.eye(3), np.zeros(3)), (np.eye(3), np.array([100.0, 0.0, 0.0]))]
    assert assembly.apply_operators(molecule, moves, "X")
    if not ticked_first:
        bpy.ops.proteinblender.edit_protein_visuals(
            'EXEC_DEFAULT', item_id=mid, show_ligands=False)
    before = set(H.sm().molecules)
    assert bpy.ops.molecule.realize_copies('EXEC_DEFAULT', molecule_id=mid) == {"FINISHED"}
    # Every placement draws the whole protein, so the copy is a protein with
    # ligands of its own.
    copy, = set(H.sm().molecules) - before
    if not ticked_first:
        assert _groups(copy) == []
        bpy.ops.proteinblender.edit_protein_visuals(
            'EXEC_DEFAULT', item_id=copy, show_ligands=True)
        bpy.ops.proteinblender.edit_protein_visuals(
            'EXEC_DEFAULT', item_id=mid, show_ligands=True)
    assert set(_ligands(copy)) == set(_ligands(mid))
    for name in _ligands(mid):
        shift = (_placed(_object(copy, name).name)[0] - _placed(_object(mid, name).name)[0])
        np.testing.assert_allclose(shift, (1.0, 0.0, 0.0), atol=2e-3)


@pytest.mark.integration
@pytest.mark.parametrize("hidden", ["assembly", "realized"])
def test_a_hidden_ligand_moves_with_its_protein_into_an_assembly(scene, hidden):
    """Blender works out no position for a hidden object. Hidden, carried off
    with its protein, then copied and shown, a ligand stands where it does
    beside a protein whose ligands were never hidden."""
    from mathutils import Matrix
    centers = {}
    for which in ("shown", "hidden"):
        mid = H.import_local("4bv3.cif.gz", which)
        protein = H.sm().molecules[mid].object
        name = _object(mid, "ligand: NAD").name
        if hidden == "realized":
            _make_c3(mid)
        if which == "hidden":
            _eye(_ligands(mid)["ligand: NAD"].item_id)
        bpy.context.view_layer.update()
        protein.matrix_world = Matrix.Translation((3, 1, 0)) @ Matrix.Rotation(0.7, 4, "Y")
        bpy.context.view_layer.update()
        if hidden == "assembly":
            _make_c3(mid)
        else:
            assert bpy.ops.molecule.realize_copies('EXEC_DEFAULT', molecule_id=mid) == {"FINISHED"}
        owned = [o for o in scene.objects if o.type == "MESH" and (
            o.name.startswith(name) or o.get("pb_ligand_name") == "ligand: NAD")]
        for obj in owned:
            obj.hide_set(False)
            obj.hide_viewport = obj.hide_render = False
        centers[which] = np.concatenate([p for p in (_placed(o.name) for o in owned) if len(p)])
        bpy.ops.molecule.delete(molecule_id=mid)
        for obj in [o for o in bpy.data.objects if o.type == "MESH"]:
            bpy.data.objects.remove(obj)
    assert len(centers["shown"]) == 3
    np.testing.assert_allclose(sorted(map(tuple, centers["hidden"])),
                               sorted(map(tuple, centers["shown"])), atol=2e-3)


@pytest.mark.integration
def test_a_copy_made_after_reopening_the_file_has_the_groups(sirt3, tmp_path):
    """Duplicate once in the session that imported the protein and once after
    saving and reopening: both copies draw the ligands, ions and water the file
    has, with the one renamed and the one deleted as they are."""
    from proteinblender.core import hetero_groups
    bpy.ops.proteinblender.edit_protein_visuals(
        'EXEC_DEFAULT', item_id=sirt3, show_ions=True, show_water=True)
    _edit(_ligands(sirt3)["ligand: OCZ"].item_id, new_name="EX-527")
    _delete(_ligands(sirt3)["ligand: APR"].item_id)
    path = str(tmp_path / "copied.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    H.scene_manager_module()._deferred_reconstruct_on_load()
    copy = _duplicate(sirt3)
    assert [r.name for r in _groups(copy)] == ["Ions (4)", "Water (123)"]
    assert set(_ligands(copy)) == {"ligand: NAD", "EX-527", "ligand: GOL A 1397", "ligand: GOL A 1398"}
    for name in _ligands(copy):
        assert _drawn_ids([_object(copy, name).name]) == _drawn_ids([_object(sirt3, name).name]), name
    for kind in (hetero_groups.ION, hetero_groups.WATER):
        mine, = hetero_groups.group_objects(H.sm().molecules[copy])[kind]
        theirs, = hetero_groups.group_objects(H.sm().molecules[sirt3])[kind]
        assert _drawn_ids([mine.name]) == _drawn_ids([theirs.name]) != set()


@pytest.mark.integration
def test_a_copy_of_an_animated_protein_carries_its_ligands_once(sirt3):
    """The copy keeps the protein's animation. Its ligands follow it as its
    children, so animated themselves they would go twice as far."""
    scene = bpy.context.scene
    protein = H.sm().molecules[sirt3].object
    for frame, x in ((1, 0.0), (20, 2.0)):
        protein.location.x = x
        protein.keyframe_insert("location", frame=frame)
    scene.frame_set(1)
    copy = _duplicate(sirt3)
    name = _object(copy, "ligand: NAD").name
    _ids, start = _drawn([name])
    scene.frame_set(20)
    moved = H.sm().molecules[copy].object.matrix_world.translation.x
    assert moved == pytest.approx(2.0, abs=1e-4)
    _ids, end = _drawn([name])
    np.testing.assert_allclose(end - start, np.tile((2.0, 0, 0), (len(end), 1)), atol=1e-4)


@pytest.mark.integration
def test_a_built_filament_keeps_its_ligands_inside(scene):
    """Actin's ADP is buried in the subunit's surface: a filament starts without
    it, and its pencil still offers it."""
    from proteinblender.operators.filament_operators import build_filament
    from proteinblender.core import filament_presets
    preset = next(p for p in filament_presets.PRESETS if "actin" in p.label.lower())
    molecule, message = build_filament(bpy.context, preset, 300.0)
    assert molecule is not None, message
    mid = molecule.identifier
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    assert _groups(mid) == []
    bpy.ops.proteinblender.edit_protein_visuals('EXEC_DEFAULT', item_id=mid, show_ligands=True)
    assert "ligand: ADP" in _ligands(mid)


# ---------------------------------------------------------------------------
# Keyframes
# ---------------------------------------------------------------------------

def _key(item_id, frame, object_name="", **channels):
    return bpy.ops.proteinblender.create_keyframe(
        'EXEC_DEFAULT', frame_number=frame, hetero_items=[{
            "item_id": item_id, "name": item_id, "object_name": object_name,
            "use_group": True,
            **{f"keyframe_{c}": channels.get(c, False)
               for c in ("visibility", "color", "size")}}])


@pytest.mark.integration
def test_one_ligand_can_be_keyed_on_its_own(sirt3):
    scene = bpy.context.scene
    row = _ligands(sirt3)["ligand: NAD"]
    item_id, name = row.item_id, row.object_name
    for frame in (1, 20):
        scene.frame_set(frame)
        if frame == 20:
            _eye(item_id)
        assert _key(item_id, frame, name, visibility=True) == {"FINISHED"}
    everything = _polymer_res_ids() | set(SIRT3.values())
    for frame, drawn in ((1, everything), (20, everything - {1392}), (10, everything)):
        scene.frame_set(frame)
        assert _drawn_ids() == drawn, frame


@pytest.mark.integration
def test_create_keyframe_keys_a_proteins_ligands_together(sirt3):
    """Its row for all of a protein's ligands, which is no outliner row."""
    scene = bpy.context.scene
    together = f"{sirt3}_hetero_ligand"
    assert not [r for r in scene.outliner_items if r.item_id == together]
    for frame, color in ((1, RED), (21, BLUE)):
        scene.frame_set(frame)
        for row in _ligands(sirt3).values():
            _edit(row.item_id, vs_color=color, vs_by_element=False)
        assert _key(together, frame, color=True) == {"FINISHED"}
    for frame, color in ((1, (1.0, 0.0, 0.0)), (11, (0.5, 0.0, 0.5)), (21, (0.0, 0.0, 1.0))):
        scene.frame_set(frame)
        for name in SIRT3:
            drawn, = _colors(_object(sirt3, name).name)
            np.testing.assert_allclose(drawn, color, atol=0.02, err_msg=f"{name} at {frame}")
    from proteinblender.operators.keyframe_operators import get_keyframe_frames
    assert {1, 21} <= set(get_keyframe_frames(bpy.context))
    assert bpy.ops.proteinblender.delete_keyframe(frame=21) == {"FINISHED"}
    assert 21 not in get_keyframe_frames(bpy.context)


# ---------------------------------------------------------------------------
# A protein saved before each ligand was a child of its own
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_a_file_with_one_ligands_object_still_works(sirt3):
    """Until 1.2.8 a protein had one object for all its ligands and no
    ``pb_ligand`` on its mesh. It keeps its single row, with the eye, pencil,
    swatch and checkbox it had."""
    from proteinblender.core import hetero_groups
    molecule = H.sm().molecules[sirt3]
    for name in SIRT3:
        _delete(_ligands(sirt3)[name].item_id)
    mesh = molecule.object.data
    mesh.attributes.remove(mesh.attributes["pb_ligand"])
    hetero_groups._create_group_object(
        molecule, hetero_groups.LIGAND, hetero_groups._parent_material(molecule))
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)

    row = _one_ligands_row(sirt3)
    assert row.name == "Ligands (5)" and row.object_name and not row.has_domains
    assert _ligands(sirt3) == {}
    assert _drawn_ids([row.object_name]) == set(SIRT3.values())
    # Create Keyframe keys it as the one object it is: its row id is the one
    # that now keys a protein's ligands together, which is no outliner row.
    from proteinblender.operators.keyframe_operators import get_keyframe_targets
    assert (row.object_name, row.item_id) in {
        (obj.name, item_id) for _label, obj, kind, item_id in get_keyframe_targets(bpy.context)
        if kind == "HETERO"}
    _edit(row.item_id, vs_color=RED, vs_by_element=False)
    assert _colors(_one_ligands_row(sirt3).object_name) == {RED[:3]}
    _eye(_one_ligands_row(sirt3).item_id)
    assert _drawn_ids() == _polymer_res_ids()
    _eye(_one_ligands_row(sirt3).item_id)
    copy = _duplicate(sirt3)
    assert _drawn_ids([_one_ligands_row(copy).object_name]) == set(SIRT3.values())
    bpy.ops.proteinblender.edit_protein_visuals('EXEC_DEFAULT', item_id=sirt3, show_ligands=False)
    assert _groups(sirt3) == []
