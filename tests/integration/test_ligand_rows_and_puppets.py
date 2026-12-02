"""Each ligand is listed under its chain, ticking a row ticks what is under it,
and a puppet holds what is ticked.

A ligand ticked on its own goes into a puppet on its own. A chain put in a
puppet with one of its ligands unticked leaves that ligand where it is when the
puppet moves; the ligand goes back to its chain when the chain leaves the
puppet. Ions and water go in whole. A hidden row cannot be selected in the
viewport, so its tick is the outliner's: it follows its parent's.

Ground truth: which chain each heme of 4HHB is in, by the file's HETATM records
(HEMES); which piece of a split chain a heme touches most, by the file's
coordinates; where everything stands, by what Blender draws.
"""

import bpy
import numpy as np
import pytest
from mathutils import Matrix

import helpers as H
from test_ligands import _drawn, _eye, _groups, _ligands
from test_ligands_follow_chain import (CUTS, HEMES, MOVE, _at, _chain_row, _close, _copy_chain,
                                       _expected_piece, _moved, _piece, _shift, _wrapper)


@pytest.fixture
def hemoglobin(scene):
    return H.import_local("4hhb.pdb", "4hhb")


def _rows():
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    return list(bpy.context.scene.outliner_items)


def _row(item_id):
    return next(r for r in bpy.context.scene.outliner_items if r.item_id == item_id)


def _under(row_id):
    """Names of the rows listed directly under a row, in order, not counting puppets'."""
    return [r.name for r in _rows() if r.parent_id == row_id and "_ref_" not in r.item_id]


def _refs_under(row_id):
    """Names of the puppet rows listed directly under a puppet's row, in order."""
    return [r.name for r in bpy.context.scene.outliner_items if r.parent_id == row_id]


def _tick(item_id):
    assert bpy.ops.proteinblender.outliner_select(item_id=item_id) == {"FINISHED"}


def _ticked():
    return {r.name for r in bpy.context.scene.outliner_items
            if r.is_selected and "_ref_" not in r.item_id and r.item_type != "PUPPET"}


def _viewport_changed():
    """What the selection poll does once the viewport's selection changed."""
    from proteinblender.handlers.selection_sync import update_outliner_from_blender_selection
    update_outliner_from_blender_selection()


def _clear_ticks():
    bpy.ops.object.select_all(action="DESELECT")
    _viewport_changed()
    for row in bpy.context.scene.outliner_items:
        row.is_selected = False


def _heme(mid, chain):
    return _ligands(mid)[HEMES[chain]]


def _heme_object(mid, chain):
    return bpy.data.objects[_heme(mid, chain).object_name]


def _make_puppet(name="P"):
    """A puppet of what is ticked, by the Puppet Maker's button."""
    assert bpy.ops.proteinblender.create_puppet('EXEC_DEFAULT', puppet_name=name) == {"FINISHED"}
    return _puppet(name)


def _puppet(name):
    return next(r for r in _rows() if r.item_type == "PUPPET" and r.name == name)


def _members(name):
    by_id = {r.item_id: r.name for r in _rows()}
    return {by_id.get(m, m) for m in _puppet(name).puppet_memberships.split(",") if m}


def _controller(name):
    return bpy.data.objects[_puppet(name).controller_object_name]


def _chain_points(mid, chain):
    bpy.context.view_layer.update()
    return H.evaluated_atom_positions([_piece(mid, chain).object])


def _delete_puppet(name):
    assert bpy.ops.proteinblender.delete_puppet(
        'EXEC_DEFAULT', puppet_id=_puppet(name).item_id) == {"FINISHED"}


def _moves_with(mid, mover, moved, still=()):
    """Shift ``mover``; the hemes of ``moved`` go with it, those of ``still`` stay."""
    before = _at(mid)
    _shift(mover)
    after = _at(mid)
    for chain in moved:
        _close(after[HEMES[chain]], _moved(before[HEMES[chain]], MOVE), f"heme {chain}")
    for chain in still:
        _close(after[HEMES[chain]], before[HEMES[chain]], f"heme {chain}")


# ---------------------------------------------------------------------------
# Listed under its chain
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_each_heme_is_listed_under_its_chain(hemoglobin):
    mid = hemoglobin
    rows = _rows()
    for chain, heme in HEMES.items():
        chain_row = _chain_row(mid, chain)
        assert [n for n in _under(chain_row.item_id) if n.startswith("ligand:")] == [heme]
        rows = list(bpy.context.scene.outliner_items)
        at = next(i for i, r in enumerate(rows) if r.item_id == chain_row.item_id)
        heme_row = rows[at + 1]
        assert heme_row.name == heme
        assert heme_row.indent_level == chain_row.indent_level + 1
    # No row under the protein stands for them all (ions and water are off).
    assert _groups(mid) == []


@pytest.mark.integration
@pytest.mark.parametrize("cut", CUTS, ids=["first", "second"])
def test_a_split_chain_lists_its_heme_under_the_piece_it_touches(hemoglobin, cut):
    mid = hemoglobin
    assert H.split_domain_from_outliner(mid, "A", *cut) == {"FINISHED"}
    holder = _expected_piece(cut[1])
    rows = _rows()
    chain = _chain_row(mid, "A")
    pieces = [r for r in rows if r.parent_id == chain.item_id and r.item_type == "DOMAIN"]
    assert len(pieces) == 2
    for piece in pieces:
        hemes = _under(piece.item_id)
        assert hemes == ([HEMES["A"]] if piece.domain_start <= holder <= piece.domain_end else [])
    assert not [n for n in _under(chain.item_id) if n.startswith("ligand:")]


def _listed():
    """(row id, its parent's id) of each row, as the outliner lists them now,
    without building the list again."""
    return [(r.item_id, r.parent_id) for r in bpy.context.scene.outliner_items]


def _recut(mid, how):
    """Cut chain A as a user does, and leave the list as that edit left it."""
    from proteinblender.core import domain_layout
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    pieces = sorted((d for d in _wrapper(mid).domains.values() if str(d.chain_id) == "A"),
                    key=lambda d: d.start)
    if how == "merge":
        for row in bpy.context.scene.outliner_items:
            row.is_selected = row.item_type == "DOMAIN" and row.item_id in _wrapper(mid).domains
        assert bpy.ops.proteinblender.merge_domains('EXEC_DEFAULT') == {"FINISHED"}
    elif how == "move the cut":
        ids = {id(d): k for k, d in _wrapper(mid).domains.items()}
        specs = [domain_layout.DomainSpec("one", 1, 40, ids[id(pieces[0])]),
                 domain_layout.DomainSpec("two", 41, 141, ids[id(pieces[1])])]
        assert not domain_layout.apply_layout(bpy.context, _wrapper(mid), "A", specs).errors


@pytest.mark.integration
@pytest.mark.parametrize("how, cut", [("split", 80), ("merge", None), ("move the cut", 40)])
def test_a_heme_is_listed_where_it_went_as_soon_as_its_chain_is_cut(hemoglobin, how, cut):
    """An edit that cuts a chain lists its pieces, then hands each the ligands
    it touches most: the list it leaves must show the heme there, not under
    the protein or a piece it left, before anything lists the rows again."""
    mid = hemoglobin
    _rows()
    _recut(mid, how)
    listed = _listed()
    rows = {r.item_id: r for r in bpy.context.scene.outliner_items}
    heme, = (r for r in rows.values() if r.name == HEMES["A"] and not r.reference_target_id)
    holder = rows.get(heme.parent_id)
    assert holder is not None, heme.parent_id
    if cut is None:
        assert (holder.item_type, holder.name) == ("CHAIN", "Chain A")
    else:
        residue = _expected_piece(cut)
        assert holder.item_type == "DOMAIN", holder.name
        assert rows[holder.parent_id].name == "Chain A", holder.name
        assert holder.domain_start <= residue <= holder.domain_end, (holder.name, residue)
    assert _listed() == listed
    _rows()
    assert _listed() == listed, "listing the rows again moved some"


@pytest.mark.integration
def test_a_copy_of_a_chain_lists_its_own_heme(hemoglobin):
    mid = hemoglobin
    _copy_chain(mid, "A")
    copy = next(r for r in _rows() if r.item_type == "CHAIN" and r.name == "Chain A 1")
    assert _under(copy.item_id) == [f"{HEMES['A']} (2)"]
    assert _under(_chain_row(mid, "A").item_id) == [HEMES["A"]]


@pytest.mark.integration
def test_ions_and_water_stay_under_the_protein(hemoglobin):
    bpy.ops.proteinblender.edit_protein_visuals(
        'EXEC_DEFAULT', item_id=hemoglobin, show_ions=True, show_water=True)
    _rows()
    assert sorted(r.name.split(" (")[0] for r in _groups(hemoglobin)) == ["Ions", "Water"]


# ---------------------------------------------------------------------------
# Ticking a row ticks what is under it
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_ticking_a_chain_ticks_its_heme(hemoglobin):
    mid = hemoglobin
    _rows()
    _tick(_chain_row(mid, "B").item_id)
    assert _ticked() == {"Chain B", HEMES["B"]}
    assert ({o.name for o in bpy.context.selected_objects}
            == {_piece(mid, "B").object.name, _heme(mid, "B").object_name})
    _tick(_heme(mid, "B").item_id)
    assert _ticked() == {"Chain B"}
    assert [o.name for o in bpy.context.selected_objects] == [_piece(mid, "B").object.name]
    _tick(_heme(mid, "B").item_id)
    _tick(_chain_row(mid, "B").item_id)
    assert _ticked() == set() and not bpy.context.selected_objects


@pytest.mark.integration
def test_ticking_a_split_chain_ticks_its_pieces_and_its_heme(hemoglobin):
    mid = hemoglobin
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    _rows()
    _clear_ticks()
    chain = _chain_row(mid, "A")
    _tick(chain.item_id)
    pieces = {r.name for r in bpy.context.scene.outliner_items
              if r.parent_id == chain.item_id and r.item_type == "DOMAIN"}
    assert _ticked() == {"Chain A", HEMES["A"], *pieces}
    assert ({o.name for o in bpy.context.selected_objects}
            == {d.object.name for d in _wrapper(mid).domains.values() if str(d.chain_id) == "A"}
            | {_heme(mid, "A").object_name})
    _tick(chain.item_id)
    assert _ticked() == set() and not bpy.context.selected_objects


@pytest.mark.integration
def test_ticking_a_split_chains_copy_ticks_its_pieces_and_its_heme(hemoglobin):
    """The copy's row and its first piece's row have one id between them."""
    mid = hemoglobin
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    _copy_chain(mid, "A")
    _rows()
    _clear_ticks()
    copy = next(r for r in bpy.context.scene.outliner_items
                if r.item_type == "CHAIN" and r.name == "Chain A 1")
    copy_id = copy.item_id
    pieces = {r.name for r in bpy.context.scene.outliner_items
              if r.item_type == "DOMAIN" and r.parent_id == copy_id}
    assert len(pieces) == 2
    _tick(copy_id)
    assert _ticked() == {"Chain A 1", f"{HEMES['A']} (2)", *pieces}
    _tick(copy_id)
    assert _ticked() == set() and not bpy.context.selected_objects


@pytest.mark.integration
def test_ticking_a_piece_ticks_its_heme(hemoglobin):
    mid = hemoglobin
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    holder = _expected_piece(80)
    _rows()
    _clear_ticks()
    piece = next(r for r in bpy.context.scene.outliner_items if r.item_type == "DOMAIN"
                 and r.parent_id == _chain_row(mid, "A").item_id
                 and r.domain_start <= holder <= r.domain_end)
    _tick(piece.item_id)
    assert _ticked() == {piece.name, HEMES["A"]}


@pytest.mark.integration
def test_ticking_the_protein_ticks_its_ions_and_water(hemoglobin):
    bpy.ops.proteinblender.edit_protein_visuals(
        'EXEC_DEFAULT', item_id=hemoglobin, show_ions=True, show_water=True)
    _rows()
    _clear_ticks()
    _tick(hemoglobin)
    groups = {r.name for r in _groups(hemoglobin)}
    assert groups <= _ticked()
    assert {*(f"Chain {c}" for c in "ABCD"), *HEMES.values()} <= _ticked()


# ---------------------------------------------------------------------------
# Hidden rows are ticked and unticked with their parent
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_a_hidden_heme_is_ticked_and_unticked_with_its_chain(hemoglobin):
    mid = hemoglobin
    _rows()
    _eye(_heme(mid, "B").item_id)
    _tick(_chain_row(mid, "B").item_id)
    assert _ticked() == {"Chain B", HEMES["B"]}
    _viewport_changed()
    assert _ticked() == {"Chain B", HEMES["B"]}, "the viewport cannot select it; it keeps its tick"
    bpy.ops.object.select_all(action="DESELECT")
    _viewport_changed()
    assert _ticked() == set(), "its chain was unticked in the viewport"
    H.select_only(_piece(mid, "B").object)
    _viewport_changed()
    assert _ticked() == {"Chain B", HEMES["B"]}, "and ticked there again"


@pytest.mark.integration
def test_a_hidden_heme_unticked_by_hand_stays_unticked(hemoglobin):
    mid = hemoglobin
    _rows()
    _tick(_chain_row(mid, "B").item_id)
    _eye(_heme(mid, "B").item_id)
    _viewport_changed()
    assert _ticked() == {"Chain B", HEMES["B"]}, "hiding it kept its tick"
    _tick(_heme(mid, "B").item_id)
    _viewport_changed()
    assert _ticked() == {"Chain B"}


@pytest.mark.integration
def test_a_ticked_heme_shown_again_is_still_ticked(hemoglobin):
    mid = hemoglobin
    _rows()
    _eye(_heme(mid, "B").item_id)
    _tick(_chain_row(mid, "B").item_id)
    _eye(_heme(mid, "B").item_id)
    _viewport_changed()
    assert _ticked() == {"Chain B", HEMES["B"]}
    assert _heme_object(mid, "B").select_get()


@pytest.mark.integration
def test_a_hidden_heme_goes_into_its_chains_puppet(hemoglobin):
    mid = hemoglobin
    _rows()
    _eye(_heme(mid, "B").item_id)
    _tick(_chain_row(mid, "B").item_id)
    _viewport_changed()
    _make_puppet()
    assert _members("P") == {"Chain B", HEMES["B"]}
    _eye(_heme(mid, "B").item_id)
    _moves_with(mid, _controller("P"), "B", "ACD")


# ---------------------------------------------------------------------------
# A puppet holds what is ticked
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_a_puppet_of_ticked_chains_carries_their_hemes(hemoglobin):
    mid = hemoglobin
    _rows()
    for chain in "AB":
        _tick(_chain_row(mid, chain).item_id)
    _make_puppet()
    assert _members("P") == {"Chain A", "Chain B", HEMES["A"], HEMES["B"]}
    _moves_with(mid, _controller("P"), "AB", "CD")
    # Each still rides on its chain inside the puppet.
    _moves_with(mid, _piece(mid, "A").object, "A", "BCD")


@pytest.mark.integration
def test_an_unticked_heme_stays_behind(hemoglobin):
    mid = hemoglobin
    _rows()
    _tick(_chain_row(mid, "B").item_id)
    _tick(_heme(mid, "B").item_id)
    _make_puppet()
    assert _members("P") == {"Chain B"}
    chain = _chain_points(mid, "B")
    _moves_with(mid, _controller("P"), "", "ABCD")
    _close(_chain_points(mid, "B"), _moved(chain, MOVE), "the chain went")
    assert _under(_chain_row(mid, "B").item_id) == [HEMES["B"]], "it is still listed there"
    # Ticked into the puppet later, it rides with its chain again.
    assert bpy.ops.proteinblender.edit_puppet(
        'EXEC_DEFAULT', action='EDIT', puppet_id=_puppet("P").item_id, new_name="P",
        member_ids=f"{_chain_row(mid, 'B').item_id},{_heme(mid, 'B').item_id}") == {"FINISHED"}
    _moves_with(mid, _controller("P"), "B", "ACD")


@pytest.mark.integration
def test_a_heme_left_behind_goes_back_to_its_chain_with_the_puppet(hemoglobin):
    mid = hemoglobin
    _rows()
    _tick(_chain_row(mid, "B").item_id)
    _tick(_heme(mid, "B").item_id)
    _make_puppet()
    _shift(_controller("P"))
    before = _at(mid)
    _delete_puppet("P")
    _close(_at(mid)[HEMES["B"]], before[HEMES["B"]], "it stays where it was")
    _moves_with(mid, _piece(mid, "B").object, "B", "ACD")


@pytest.mark.integration
def test_a_heme_on_its_own_in_a_puppet(hemoglobin):
    mid = hemoglobin
    _rows()
    _tick(_heme(mid, "A").item_id)
    _make_puppet()
    assert _members("P") == {HEMES["A"]}
    chain = _chain_points(mid, "A")
    _moves_with(mid, _controller("P"), "A", "BCD")
    _close(_chain_points(mid, "A"), chain, "its chain stayed")
    _moves_with(mid, _piece(mid, "A").object, "", "ABCD")
    assert _under(_chain_row(mid, "A").item_id) == [HEMES["A"]]
    assert _refs_under(_puppet("P").item_id) == [f"→ {HEMES['A']}"]
    # Out of the puppet, it follows its chain again.
    _delete_puppet("P")
    _moves_with(mid, _piece(mid, "A").object, "A", "BCD")


@pytest.mark.integration
def test_a_heme_and_its_chain_in_two_puppets(hemoglobin):
    mid = hemoglobin
    _rows()
    _tick(_heme(mid, "A").item_id)
    _make_puppet("Heme")
    _clear_ticks()
    _tick(_chain_row(mid, "A").item_id)
    _tick(_heme(mid, "A").item_id)
    _make_puppet("Chain")
    assert _members("Heme") == {HEMES["A"]} and _members("Chain") == {"Chain A"}
    chain = _chain_points(mid, "A")
    _moves_with(mid, _controller("Chain"), "", "ABCD")
    _close(_chain_points(mid, "A"), _moved(chain, MOVE))
    _moves_with(mid, _controller("Heme"), "A", "BCD")


@pytest.mark.integration
def test_a_puppet_lists_a_heme_under_its_chain(hemoglobin):
    mid = hemoglobin
    _rows()
    _tick(_chain_row(mid, "B").item_id)
    puppet = _make_puppet().item_id
    chain_ref = f"{puppet}_ref_{_chain_row(mid, 'B').item_id}"
    assert _refs_under(puppet) == ["→ Chain B"]
    assert _refs_under(chain_ref) == [f"→ {HEMES['B']}"]


@pytest.mark.integration
def test_a_puppet_with_a_heme_of_its_own_is_kept_in_the_file(hemoglobin, tmp_path):
    mid = hemoglobin
    _rows()
    _tick(_heme(mid, "A").item_id)
    _make_puppet()
    path = str(tmp_path / "heme_puppet.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    H.scene_manager_module()._deferred_reconstruct_on_load()
    assert _members("P") == {HEMES["A"]}
    _moves_with(mid, _controller("P"), "A", "BCD")
    _moves_with(mid, _piece(mid, "A").object, "", "ABCD")


@pytest.mark.integration
@pytest.mark.parametrize("how", ["trash", "x"])
def test_deleting_a_chain_takes_its_heme_out_of_its_puppet(hemoglobin, how):
    from test_delete_chain import _delete
    mid = hemoglobin
    _rows()
    _tick(_heme(mid, "A").item_id)
    _make_puppet()
    controller = _puppet("P").controller_object_name
    _delete(mid, "A", how)
    assert set(_ligands(mid)) == {HEMES[c] for c in "BCD"}
    assert not [o for o in bpy.data.objects if o.name.endswith(HEMES["A"]) and o.users_collection]
    assert not [r for r in _rows() if r.item_type == "PUPPET" and r.controller_object_name]
    assert controller not in bpy.data.objects


@pytest.mark.integration
def test_a_copy_of_a_chain_whose_heme_is_in_a_puppet(hemoglobin):
    """The copy's heme stands to the copy as the heme stands to its chain."""
    mid = hemoglobin
    _rows()
    _tick(_heme(mid, "A").item_id)
    _make_puppet()
    _shift(_controller("P"))
    copy, = _copy_chain(mid, "A")
    _shift(copy.object, Matrix.Translation((3.0, 0.0, 0.0)))
    bpy.context.view_layer.update()
    source = H.evaluated_atom_positions([_piece(mid, "A").object])
    target = H.evaluated_atom_positions([copy.object])
    # The one rigid motion that takes the chain's atoms onto its copy's.
    ones = np.ones((len(source), 1))
    motion, *_ = np.linalg.lstsq(np.hstack([source, ones]), target, rcond=None)
    heme = _at(mid)[HEMES["A"]]
    expected = np.hstack([heme, np.ones((len(heme), 1))]) @ motion
    _close(_at(mid)[f"{HEMES['A']} (2)"], expected, "the copy's heme")


@pytest.mark.integration
def test_ions_and_water_go_into_a_puppet_whole(hemoglobin):
    mid = hemoglobin
    bpy.ops.proteinblender.edit_protein_visuals(
        'EXEC_DEFAULT', item_id=mid, show_ions=True, show_water=True)
    _rows()
    names = [r.object_name for r in _groups(mid) if r.object_name]
    assert len(names) == 2
    before = {n: _drawn([n])[1] for n in names}
    _clear_ticks()
    _tick(mid)
    _make_puppet()
    assert {r.name for r in _groups(mid) if r.object_name} <= _members("P")
    _moves_with(mid, _controller("P"), "ABCD")
    for n in names:
        _close(_drawn([n])[1], _moved(before[n], MOVE), n)
        assert bpy.data.objects[n].parent.name == _puppet("P").controller_object_name
    _delete_puppet("P")
    protein = _wrapper(mid).object
    for n in names:
        assert bpy.data.objects[n].parent == protein
    moved = {n: _drawn([n])[1] for n in names}
    _shift(protein)
    for n in names:
        _close(_drawn([n])[1], _moved(moved[n], MOVE), n)


@pytest.mark.integration
def test_a_pose_puts_a_carried_heme_back(hemoglobin):
    from proteinblender.panels.pose_library_panel import capture_puppet
    mid = hemoglobin
    _rows()
    _tick(_chain_row(mid, "B").item_id)
    puppet = _make_puppet()
    scene = bpy.context.scene
    pose = scene.pose_library.add()
    pose.name, pose.puppet_ids = "Start", puppet.item_id
    capture_puppet(bpy.context, pose, puppet.item_id)
    start = _at(mid)
    _shift(_piece(mid, "B").object)
    _shift(_heme_object(mid, "B"), Matrix.Translation((0.0, 2.0, 0.0)))
    assert bpy.ops.proteinblender.apply_pose(
        'EXEC_DEFAULT', pose_index=len(scene.pose_library) - 1) == {"FINISHED"}
    bpy.context.view_layer.update()
    _close(_at(mid)[HEMES["B"]], start[HEMES["B"]], "the heme is back")


@pytest.mark.integration
def test_a_chain_added_after_its_heme_carries_it(hemoglobin):
    """The puppet lists the heme first: it rides on its chain all the same, is
    listed under it, and a pose stands the chain before the heme."""
    from proteinblender.panels.pose_library_panel import capture_puppet
    mid = hemoglobin
    _rows()
    _tick(_heme(mid, "B").item_id)
    puppet = _make_puppet().item_id
    heme, chain = _heme(mid, "B").item_id, _chain_row(mid, "B").item_id
    assert bpy.ops.proteinblender.edit_puppet(
        'EXEC_DEFAULT', action='EDIT', puppet_id=puppet, new_name="P",
        member_ids=f"{heme},{chain}") == {"FINISHED"}
    _rows()
    assert _refs_under(puppet) == ["→ Chain B"]
    assert _refs_under(f"{puppet}_ref_{chain}") == [f"→ {HEMES['B']}"]
    _moves_with(mid, _piece(mid, "B").object, "B", "ACD")

    scene = bpy.context.scene
    pose = scene.pose_library.add()
    pose.name, pose.puppet_ids = "Start", puppet
    capture_puppet(bpy.context, pose, puppet)
    start = _at(mid)
    _shift(_heme_object(mid, "B"), Matrix.Translation((0.0, 2.0, 0.0)))
    _shift(_piece(mid, "B").object)
    assert bpy.ops.proteinblender.apply_pose(
        'EXEC_DEFAULT', pose_index=len(scene.pose_library) - 1) == {"FINISHED"}
    bpy.context.view_layer.update()
    _close(_at(mid)[HEMES["B"]], start[HEMES["B"]], "the heme is back")


@pytest.mark.integration
def test_hiding_a_chain_hides_its_heme_in_another_puppet(hemoglobin):
    mid = hemoglobin
    _rows()
    _tick(_heme(mid, "A").item_id)
    _make_puppet()
    name = _heme(mid, "A").object_name
    assert len(_drawn([name])[1])
    _eye(_chain_row(mid, "A").item_id)
    assert not len(_drawn([name])[1])
    _eye(_chain_row(mid, "A").item_id)
    assert len(_drawn([name])[1])


@pytest.mark.integration
@pytest.mark.parametrize("how", ["create", "edit"])
def test_a_keyed_heme_keeps_its_keys_in_a_puppet(hemoglobin, how):
    """Keyed apart from its chain, as it leaves it: the puppet changes what
    carries the heme, not where its keys put it."""
    mid = hemoglobin
    scene = bpy.context.scene
    _shift(_piece(mid, "B").object)       # carried somewhere first, turned
    heme = _heme_object(mid, "B")
    home = heme.location.copy()
    for frame, y in ((1, 0.0), (21, 3.0)):
        heme.location = home + type(home)((0.0, y, 0.0))
        heme.keyframe_insert("location", frame=frame)
    places = {}
    for frame in (1, 11, 21):
        scene.frame_set(frame)
        places[frame] = _at(mid)[HEMES["B"]]
    scene.frame_set(1)
    _rows()
    _tick(_chain_row(mid, "B").item_id)
    if how == "edit":
        _tick(_heme(mid, "B").item_id)
    puppet = _make_puppet().item_id
    if how == "edit":
        assert bpy.ops.proteinblender.edit_puppet(
            'EXEC_DEFAULT', action='EDIT', puppet_id=puppet, new_name="P",
            member_ids=f"{_chain_row(mid, 'B').item_id},{_heme(mid, 'B').item_id}") == {"FINISHED"}
    for frame in (1, 11, 21):
        scene.frame_set(frame)
        _close(_at(mid)[HEMES["B"]], places[frame], f"frame {frame}")



@pytest.mark.integration
def test_create_keyframe_lists_each_heme_beneath_the_ligands_row(hemoglobin):
    """Create Keyframe keys ligands with their Ligands row, not with their
    chains: it lists each by its own name, beneath that row."""
    from proteinblender.operators.keyframe_operators import _hetero_targets
    _rows()
    protein = next(r.name for r in bpy.context.scene.outliner_items if r.item_type == "PROTEIN")
    labels = [label for label, _objects, _uid in _hetero_targets(bpy.context.scene)]
    at = labels.index(f"{protein} Ligands")
    assert set(labels[at + 1:at + 5]) == set(HEMES.values()), labels
    assert sum("HEM" in label for label in labels) == 4, labels


class _Slots:
    """Stands in for a row's layout and keeps each control in the order it is
    drawn: an operator's icon, or a label's ('BLANK1' for a gap)."""

    def __init__(self):
        self.slots = []

    def operator(self, identifier, **kwargs):
        self.slots.append(kwargs.get("icon", identifier))
        return type("Props", (), {})()

    def label(self, text="", **kwargs):
        self.slots.append(kwargs.get("icon", text))

    def prop(self, data, name, **kwargs):
        self.slots.append(kwargs.get("icon", name))

    def __getattr__(self, name):
        return lambda *args, **kwargs: self


@pytest.mark.integration
def test_a_heme_rows_controls_line_up_with_its_chains(hemoglobin):
    """Listed between chains, a ligand's swatch and pencil sit in the columns
    a chain's do, and so do the ions': a gap stands where they have no copy or
    pivot button."""
    from proteinblender.panels.protein_outliner_panel import PROTEINBLENDER_UL_outliner as UL
    from proteinblender.panels.protein_outliner_panel import row_has_swatch
    mid = hemoglobin
    H.show_groups(mid, "ions")      # 4HHB's phosphates
    rows = {"chain": _chain_row(mid, "A"), "heme": _heme(mid, "A"),
            "ions": next(r for r in _groups(mid) if r.name.startswith("Ions"))}
    drawn = {}
    for kind, row in rows.items():
        assert row_has_swatch(row), kind
        row = next(r for r in bpy.context.scene.outliner_items if r.item_id == row.item_id)
        layout = _Slots()
        UL.draw_actions(bpy.context, layout, row)
        drawn[kind] = layout.slots
    width = len(drawn["chain"])
    pencil = drawn["chain"].index("GREASEPENCIL")
    for kind, slots in drawn.items():
        assert len(slots) == width and slots.index("GREASEPENCIL") == pencil, (kind, drawn)
