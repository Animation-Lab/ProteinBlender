"""Deleting a chain takes what is part of it and nothing else, whichever way it
is deleted: with its trash, or with X in the viewport.

Part of it: its domains, their copies listed among them, its ligands, a symmetry
built on it, its place in puppets. Not part of it: the copies of the chain, which
are rows of their own.

Ground truth: 4HHB has four chains with a heme each, by its PDB records; what is
left is read off the scene's objects, the outliner's rows and what Blender draws.
"""

import bpy
import pytest
from mathutils import Matrix

import helpers as H
from test_ligands import _ligands
from test_ligands_follow_chain import (HEMES, _at, _chain_row, _close, _copy_chain, _piece, _shift,
                                       _symmetry, _wrapper)


@pytest.fixture
def hemoglobin(scene):
    return H.import_local("4hhb.pdb", "4hhb")


def _rows(mid):
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    rows = list(bpy.context.scene.outliner_items)
    return sorted(r.name for r in rows
                  if r.item_type in ("CHAIN", "DOMAIN", "SYMMETRY")
                  and (r.parent_id == mid or any(p.item_id == r.parent_id and p.parent_id == mid
                                                 for p in rows)))


def _trash_chain(mid, row):
    from proteinblender.utils.chain_utils import chain_token_from_item
    assert bpy.ops.molecule.delete_chain(
        'EXEC_DEFAULT', molecule_id=mid, chain_id=chain_token_from_item(row)) == {"FINISHED"}


def _press_x(objects):
    """Delete objects as X does, then what Blender runs once it notices."""
    manager = H.scene_manager_module()
    if bpy.app.timers.is_registered(manager._deferred_molecule_purge):
        bpy.app.timers.unregister(manager._deferred_molecule_purge)
    manager.detect_deleted_molecules(bpy.context.scene, None)
    bpy.ops.object.select_all(action="DESELECT")
    for obj in objects:
        obj.select_set(True)
    bpy.ops.object.delete()
    manager.detect_deleted_molecules(bpy.context.scene, None)
    assert bpy.app.timers.is_registered(manager._deferred_molecule_purge)
    bpy.app.timers.unregister(manager._deferred_molecule_purge)
    manager._deferred_molecule_purge()


def _delete(mid, chain, how):
    """Chain ``chain`` of the protein, by its row or by its objects."""
    if how == "trash":
        _trash_chain(mid, _chain_row(mid, chain))
    else:
        _press_x([d.object for d in _wrapper(mid).domains.values()
                  if str(d.chain_id) == chain and not d.is_copy])


def _place(domain):
    bpy.context.view_layer.update()
    return H.evaluated_atom_positions([domain.object])


WAYS = pytest.mark.parametrize("how", ["trash", "x"])


# ---------------------------------------------------------------------------
# Its copies stay
# ---------------------------------------------------------------------------

@pytest.mark.integration
@WAYS
@pytest.mark.parametrize("split", [False, True])
def test_deleting_a_chain_leaves_its_copies(hemoglobin, how, split, tmp_path):
    mid = hemoglobin
    if split:
        assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    copies = _copy_chain(mid, "A")
    for domain in copies:
        _shift(domain.object)
    ids = {k for k, d in _wrapper(mid).domains.items() if d.is_copy}
    places = {k: _place(_wrapper(mid).domains[k]) for k in ids}
    hemes = _at(mid)
    _delete(mid, "A", how)

    names = ["Chain A 1", "Chain B", "Chain C", "Chain D"]
    names += ["Chain A: 1-80", "Chain A: 81-141"] if split else []
    assert _rows(mid) == sorted(names)
    assert {k for k, d in _wrapper(mid).domains.items() if str(d.chain_id) == "A"} == ids
    for k in ids:
        _close(_place(_wrapper(mid).domains[k]), places[k], k)
    kept = {"ligand: HEM A 142 (2)", HEMES["B"], HEMES["C"], HEMES["D"]}
    assert set(_ligands(mid)) == kept
    for name, points in _at(mid).items():
        _close(points, hemes[name], name)

    # What is left can be copied, and is still there in the saved file.
    row = next(r for r in bpy.context.scene.outliner_items if r.item_id in ids and r.item_type == "CHAIN")
    assert bpy.ops.molecule.copy_chain(molecule_id=mid, chain_id=row.item_id) == {"FINISHED"}
    assert "Chain A 2" in _rows(mid)
    path = str(tmp_path / "left.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    H.scene_manager_module()._deferred_reconstruct_on_load()
    assert {"Chain A 1", "Chain A 2", "Chain B"} <= set(_rows(mid)) and "Chain A" not in _rows(mid)
    for k in ids:
        _close(_place(_wrapper(mid).domains[k]), places[k], k)


@pytest.mark.integration
@WAYS
def test_the_last_chain_leaves_its_copy_and_the_copy_the_protein(scene, how):
    """1UBQ has one chain: its copy is all that is left, then nothing."""
    mid = H.import_local("1ubq.pdb", "1ubq")
    domain, = _copy_chain(mid, "A")
    _delete(mid, "A", how)
    assert mid in H.sm().molecules
    assert _rows(mid) == ["Chain A 1"]
    if how == "trash":
        _trash_chain(mid, next(r for r in bpy.context.scene.outliner_items if r.item_type == "CHAIN"))
    else:
        _press_x([domain.object])
    assert mid not in H.sm().molecules
    assert not [o.name for o in bpy.data.objects]


@pytest.mark.integration
@WAYS
def test_a_copy_made_a_child_of_its_chain_stays_where_it_is(hemoglobin, how):
    """As in files saved while a copied protein's chain copies were."""
    mid = hemoglobin
    copy, = _copy_chain(mid, "A")
    original = _piece(mid, "A")
    _shift(copy.object)
    world = copy.object.matrix_world.copy()
    copy.object.parent = original.object
    copy.object.matrix_world = world
    copy.parent_domain_id = next(k for k, d in _wrapper(mid).domains.items() if d is original)
    place = _place(copy)
    _delete(mid, "A", how)
    left, = (d for d in _wrapper(mid).domains.values() if d.is_copy)
    _close(_place(left), place)
    _shift(_wrapper(mid).object, Matrix.Translation((1, 0, 0)))
    _close(_place(left), place + (1, 0, 0))


# ---------------------------------------------------------------------------
# What is part of it goes
# ---------------------------------------------------------------------------

@pytest.mark.integration
@WAYS
def test_a_chain_takes_its_domains_and_its_ligands(hemoglobin, how):
    mid = hemoglobin
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    before = {o.name for o in bpy.data.objects}
    doomed = {d.object.name for d in _wrapper(mid).domains.values() if str(d.chain_id) == "A"}
    doomed.add(_ligands(mid)[HEMES["A"]].object_name)
    assert len(doomed) == 3
    _delete(mid, "A", how)
    assert _rows(mid) == ["Chain B", "Chain C", "Chain D"]
    assert set(_ligands(mid)) == set(HEMES.values()) - {HEMES["A"]}
    assert {o.name for o in bpy.data.objects} == before - doomed


@pytest.mark.integration
def test_a_chain_takes_the_copy_of_one_of_its_domains(hemoglobin):
    """A copied domain is listed among the domains of its chain."""
    mid = hemoglobin
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    uid = next(k for k, d in _wrapper(mid).domains.items() if d is _piece(mid, "A", 1))
    assert bpy.ops.molecule.copy_domain(domain_id=uid) == {"FINISHED"}
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    row = _chain_row(mid, "A")
    assert len([r for r in bpy.context.scene.outliner_items if r.parent_id == row.item_id]) == 3
    _trash_chain(mid, row)
    assert _rows(mid) == ["Chain B", "Chain C", "Chain D"]
    assert {str(d.chain_id) for d in _wrapper(mid).domains.values()} == {"B", "C", "D"}


@pytest.mark.integration
@WAYS
def test_a_chain_takes_the_symmetry_built_on_it(hemoglobin, how):
    mid = hemoglobin
    before = {o.name for o in bpy.data.objects}
    doomed = {_piece(mid, "A").object.name, _ligands(mid)[HEMES["A"]].object_name}
    _symmetry(_chain_row(mid, "A").item_id)
    assert "Symmetry C3" in _rows(mid)
    _delete(mid, "A", how)
    assert _rows(mid) == ["Chain B", "Chain C", "Chain D"]
    assert {o.name for o in bpy.data.objects} == before - doomed
    from proteinblender.core import assembly
    assert not assembly.is_assembly_built(_wrapper(mid))


@pytest.mark.integration
@WAYS
def test_a_domain_takes_the_symmetry_built_on_it(hemoglobin, how):
    """And nothing of it stays with the ligand its other half takes over."""
    mid = hemoglobin
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    names = {o.name for o in bpy.data.objects}
    piece = _piece(mid, "A", 1)
    uid = next(k for k, d in _wrapper(mid).domains.items() if d is piece)
    doomed = piece.object.name
    _symmetry(uid)
    if how == "trash":
        assert bpy.ops.molecule.delete_domain(
            'EXEC_DEFAULT', molecule_id=mid, domain_id=uid) == {"FINISHED"}
    else:
        _press_x([piece.object])
    assert _rows(mid) == ["Chain A", "Chain A: 81-141", "Chain B", "Chain C", "Chain D"]
    assert {o.name for o in bpy.data.objects} == names - {doomed}


@pytest.mark.integration
@WAYS
def test_half_a_chain_copy_leaves_its_symmetry_to_the_other_half(hemoglobin, how):
    """A copy's row goes by its first domain's id, which is the one deleted."""
    from test_ligands import _placed
    mid = hemoglobin
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    first, second = sorted(_copy_chain(mid, "A"), key=lambda d: d.start)
    uid = next(k for k, d in _wrapper(mid).domains.items() if d is first)
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    _symmetry(uid)
    if how == "trash":
        assert bpy.ops.molecule.delete_domain(
            'EXEC_DEFAULT', molecule_id=mid, domain_id=uid) == {"FINISHED"}
    else:
        _press_x([first.object])
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    rows = {r.item_id: r for r in bpy.context.scene.outliner_items}
    row = next(r for r in rows.values() if r.item_type == "SYMMETRY")
    assert rows[row.parent_id].name == "Chain A 1"
    assert len(_placed(second.object.name)) == 3


@pytest.mark.integration
@WAYS
def test_what_is_left_of_a_symmetry_is_drawn_as_it_was(hemoglobin, how):
    """Split, copied and duplicated since it was built: none of them may lose
    the placements a deleted piece read."""
    from test_ligands import _placed
    mid = hemoglobin
    _symmetry(mid)
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    _copy_chain(mid, "B")
    assert bpy.ops.molecule.duplicate_protein(molecule_id=mid) == {"FINISHED"}
    other = next(m for m in H.sm().molecules if m != mid)
    drawn = {d.object.name: len(_placed(d.object.name))
             for m in (mid, other) for d in _wrapper(m).domains.values()}
    for chain in "AB":
        for d in _wrapper(mid).domains.values():
            if str(d.chain_id) == chain and not d.is_copy:
                del drawn[d.object.name]
        _delete(mid, chain, how)
    assert drawn and {n: len(_placed(n)) for n in drawn} == drawn
    assert 3 in drawn.values()
    clouds = {o.name for o in bpy.data.objects if o.name.startswith(".pb_assembly")}
    assert clouds == _clouds_read()


@pytest.mark.integration
@WAYS
def test_a_symmetry_of_the_whole_protein_outlives_one_chain(hemoglobin, how):
    from test_ligands import _placed
    mid = hemoglobin
    _symmetry(mid)
    _delete(mid, "A", how)
    assert "Symmetry C3" in _rows(mid)
    for chain in "BCD":
        assert len(_placed(_piece(mid, chain).object.name)) == 3
        assert len(_placed(_ligands(mid)[HEMES[chain]].object_name)) == 3
    clouds = {o.name for o in bpy.data.objects if o.name.startswith(".pb_assembly")}
    assert clouds == _clouds_read() != set()


def _clouds_read():
    """The point clouds some node tree still reads."""
    used = set()

    def visit(tree, seen):
        if tree is None or tree.name in seen:
            return
        seen.add(tree.name)
        for node in tree.nodes:
            for socket in node.inputs:
                if socket.type == 'OBJECT' and socket.default_value is not None:
                    used.add(socket.default_value.name)
            if node.type == 'GROUP':
                visit(node.node_tree, seen)

    for obj in bpy.data.objects:
        for modifier in obj.modifiers:
            if modifier.type == 'NODES':
                visit(modifier.node_group, set())
    return {n for n in used if n.startswith(".pb_assembly")}


def _puppet(mid, chains):
    return _puppet_of({_chain_row(mid, c).item_id for c in chains})


def _puppet_of(wanted):
    scene = bpy.context.scene
    for row in scene.outliner_items:
        row.is_selected = row.item_id in wanted
    assert bpy.ops.proteinblender.create_puppet('EXEC_DEFAULT', puppet_name="P") == {"FINISHED"}
    return next(r for r in scene.outliner_items if r.item_type == "PUPPET" and r.controller_object_name)


def _puppets():
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    return [(r.name, sorted(filter(None, r.puppet_memberships.split(","))))
            for r in bpy.context.scene.outliner_items
            if r.item_type == "PUPPET" and r.controller_object_name]


@pytest.mark.integration
@WAYS
@pytest.mark.parametrize("copied", [False, True])
def test_a_chain_leaves_its_puppets(hemoglobin, how, copied):
    """Out of a puppet of two, and with it a puppet of its own."""
    mid = hemoglobin
    if copied:
        _copy_chain(mid, "A")
    b = _chain_row(mid, "B").item_id
    controller = _puppet(mid, "AB").controller_object_name
    _delete(mid, "A", how)
    assert _puppets() == [("P", [b])]
    _delete(mid, "B", how)
    assert _puppets() == []
    assert controller not in bpy.data.objects


@pytest.mark.integration
@WAYS
@pytest.mark.parametrize("what", ["chain", "copy", "domain"])
def test_the_poses_of_a_puppet_left_empty_go(hemoglobin, how, what):
    mid, scene = hemoglobin, bpy.context.scene
    if what == "domain":
        assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
        domain = _piece(mid, "A", 1)
    else:
        domain = _copy_chain(mid, "A")[0] if what == "copy" else _piece(mid, "A")
    uid = next(k for k, d in _wrapper(mid).domains.items() if d is domain)
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    row_id = _chain_row(mid, "A").item_id if what == "chain" else uid
    puppet = _puppet_of({row_id}).item_id
    for name in "PQ":
        pose = scene.pose_library.add()
        pose.name, pose.puppet_ids = name, puppet
        bpy.ops.proteinblender.capture_pose('EXEC_DEFAULT', pose_index=len(scene.pose_library) - 1)
        assert len(pose.transforms)
    if how == "x":
        _press_x([domain.object])
    elif what == "domain":
        assert bpy.ops.molecule.delete_domain(
            'EXEC_DEFAULT', molecule_id=mid, domain_id=uid) == {"FINISHED"}
    else:
        _trash_chain(mid, next(r for r in scene.outliner_items if r.item_id == row_id))
    assert _puppets() == []
    assert not [p.name for p in scene.pose_library]


@pytest.mark.integration
@WAYS
def test_a_domain_leaves_its_puppet_to_the_rest(hemoglobin, how):
    """Out of the puppet's list, not only out of what is shown of it."""
    mid, scene = hemoglobin, bpy.context.scene
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    piece = _piece(mid, "A", 1)
    uid = next(k for k, d in _wrapper(mid).domains.items() if d is piece)
    other = _chain_row(mid, "B").item_id
    _puppet_of({uid, other})
    if how == "trash":
        assert bpy.ops.molecule.delete_domain(
            'EXEC_DEFAULT', molecule_id=mid, domain_id=uid) == {"FINISHED"}
    else:
        _press_x([piece.object])
    assert _puppets() == [("P", [other])]


@pytest.mark.integration
@WAYS
def test_a_chain_deleted_piece_by_piece_leaves_its_puppet(hemoglobin, how):
    """Its copy is no piece of it."""
    mid = hemoglobin
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    _copy_chain(mid, "A")
    b = _chain_row(mid, "B").item_id
    _puppet(mid, "AB")
    for residue in (1, 141):
        piece = _piece(mid, "A", residue)
        uid = next(k for k, d in _wrapper(mid).domains.items() if d is piece)
        if how == "trash":
            assert bpy.ops.molecule.delete_domain(
                'EXEC_DEFAULT', molecule_id=mid, domain_id=uid) == {"FINISHED"}
        else:
            _press_x([piece.object])
        assert uid not in _wrapper(mid).domains
    assert _puppets() == [("P", [b])]
    assert "Chain A 1" in _rows(mid) and "Chain A" not in _rows(mid)


# ---------------------------------------------------------------------------
# X in the viewport
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_x_on_a_domain_deletes_that_domain(hemoglobin):
    mid = hemoglobin
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    _press_x([_piece(mid, "A", 1).object])
    assert _rows(mid) == ["Chain A", "Chain A: 81-141", "Chain B", "Chain C", "Chain D"]
    assert set(_ligands(mid)) == set(HEMES.values())
    # Its atoms went with it: nothing draws them.
    bpy.context.view_layer.update()
    assert len(H.evaluated_atom_positions([_wrapper(mid).object])) == 0


@pytest.mark.integration
@pytest.mark.parametrize("at_once", [True, False])
def test_x_on_a_chain_takes_the_copies_of_its_domains(hemoglobin, at_once):
    """They are listed among its domains. Deleting its domains one after another
    is not deleting the chain: what was not picked stays."""
    mid = hemoglobin
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    uid = next(k for k, d in _wrapper(mid).domains.items() if d is _piece(mid, "A", 1))
    assert bpy.ops.molecule.copy_domain(domain_id=uid) == {"FINISHED"}
    copy, = (k for k, d in _wrapper(mid).domains.items() if d.is_copy)
    pieces = [_piece(mid, "A", residue).object for residue in (1, 141)]
    for picked in [pieces] if at_once else [[piece] for piece in pieces]:
        _press_x(picked)
    left = {"B", "C", "D"} if at_once else {"A", "B", "C", "D"}
    assert {str(d.chain_id) for d in _wrapper(mid).domains.values()} == left
    assert (copy in _wrapper(mid).domains) == (not at_once)
    assert ("Chain A" in _rows(mid)) == (not at_once)


@pytest.mark.integration
def test_x_on_a_copy_deletes_the_copy(hemoglobin):
    mid = hemoglobin
    copy, = _copy_chain(mid, "A")
    _press_x([copy.object])
    assert _rows(mid) == ["Chain A", "Chain B", "Chain C", "Chain D"]
    assert set(_ligands(mid)) == set(HEMES.values())


@pytest.mark.integration
@pytest.mark.parametrize("what", ["protein", "everything", "chains"])
def test_x_on_a_protein_deletes_its_chains(hemoglobin, what):
    """As its trash does, and so does deleting the last of its chains."""
    mid, other = hemoglobin, H.import_local("1ubq.pdb", "1ubq")
    chains = [d.object for d in _wrapper(mid).domains.values()]
    ligands = [bpy.data.objects[r.object_name] for r in _ligands(mid).values()]
    mine = {"protein": [_wrapper(mid).object], "chains": chains,
            "everything": [_wrapper(mid).object, *chains, *ligands]}[what]
    kept = {_wrapper(other).object.name, *(d.object.name for d in _wrapper(other).domains.values())}
    kept |= {o.name for o in bpy.data.objects if o.get("pb_hetero_owner") == other}
    _press_x(mine)
    assert list(H.sm().molecules) == [other]
    assert [r.name for r in bpy.context.scene.outliner_items if r.item_type == "PROTEIN"] == ["1ubq"]
    assert [i.identifier for i in bpy.context.scene.molecule_list_items] == [other]
    assert {o.name for o in bpy.data.objects} == kept


@pytest.mark.integration
def test_x_on_a_strand_deletes_it(scene):
    mid = H.import_local("1ubq.pdb", "1ubq")
    before = {o.name for o in bpy.data.objects}
    assert bpy.ops.proteinblender.build_dna('EXEC_DEFAULT') == {"FINISHED"}
    strand = next(m for m in H.sm().molecules if m != mid)
    _press_x([_wrapper(strand).object])
    assert list(H.sm().molecules) == [mid]
    assert {o.name for o in bpy.data.objects} == before


@pytest.mark.integration
def test_x_on_something_else_deletes_no_chain(hemoglobin):
    mid = hemoglobin
    extra = bpy.data.objects.new("Extra", None)
    bpy.context.scene.collection.objects.link(extra)
    bpy.context.view_layer.update()
    rows = _rows(mid)
    _press_x([extra])
    assert _rows(mid) == rows
    assert len(_ligands(mid)) == 4


@pytest.mark.integration
def test_a_file_saved_with_a_deleted_chain_opens_without_it(hemoglobin, tmp_path):
    """Saved before Blender noticed, as every file was while nothing looked."""
    mid = hemoglobin
    H.select_only(_piece(mid, "A").object)
    bpy.ops.object.delete()
    path = str(tmp_path / "dead.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    H.scene_manager_module()._deferred_reconstruct_on_load()
    assert _rows(mid) == ["Chain B", "Chain C", "Chain D"]
    assert set(_ligands(mid)) == set(HEMES.values()) - {HEMES["A"]}


@pytest.mark.integration
def test_a_file_saved_with_a_deleted_strand_opens_without_it(scene, tmp_path):
    """A strand has no chains of its own to stand for it."""
    mid = H.import_local("1ubq.pdb", "1ubq")
    before = {o.name for o in bpy.data.objects}
    assert bpy.ops.proteinblender.build_dna('EXEC_DEFAULT') == {"FINISHED"}
    strand = next(m for m in H.sm().molecules if m != mid)
    H.select_only(_wrapper(strand).object)
    bpy.ops.object.delete()
    path = str(tmp_path / "strand.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    H.scene_manager_module()._deferred_reconstruct_on_load()
    assert list(H.sm().molecules) == [mid]
    assert {o.name for o in bpy.data.objects} == before


@pytest.mark.integration
def test_the_chains_of_a_file_saved_without_its_protein_stay(hemoglobin, tmp_path):
    """Deleting only a protein's own object used to leave its chains standing.
    What such a file shows is not deleted by opening it, nor by the next
    deletion of something else."""
    mid, other = hemoglobin, H.import_local("1ubq.pdb", "1ubq")
    H.select_only(_wrapper(mid).object)
    bpy.ops.object.delete()
    path = str(tmp_path / "headless.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    H.scene_manager_module()._deferred_reconstruct_on_load()
    assert _rows(mid) == ["Chain A", "Chain B", "Chain C", "Chain D"]
    _press_x([d.object for d in _wrapper(other).domains.values()])
    assert list(H.sm().molecules) == [mid]
    _press_x([_piece(mid, "A").object])
    assert _rows(mid) == ["Chain B", "Chain C", "Chain D"]
    _press_x([_piece(mid, c).object for c in "BCD"])
    assert not H.sm().molecules and not list(bpy.data.objects)


@pytest.mark.integration
def test_a_chain_out_of_sight_is_not_deleted(hemoglobin):
    """Hidden, or in a collection kept out of the view layer."""
    mid = hemoglobin
    a, b = _piece(mid, "A").object, _piece(mid, "B").object
    a.hide_set(True)
    aside = bpy.data.collections.new("Aside")
    bpy.context.scene.collection.children.link(aside)
    for collection in list(b.users_collection):
        collection.objects.unlink(b)
    aside.objects.link(b)
    bpy.context.view_layer.layer_collection.children["Aside"].exclude = True
    _press_x([_piece(mid, "D").object])
    assert _rows(mid) == ["Chain A", "Chain B", "Chain C"]
    assert set(_ligands(mid)) == set(HEMES.values()) - {HEMES["D"]}


@pytest.mark.integration
def test_a_linker_goes_with_a_chain_deleted_in_the_viewport(hemoglobin):
    from test_linkers import _add_linker, _snap
    mid, scene = hemoglobin, bpy.context.scene
    a, b = (_snap(_chain_row(mid, c)) for c in "AB")
    _add_linker(_snap(_puppet(mid, "AB")), a, b)
    assert len(scene.pb2_linkers) == 1
    curves = {o.name for o in bpy.data.objects if o.type == "CURVE"}
    assert curves
    _press_x([_piece(mid, "A").object])
    assert len(scene.pb2_linkers) == 0
    assert not curves & {o.name for o in bpy.data.objects}
