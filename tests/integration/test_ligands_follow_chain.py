"""Each ligand follows its chain: it moves, turns, hides, is copied and is
deleted with it, whatever moves the chain (the mouse, keys, a puppet).

A chain split into domains carries a ligand with the domain the ligand touches
most. Sugars in a chain of their own follow the protein chain they touch. Ions
and water belong to the whole protein.

Ground truth: which chain a ligand is of, and which residues it touches, are
worked out here from the PDB file's text; where it stands is what Blender draws.
"""

import bpy
import numpy as np
import pytest
from mathutils import Matrix

import helpers as H
from test_ligands import (_delete, _drawn, _drawn_ids, _duplicate, _edit, _eye, _groups,
                          _ligands, _object, _placed)

#: 4HHB's ligands by its HETATM records, one per chain.
HEMES = {"A": "ligand: HEM A 142", "B": "ligand: HEM B 148",
         "C": "ligand: HEM C 142", "D": "ligand: HEM D 148"}


def _atoms(path, record):
    """[(res_name, chain, res_id, xyz)] of a PDB file's ATOM or HETATM lines."""
    with open(H.data_path(path)) as handle:
        return [(line[17:20].strip(), line[21], int(line[22:26]),
                 np.array([float(line[k:k + 8]) for k in (30, 38, 46)]))
                for line in handle if line.startswith(record)]


def _touched(path, ligand_chain, residues):
    """(chain, res_id) of every protein atom within 4.5 A of a ligand's."""
    ligand = np.array([a[3] for a in _atoms(path, "HETATM")
                       if a[1] == ligand_chain and a[2] in residues])
    return [(a[1], a[2]) for a in _atoms(path, "ATOM  ")
            if np.linalg.norm(ligand - a[3], axis=1).min() < 4.5]


def _wrapper(mid):
    return H.sm().molecules[mid]


def _piece(mid, chain, residue=None):
    """The (non-copy) domain of ``chain`` that holds ``residue``."""
    return next(d for d in _wrapper(mid).domains.values()
                if str(d.chain_id) == chain and not d.is_copy
                and (residue is None or d.start <= residue <= d.end))


def _chain_row(mid, chain):
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    return next(r for r in bpy.context.scene.outliner_items
                if r.item_type == "CHAIN" and r.parent_id == mid and r.name == f"Chain {chain}")


def _at(mid, names=None):
    """{ligand row name: where its atoms are drawn}."""
    return {name: _drawn([row.object_name])[1] for name, row in _ligands(mid).items()
            if names is None or name in names}


def _moved(points, matrix):
    m = np.array(matrix)
    return points @ m[:3, :3].T + m[:3, 3]


def _close(found, expected, message=""):
    assert len(found) == len(expected) > 0, message
    np.testing.assert_allclose(found, expected, atol=2e-3, err_msg=str(message))


MOVE = Matrix.Translation((2.0, -1.0, 0.5)) @ Matrix.Rotation(0.8, 4, (0.3, 0.5, 1.0))


def _shift(obj, matrix=MOVE):
    bpy.context.view_layer.update()
    obj.matrix_world = matrix @ obj.matrix_world
    bpy.context.view_layer.update()


@pytest.fixture
def hemoglobin(scene):
    return H.import_local("4hhb.pdb", "4hhb")


# ---------------------------------------------------------------------------
# Moving
# ---------------------------------------------------------------------------

@pytest.mark.integration
@pytest.mark.parametrize("chain", "ABCD")
def test_a_moved_chain_takes_its_ligand_and_no_other(hemoglobin, chain):
    before = _at(hemoglobin)
    assert set(before) == set(HEMES.values())
    _shift(_piece(hemoglobin, chain).object)
    for letter, name in HEMES.items():
        expected = _moved(before[name], MOVE) if letter == chain else before[name]
        _close(_at(hemoglobin)[name], expected, name)


@pytest.mark.integration
def test_a_moved_protein_takes_every_ligand_once(hemoglobin):
    before = _at(hemoglobin)
    _shift(_piece(hemoglobin, "A").object)
    _shift(_wrapper(hemoglobin).object)
    for letter, name in HEMES.items():
        expected = _moved(before[name], MOVE @ MOVE if letter == "A" else MOVE)
        _close(_at(hemoglobin)[name], expected, name)


@pytest.mark.integration
def test_ions_and_water_stay_with_the_protein(hemoglobin):
    bpy.ops.proteinblender.edit_protein_visuals(
        'EXEC_DEFAULT', item_id=hemoglobin, show_ions=True, show_water=True)
    names = [r.object_name for r in _groups(hemoglobin) if r.object_name]
    assert len(names) == 2
    before = {n: _drawn([n])[1] for n in names}
    for chain in "ABCD":
        _shift(_piece(hemoglobin, chain).object)
    for n in names:
        _close(_drawn([n])[1], before[n], n)
    _shift(_wrapper(hemoglobin).object)
    for n in names:
        _close(_drawn([n])[1], _moved(before[n], MOVE), n)


@pytest.mark.integration
def test_a_keyed_chain_carries_its_ligand_through_the_frames(hemoglobin):
    scene, chain = bpy.context.scene, _piece(hemoglobin, "B").object
    before = _at(hemoglobin)
    home = chain.location.x
    for frame, x in ((1, 0.0), (21, 4.0)):
        chain.location.x = home + x
        chain.keyframe_insert("location", frame=frame)
    from proteinblender.utils.animation import get_fcurves_from_action
    for curve in get_fcurves_from_action(chain.animation_data.action):
        for key in curve.keyframe_points:
            key.interpolation = 'LINEAR'
    for frame, x in ((1, 0.0), (11, 2.0), (21, 4.0)):
        scene.frame_set(frame)
        _close(_at(hemoglobin)[HEMES["B"]], before[HEMES["B"]] + (x, 0, 0), frame)
        _close(_at(hemoglobin)[HEMES["A"]], before[HEMES["A"]], frame)


@pytest.mark.integration
def test_a_puppet_carries_the_ligands_of_its_chains(hemoglobin):
    """Ticking a chain in the outliner ticks its ligand: both go in the puppet."""
    scene = bpy.context.scene
    wanted = [_chain_row(hemoglobin, c).item_id for c in "AB"]
    for item_id in wanted:
        assert bpy.ops.proteinblender.outliner_select(item_id=item_id) == {"FINISHED"}
    assert bpy.ops.proteinblender.create_puppet('EXEC_DEFAULT', puppet_name="Dimer") == {"FINISHED"}
    puppet = next(r for r in scene.outliner_items
                  if r.item_type == "PUPPET" and r.name == "Dimer" and r.controller_object_name)
    before = _at(hemoglobin)
    _shift(bpy.data.objects[puppet.controller_object_name])
    for letter, name in HEMES.items():
        _close(_at(hemoglobin)[name],
               _moved(before[name], MOVE) if letter in "AB" else before[name], name)


@pytest.mark.integration
def test_a_ligand_moved_by_hand_still_follows(hemoglobin):
    heme = _object(hemoglobin, HEMES["A"])
    heme.location.x += 0.7
    before = _at(hemoglobin)
    _shift(_piece(hemoglobin, "A").object)
    _close(_at(hemoglobin)[HEMES["A"]], _moved(before[HEMES["A"]], MOVE))


@pytest.mark.integration
@pytest.mark.parametrize("hidden", ["ligand", "chain"])
def test_what_is_hidden_follows_too(hemoglobin, hidden):
    before = _at(hemoglobin)
    row = (_ligands(hemoglobin)[HEMES["A"]] if hidden == "ligand"
           else _chain_row(hemoglobin, "A")).item_id
    _eye(row)
    _shift(_piece(hemoglobin, "A").object)
    _eye(row)
    _close(_at(hemoglobin)[HEMES["A"]], _moved(before[HEMES["A"]], MOVE))


@pytest.mark.integration
@pytest.mark.parametrize("reopened", [False, True])
@pytest.mark.parametrize("who", ["chain", "protein"])
def test_a_new_pivot_moves_no_ligand(hemoglobin, tmp_path, who, reopened):
    """The pivot of what a ligand is attached to: the atoms stay where they are,
    the ligand's too, also one that was hidden when the file was opened."""
    from proteinblender.core import domain_space
    mid = hemoglobin
    _shift(_piece(mid, "A").object)
    before = _at(mid)
    _eye(_ligands(mid)[HEMES["A"]].item_id)
    if reopened:
        path = str(tmp_path / "pivot.blend")
        bpy.ops.wm.save_as_mainfile(filepath=path)
        bpy.ops.wm.open_mainfile(filepath=path)
        H.scene_manager_module()._deferred_reconstruct_on_load()
    obj = _piece(mid, "A").object if who == "chain" else _wrapper(mid).object
    assert domain_space.set_pivot_world(obj, (0.4, 0.3, -0.2))
    _eye(_ligands(mid)[HEMES["A"]].item_id)
    for name, points in _at(mid).items():
        _close(points, before[name], name)


# ---------------------------------------------------------------------------
# Whose it is
# ---------------------------------------------------------------------------

@pytest.mark.integration
@pytest.mark.parametrize("fixture", ["1atn.pdb", "1atn.cif.gz"])
def test_sugars_in_a_chain_of_their_own_follow_the_chain_they_touch(scene, fixture):
    """1ATN's NAG-NAG-BMA is chain B, which has no residue of protein; its atoms
    touch chain D, the second of the two with any."""
    assert {c for c, _r in _touched("1atn.pdb", "B", {1, 2, 3})} == {"D"}
    mid = H.import_local(fixture, "1atn")
    actin, dnase = sorted(_wrapper(mid).domains.values(), key=lambda d: -(d.end - d.start))
    before = _at(mid)
    sugars = [n for n in before if "NAG" in n or "BMA" in n]
    assert sugars and "ligand: ATP" in before
    _shift(dnase.object)
    after = _at(mid)
    for name in before:
        _close(after[name], _moved(before[name], MOVE) if name in sugars else before[name], name)
    uid = next(k for k, d in _wrapper(mid).domains.items() if d is dnase)
    assert bpy.ops.molecule.delete_domain(
        'EXEC_DEFAULT', molecule_id=mid, domain_id=uid) == {"FINISHED"}
    assert set(_ligands(mid)) == set(before) - set(sugars) != set()
    assert not [o.name for o in bpy.data.objects if "NAG" in o.name or "BMA" in o.name]


@pytest.mark.integration
def test_the_tooltip_says_whose_it_is(hemoglobin):
    for letter, name in HEMES.items():
        assert f"Moves with Chain {letter}" in _ligands(hemoglobin)[name].tooltip


# ---------------------------------------------------------------------------
# Split chains
# ---------------------------------------------------------------------------

#: A cut of 4HHB's chain A, and the piece that holds most of what its heme touches.
CUTS = [(1, 80), (1, 40)]


def _expected_piece(cut):
    """A residue in the piece of chain A the heme touches most, by the file."""
    residues = [r for c, r in _touched("4hhb.pdb", "A", {142}) if c == "A"]
    first = sum(r <= cut for r in residues)
    assert first != len(residues) - first
    return 1 if first > len(residues) - first else 141


@pytest.mark.integration
@pytest.mark.parametrize("cut", CUTS, ids=["first", "second"])
def test_a_split_chain_carries_its_ligand_with_the_piece_it_touches(hemoglobin, cut):
    mid = hemoglobin
    start = _at(mid)
    _shift(_piece(mid, "A").object)
    assert H.split_domain_from_outliner(mid, "A", *cut) == {"FINISHED"}
    before = _at(mid)
    _close(before[HEMES["A"]], _moved(start[HEMES["A"]], MOVE), "the split moved it")
    holder = _expected_piece(cut[1])
    assert len([d for d in _wrapper(mid).domains.values() if str(d.chain_id) == "A"]) == 2
    _shift(_piece(mid, "A", 142 - holder).object)
    _close(_at(mid)[HEMES["A"]], before[HEMES["A"]], "it went with the other piece")
    _shift(_piece(mid, "A", holder).object)
    _close(_at(mid)[HEMES["A"]], _moved(before[HEMES["A"]], MOVE))


@pytest.mark.integration
def test_both_cuts_are_tried_either_way():
    """The two cuts above put the heme in different pieces."""
    assert {_expected_piece(cut[1]) for cut in CUTS} == {1, 141}


@pytest.mark.integration
def test_a_merged_chain_takes_its_ligand_back(hemoglobin):
    mid = hemoglobin
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    before = _at(mid)
    for row in bpy.context.scene.outliner_items:
        row.is_selected = row.item_type == "DOMAIN" and row.item_id in _wrapper(mid).domains
    assert bpy.ops.proteinblender.merge_domains('EXEC_DEFAULT') == {"FINISHED"}
    _close(_at(mid)[HEMES["A"]], before[HEMES["A"]])
    _shift(_piece(mid, "A").object)
    _close(_at(mid)[HEMES["A"]], _moved(before[HEMES["A"]], MOVE))
    _close(_at(mid)[HEMES["B"]], before[HEMES["B"]])


@pytest.mark.integration
def test_a_moved_cut_hands_the_ligand_over(hemoglobin):
    """The Domain Splitter re-ranges the pieces in place."""
    from proteinblender.core import domain_layout
    mid = hemoglobin
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    before = _at(mid)
    pieces = sorted((d for d in _wrapper(mid).domains.values() if str(d.chain_id) == "A"),
                    key=lambda d: d.start)
    ids = {id(d): k for k, d in _wrapper(mid).domains.items()}
    specs = [domain_layout.DomainSpec("one", 1, 40, ids[id(pieces[0])]),
             domain_layout.DomainSpec("two", 41, 141, ids[id(pieces[1])])]
    result = domain_layout.apply_layout(bpy.context, _wrapper(mid), "A", specs)
    assert not result.errors
    _shift(_piece(mid, "A", 1).object)
    _close(_at(mid)[HEMES["A"]], before[HEMES["A"]])
    _shift(_piece(mid, "A", 141).object)
    _close(_at(mid)[HEMES["A"]], _moved(before[HEMES["A"]], MOVE))


# ---------------------------------------------------------------------------
# Deleting and hiding
# ---------------------------------------------------------------------------

def _delete_chain(mid, chain):
    row = _chain_row(mid, chain)
    assert bpy.ops.molecule.delete_chain(
        'EXEC_DEFAULT', molecule_id=mid,
        chain_id=row.item_id.split("_chain_")[-1]) == {"FINISHED"}


@pytest.mark.integration
def test_a_deleted_chain_takes_its_ligand(hemoglobin):
    before, objects = _at(hemoglobin), {n: r.object_name for n, r in _ligands(hemoglobin).items()}
    _delete_chain(hemoglobin, "C")
    assert set(_ligands(hemoglobin)) == set(HEMES.values()) - {HEMES["C"]}
    assert objects[HEMES["C"]] not in bpy.data.objects
    for name, points in _at(hemoglobin).items():
        _close(points, before[name], name)


@pytest.mark.integration
def test_a_ligand_outlives_one_piece_of_its_chain_but_not_the_last(hemoglobin):
    mid = hemoglobin
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    before = _at(mid)
    holder = _expected_piece(80)
    for residue, left in ((holder, True), (142 - holder, False)):
        domain = _piece(mid, "A", residue)
        uid = next(k for k, d in _wrapper(mid).domains.items() if d is domain)
        assert bpy.ops.molecule.delete_domain(
            'EXEC_DEFAULT', molecule_id=mid, domain_id=uid) == {"FINISHED"}
        assert (HEMES["A"] in _ligands(mid)) is left
        if left:
            _close(_at(mid)[HEMES["A"]], before[HEMES["A"]])
            _shift(_piece(mid, "A").object)
            _close(_at(mid)[HEMES["A"]], _moved(before[HEMES["A"]], MOVE))
    assert len(_ligands(mid)) == 3


@pytest.mark.integration
def test_a_split_chain_deleted_as_a_whole_takes_its_ligand(hemoglobin):
    assert H.split_domain_from_outliner(hemoglobin, "A", 1, 80) == {"FINISHED"}
    heme = _object(hemoglobin, HEMES["A"]).name
    _delete_chain(hemoglobin, "A")
    assert set(_ligands(hemoglobin)) == set(HEMES.values()) - {HEMES["A"]}
    assert heme not in bpy.data.objects


@pytest.mark.integration
def test_a_chain_deleted_in_the_viewport_takes_its_ligand(hemoglobin):
    manager, scene = H.scene_manager_module(), bpy.context.scene
    before = _at(hemoglobin)
    if bpy.app.timers.is_registered(manager._deferred_molecule_purge):
        bpy.app.timers.unregister(manager._deferred_molecule_purge)
    H.select_only(_piece(hemoglobin, "D").object)
    manager.detect_deleted_molecules(scene, None)
    assert not bpy.app.timers.is_registered(manager._deferred_molecule_purge)
    bpy.ops.object.delete()
    manager.detect_deleted_molecules(scene, None)
    assert bpy.app.timers.is_registered(manager._deferred_molecule_purge)
    bpy.app.timers.unregister(manager._deferred_molecule_purge)
    manager._deferred_molecule_purge()
    assert set(_ligands(hemoglobin)) == set(HEMES.values()) - {HEMES["D"]}
    for name, points in _at(hemoglobin).items():
        _close(points, before[name], name)


@pytest.mark.integration
def test_a_piece_deleted_in_the_viewport_leaves_its_ligand_to_the_other(hemoglobin):
    mid = hemoglobin
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    _shift(_piece(mid, "A", _expected_piece(80)).object)
    before = _at(mid)
    H.select_only(_piece(mid, "A", _expected_piece(80)).object)
    bpy.ops.object.delete()
    H.scene_manager_module().purge_orphaned_molecules()
    _close(_at(mid)[HEMES["A"]], before[HEMES["A"]])
    _shift(_piece(mid, "A", 142 - _expected_piece(80)).object)
    _close(_at(mid)[HEMES["A"]], _moved(before[HEMES["A"]], MOVE))


@pytest.mark.integration
def test_a_chains_eye_hides_and_shows_its_ligand(hemoglobin):
    def shown():
        return {n for n, r in _ligands(hemoglobin).items() if _drawn_ids([r.object_name])}
    row = _chain_row(hemoglobin, "B").item_id
    _eye(row)
    assert shown() == set(HEMES.values()) - {HEMES["B"]}
    _eye(row)
    assert shown() == set(HEMES.values())


# ---------------------------------------------------------------------------
# Copies
# ---------------------------------------------------------------------------

def _copy_chain(mid, chain):
    before = set(_wrapper(mid).domains)
    row = _chain_row(mid, chain)
    assert bpy.ops.molecule.copy_chain(
        molecule_id=mid, chain_id=row.item_id.split("_chain_")[-1]) == {"FINISHED"}
    return [_wrapper(mid).domains[k] for k in set(_wrapper(mid).domains) - before]


@pytest.mark.integration
def test_a_copied_chain_brings_its_ligand(hemoglobin):
    mid = hemoglobin
    _edit(_ligands(mid)[HEMES["A"]].item_id, vs_color=(1.0, 0.0, 0.0, 1.0), vs_by_element=False)
    _shift(_piece(mid, "A").object)
    domain, = _copy_chain(mid, "A")
    new, = set(_ligands(mid)) - set(HEMES.values())
    assert new == "ligand: HEM A 142 (2)"
    rows = list(_ligands(mid).values())
    assert len({r.item_id for r in rows}) == len({r.object_name for r in rows}) == 5
    before = _at(mid)
    offset = (np.array(domain.object.matrix_world) @ np.linalg.inv(
        np.array(_piece(mid, "A").object.matrix_world)))
    _close(before[new], _moved(before[HEMES["A"]], offset), "not where its chain is")
    from test_ligands import _colors
    assert _colors(_object(mid, new).name) == {(1.0, 0.0, 0.0)}

    _shift(domain.object)
    _close(_at(mid)[new], _moved(before[new], MOVE))
    _close(_at(mid)[HEMES["A"]], before[HEMES["A"]])
    # Each is its own: hidden, renamed, deleted alone.
    _eye(_ligands(mid)[new].item_id)
    assert _drawn_ids([_object(mid, HEMES["A"]).name]) == {142}
    _eye(_ligands(mid)[new].item_id)
    copy_row = next(r for r in bpy.context.scene.outliner_items
                    if r.item_type == "CHAIN" and r.item_id in _wrapper(mid).domains)
    _eye(copy_row.item_id)
    assert not domain.object.visible_get()
    assert _drawn_ids([_object(mid, new).name]) == set()
    assert _drawn_ids([_object(mid, HEMES["A"]).name]) == {142}
    _eye(copy_row.item_id)
    _delete(_ligands(mid)[HEMES["A"]].item_id)
    assert _drawn_ids([_object(mid, new).name]) == {142}


@pytest.mark.integration
def test_a_deleted_copy_takes_its_own_ligand(hemoglobin):
    mid = hemoglobin
    domain, = _copy_chain(mid, "A")
    uid = next(k for k, d in _wrapper(mid).domains.items() if d is domain)
    assert bpy.ops.molecule.delete_chain(
        'EXEC_DEFAULT', molecule_id=mid, chain_id=uid) == {"FINISHED"}
    assert set(_ligands(mid)) == set(HEMES.values())
    assert len([o for o in bpy.data.objects if "pb_ligand" in o]) == 4
    # Deleting the chain leaves its copy, with the copy's own.
    _copy_chain(mid, "A")
    copied, = set(_ligands(mid)) - set(HEMES.values())
    _delete_chain(mid, "A")
    assert set(_ligands(mid)) == set(HEMES.values()) - {HEMES["A"]} | {copied}


@pytest.mark.integration
def test_a_copied_split_chain_brings_its_ligand_once(hemoglobin):
    mid = hemoglobin
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    copies = _copy_chain(mid, "A")
    assert len(copies) == 2
    new, = set(_ligands(mid)) - set(HEMES.values())
    before, holder = _at(mid)[new], _expected_piece(80)
    _shift(next(d for d in copies if d.start <= holder <= d.end).object)
    _close(_at(mid)[new], _moved(before, MOVE))


@pytest.mark.integration
def test_a_copied_protein_has_its_ligands_on_its_own_chains(hemoglobin):
    mid = hemoglobin
    _shift(_piece(mid, "A").object)
    _object(mid, HEMES["B"]).location.y += 0.6
    domain, = _copy_chain(mid, "C")
    _shift(domain.object, Matrix.Translation((0, 3, 1)))
    copy = _duplicate(mid)
    assert set(_ligands(copy)) == set(_ligands(mid)) == {*HEMES.values(), "ligand: HEM C 142 (2)"}
    apart = np.array(_wrapper(copy).object.matrix_world) @ np.linalg.inv(
        np.array(_wrapper(mid).object.matrix_world))
    start = _at(mid)
    for name, points in _at(copy).items():
        _close(points, _moved(start[name], apart), name)
    before = _at(copy)
    _shift(_piece(copy, "A").object)
    for name, points in _at(copy).items():
        _close(points, _moved(before[name], MOVE) if name == HEMES["A"] else before[name], name)
    for name, points in _at(mid).items():
        _close(points, start[name], name)


# ---------------------------------------------------------------------------
# Assemblies
# ---------------------------------------------------------------------------

def _symmetry(target):
    scene = bpy.context.scene
    scene.pb_symmetry_kind, scene.pb_symmetry_order = "C", 3
    assert bpy.ops.molecule.symmetry_dialog(target_id=target, source="GENERATED") == {"FINISHED"}


def _centers(mid, names=None):
    return {n: p.mean(axis=0) for n, p in _at(mid, names).items()}


@pytest.mark.integration
@pytest.mark.parametrize("moved", [False, True])
def test_a_symmetry_of_one_chain_copies_its_ligand_alone(hemoglobin, moved):
    """C3 of chain A, then realized: three of its heme, one of each other, each
    copy's following the copy of the chain. With the heme moved in between,
    they stand where they were drawn."""
    mid = hemoglobin
    _symmetry(_chain_row(mid, "A").item_id)
    if moved:
        _shift(_object(mid, HEMES["A"]), Matrix.Translation((0.5, 0.2, 0)))
    drawn = {n: _placed(_object(mid, n).name) for n in HEMES.values()}
    assert {n: len(p) for n, p in drawn.items()} == {
        HEMES["A"]: 3, HEMES["B"]: 1, HEMES["C"]: 1, HEMES["D"]: 1}

    count = _hemes_drawn()
    assert bpy.ops.molecule.realize_copies('EXEC_DEFAULT', molecule_id=mid) == {"FINISHED"}
    assert _hemes_drawn() == count
    made = [d for d in _wrapper(mid).domains.values() if d.is_copy]
    assert len(made) == 2
    assert set(_ligands(mid)) == {*HEMES.values(), "ligand: HEM A 142 (2)", "ligand: HEM A 142 (3)"}
    mine = [n for n in _ligands(mid) if n.startswith(HEMES["A"])]
    assert len(mine) == 3
    found = _everywhere([_object(mid, n).name for n in mine])
    np.testing.assert_allclose(
        found, np.array(sorted(tuple(np.round(p, 3)) for p in drawn[HEMES["A"]])), atol=5e-3)

    before = _at(mid)
    _shift(made[0].object)
    moved = {n for n, p in _at(mid).items() if np.abs(p - before[n]).max() > 0.01}
    assert len(moved) == 1 and moved <= set(mine) - {HEMES["A"]}
    name, = moved
    _close(_at(mid)[name], _moved(before[name], MOVE))


@pytest.mark.integration
def test_unticked_ligands_stay_off_in_realized_chains_until_ticked(hemoglobin):
    mid = hemoglobin
    _symmetry(_chain_row(mid, "A").item_id)
    bpy.ops.proteinblender.edit_protein_visuals('EXEC_DEFAULT', item_id=mid, show_ligands=False)
    assert bpy.ops.molecule.realize_copies('EXEC_DEFAULT', molecule_id=mid) == {"FINISHED"}
    assert _groups(mid) == []
    made = [d for d in _wrapper(mid).domains.values() if d.is_copy]
    for domain in made:
        _shift(domain.object)
    bpy.ops.proteinblender.edit_protein_visuals('EXEC_DEFAULT', item_id=mid, show_ligands=True)
    assert len(_ligands(mid)) == 6
    assert all(_drawn_ids([r.object_name]) in ({142}, {148}) for r in _ligands(mid).values())


def _hemes_drawn():
    """How many vertices of 4HHB's hemes are drawn, whatever draws them."""
    return int(np.isin(_drawn()[0], (142, 148)).sum())


def _everywhere(names):
    """Every center drawn by any of these objects, in one order."""
    return np.array(sorted(tuple(np.round(p, 3)) for n in names for p in _placed(n)))


@pytest.mark.integration
@pytest.mark.parametrize("moved", ["nothing", "chain", "ligand"])
def test_realized_proteins_have_their_ligands_where_they_were_drawn(hemoglobin, moved):
    """C3 of all of 4HHB, realized: each copy's ligands stand where the
    assembly drew them, and follow the copy's own chains."""
    mid = hemoglobin
    if moved == "chain":
        _shift(_piece(mid, "A").object, Matrix.Translation((0.5, 0.2, 0)))
    _symmetry(mid)
    if moved == "ligand":
        _shift(_object(mid, HEMES["C"]), Matrix.Translation((0.5, 0.2, 0)))
    names = {n: _object(mid, n).name for n in HEMES.values()}
    drawn, count = {n: _everywhere([o]) for n, o in names.items()}, _hemes_drawn()
    assert all(len(p) == 3 for p in drawn.values())
    before = set(H.sm().molecules)
    assert bpy.ops.molecule.realize_copies('EXEC_DEFAULT', molecule_id=mid) == {"FINISHED"}
    proteins = [mid, *sorted(set(H.sm().molecules) - before)]
    # A chain off its place is no longer turned with the rest, so each chain is
    # realized as chains.
    assert len(proteins) == (1 if moved == "chain" else 3)
    assert _hemes_drawn() == count
    for name, places in drawn.items():
        found = _everywhere([r.object_name for m in proteins for n, r in _ligands(m).items()
                             if n.startswith(name)])
        np.testing.assert_allclose(found, places, atol=5e-3, err_msg=name)
    last = proteins[-1]
    start = _at(last)
    domain = [d for d in _wrapper(last).domains.values() if str(d.chain_id) == "B"][-1]
    assert domain.is_copy is (moved == "chain")
    _shift(domain.object)
    after = _at(last)
    gone = [n for n, points in after.items() if np.abs(points - start[n]).max() > 1e-2]
    assert len(gone) == 1 and gone[0].startswith(HEMES["B"])
    _close(after[gone[0]], _moved(start[gone[0]], MOVE))


@pytest.mark.integration
def test_a_hidden_subunit_takes_the_sugars_attached_to_it(scene):
    from proteinblender.core import subunit_colors
    mid = H.import_local("1atn.pdb", "1atn")
    _symmetry(mid)
    sugars, atp = (_object(mid, n).name for n in ("ligand: NAG-NAG-BMA", "ligand: ATP"))
    places = _placed(sugars)
    assert len(places) == len(_placed(atp)) == 3
    assert subunit_colors.set_hidden(_wrapper(mid), ["1:D"], True) == 1
    left = _placed(sugars)
    assert len(left) == 2 and len(_placed(atp)) == 3
    assert all(np.linalg.norm(places - p, axis=1).min() < 1e-3 for p in left)

    before = set(H.sm().molecules)
    assert bpy.ops.molecule.realize_copies('EXEC_DEFAULT', molecule_id=mid) == {"FINISHED"}
    drawn = {m: {n: len(_placed(r.object_name)) for n, r in _ligands(m).items()}
             for m in [mid, *(set(H.sm().molecules) - before)]}
    assert sorted(d["ligand: NAG-NAG-BMA"] for d in drawn.values()) == [0, 1, 1]
    assert [d["ligand: ATP"] for d in drawn.values()] == [1, 1, 1]


@pytest.mark.integration
def test_an_assembly_copies_a_ligand_where_its_moved_chain_is(hemoglobin):
    """The whole protein's copies: in each, the heme is as far from its chain as
    in the original, the chain having been moved beforehand."""
    mid = hemoglobin
    chain = _piece(mid, "A").object
    _shift(chain, Matrix.Translation((0.6, 0.3, -0.1)))
    _symmetry(mid)
    hemes, chains = _placed(_object(mid, HEMES["A"]).name), _placed(chain.name)
    assert len(hemes) == len(chains) == 3
    apart = [np.linalg.norm(chains - h, axis=1).min() for h in hemes]
    np.testing.assert_allclose(apart, np.mean(apart), rtol=2e-2)


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

@pytest.mark.integration
@pytest.mark.parametrize("attached", [True, False], ids=["attached", "to_the_protein"])
def test_a_reopened_files_ligands_follow_their_chains(hemoglobin, tmp_path, attached):
    """Also one saved with its ligands attached to the protein: they are handed
    to their chains where they stand."""
    mid = hemoglobin
    if not attached:
        for row in _ligands(mid).values():
            obj = bpy.data.objects[row.object_name]
            obj.parent = _wrapper(mid).object
            obj.matrix_parent_inverse = _wrapper(mid).object.matrix_world.inverted()
            for key in list(obj.keys()):
                if key == "pb_ligand_home":
                    del obj[key]
    start = _at(mid)
    path = str(tmp_path / "follow.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    H.scene_manager_module()._deferred_reconstruct_on_load()
    for name, points in _at(mid).items():
        _close(points, start[name], name)
    _shift(_piece(mid, "A").object)
    for name, points in _at(mid).items():
        _close(points, _moved(start[name], MOVE) if name == HEMES["A"] else start[name], name)


@pytest.mark.integration
def test_a_ligand_copied_in_the_viewport_is_listed_on_its_own(hemoglobin):
    """Shift+D: both have a row, and each row's controls reach its own object."""
    heme = _object(hemoglobin, HEMES["A"])
    H.select_only(heme)
    bpy.ops.object.duplicate()
    chain = _chain_row(hemoglobin, "A").item_id     # rebuilds the outliner
    rows = list(_ligands(hemoglobin).values())
    assert len(rows) == 5
    assert len({r.item_id for r in rows}) == len({r.name for r in rows}) == 5
    assert len({r.object_name for r in rows}) == 5
    twins = [r for r in rows if r.name.startswith(HEMES["A"])]
    assert [r.name for r in bpy.context.scene.outliner_items
            if r.item_type == "HETERO" and r.parent_id == chain] == [r.name for r in twins]
    _delete(twins[1].item_id)
    assert heme.name in bpy.data.objects or twins[0].object_name in bpy.data.objects
    assert set(_ligands(hemoglobin)) == set(HEMES.values())
