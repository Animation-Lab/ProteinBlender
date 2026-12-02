"""A residue the file lists in a chain's sequence is part of that chain.

1ATN's chain A begins with ACE, an acetyl cap bonded to Asp 1. Its SEQRES
starts with it, the PDB file lists it before chain A's TER record, and the
mmCIF gives it a place in the chain's sequence (``label_seq_id``). It is no
ligand: it is drawn, moved and split with chain A, as HIC 73, a methylated
histidine in the same chain, already was. 1ATN's ligands are its ATP and the
sugars on Asn 18 of chain D; 1OUT, whose chain A starts with ACE too, has a
heme on each chain.

Ground truth is the structure files' own text.
"""

import gzip

import bpy
import pytest

import helpers as H


def _chain_atoms(name, chain):
    """(res_name, res_id) of each atom the PDB file lists in a chain's
    sequence: before that chain's TER record, in the first model."""
    opener = gzip.open if name.endswith(".gz") else open
    found = []
    with opener(H.data_path(name), "rt") as handle:
        for line in handle:
            if line.startswith("ENDMDL") or (line.startswith("TER") and line[21] == chain):
                break
            if line.startswith(("ATOM  ", "HETATM")) and line[21] == chain:
                found.append((line[17:20].strip(), int(line[22:26])))
    return found


def _ligand_names():
    return {r.name for r in bpy.context.scene.outliner_items
            if r.item_type == "HETERO" and r.object_name and not r.reference_target_id
            and r.name.startswith("ligand: ")}


def _chain_object(mid, letter):
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    row = next(r for r in bpy.context.scene.outliner_items
               if r.item_type == "CHAIN" and r.parent_id == mid and r.name == f"Chain {letter}")
    return bpy.data.objects[row.object_name]


@pytest.mark.integration
@pytest.mark.parametrize("name, ligands", [
    ("1atn.pdb", {"ligand: ATP", "ligand: NAG-NAG-BMA"}),
    ("1atn.cif.gz", {"ligand: ATP", "ligand: NAG-NAG-BMA"}),
    # A biological assembly of two copies: chains A_1, A_2, B_1 and B_2.
    ("1out.pdb1.gz", {"ligand: HEM A_1 143", "ligand: HEM A_2 143",
                      "ligand: HEM B_1 148", "ligand: HEM B_2 148"}),
])
def test_a_cap_in_a_chains_sequence_is_no_ligand(scene, name, ligands):
    assert ("ACE", 0) in _chain_atoms(name.replace(".cif.gz", ".pdb"), "A")
    H.import_local(name, "capped")
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    assert _ligand_names() == ligands


@pytest.mark.integration
def test_a_ligand_listed_before_its_chains_ter_is_still_a_ligand(scene, tmp_path):
    """Some programs write a chain's TER after its ligands, which then sit in
    the chain's sequence as the file tells it. ATP is not bonded to chain A,
    so it stays a ligand; ACE, bonded to Asp 1, still joins the chain."""
    with open(H.data_path("1atn.pdb")) as handle:
        lines = handle.readlines()
    ter = next(i for i, line in enumerate(lines) if line.startswith("TER") and line[21] == "A")
    end = next(i for i, line in enumerate(lines) if line.startswith(("CONECT", "MASTER", "END")))
    moved = lines[:ter] + lines[ter + 1:end] + [lines[ter]] + lines[end:]
    path = tmp_path / "1atn_late_ter.pdb"
    path.write_text("".join(moved))
    assert ("ATP", 375) in _chain_atoms(str(path), "A")    # sanity: it is listed
    H.import_local(str(path), "late_ter")
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    assert _ligand_names() == {"ligand: ATP", "ligand: NAG-NAG-BMA"}


@pytest.mark.integration
def test_a_bonded_residue_after_its_chains_ter_is_a_ligand(scene, tmp_path):
    """Bonded to its chain is not enough: a covalent inhibitor on a cysteine
    is written after its chain's TER and is a ligand. 1ATN with its ACE cap
    written there instead keeps the cap a ligand."""
    with open(H.data_path("1atn.pdb")) as handle:
        lines = handle.readlines()
    cap = [line for line in lines if line.startswith("HETATM") and line[17:20] == "ACE"]
    assert len(cap) == 3 and all(line[21] == "A" for line in cap)
    rest = [line for line in lines if line not in cap]
    ter = next(i for i, line in enumerate(rest) if line.startswith("TER") and line[21] == "A")
    path = tmp_path / "1atn_cap_after_ter.pdb"
    path.write_text("".join(rest[:ter + 1] + cap + rest[ter + 1:]))
    assert ("ACE", 0) not in _chain_atoms(str(path), "A")    # sanity: not listed
    H.import_local(str(path), "cap_after_ter")
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    assert _ligand_names() == {"ligand: ACE", "ligand: ATP", "ligand: NAG-NAG-BMA"}


@pytest.mark.integration
@pytest.mark.parametrize("name", ["1atn.pdb", "1atn.cif.gz"])
def test_chain_a_draws_its_cap(scene, name):
    """Every atom of chain A's sequence, ACE's three with them, and no other."""
    mid = H.import_local(name, "1atn")
    drawn = H.evaluated_atom_positions([_chain_object(mid, "A")])
    assert len(drawn) == len(_chain_atoms("1atn.pdb", "A"))


@pytest.mark.integration
def test_a_cap_goes_with_the_piece_it_starts(scene):
    """Split at 1-80, chain A's first piece draws residues 0-80: its cap too."""
    mid = H.import_local("1atn.pdb", "1atn")
    assert H.split_domain_from_outliner(mid, "A", 1, 80) == {"FINISHED"}
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    rows = [r for r in bpy.context.scene.outliner_items
            if r.item_type == "DOMAIN" and r.name.startswith("Chain A")]
    drawn = {r.name: len(H.evaluated_atom_positions([bpy.data.objects[r.object_name]]))
             for r in rows}
    atoms = _chain_atoms("1atn.pdb", "A")
    first = min(drawn, key=lambda n: int(n.split(": ")[1].split("-")[0]))
    assert drawn[first] == sum(1 for _res, number in atoms if number <= 80), drawn
    assert sum(drawn.values()) == len(atoms), drawn


@pytest.mark.integration
def test_a_cancelled_split_preview_leaves_the_cap_drawn(scene):
    """Split Domain previews its range on the chain's own object and puts the
    chain's range back when cancelled: the cap is drawn in the preview, and
    still drawn after it."""
    from types import SimpleNamespace
    from proteinblender.operators.domain_ops import PROTEINBLENDER_OT_split_domain_popup as Popup
    mid = H.import_local("1atn.pdb", "1atn")
    chain = _chain_object(mid, "A")
    row = next(r for r in bpy.context.scene.outliner_items
               if r.item_type == "CHAIN" and r.parent_id == mid and r.name == "Chain A")
    # The operator's own state, as its invoke sets it before the dialog opens.
    popup = SimpleNamespace(item_id=row.item_id, split_start=row.chain_start,
                            split_end=row.chain_start + 50, original_visibility={},
                            preview_active=False, target_node_tree=None, target_res_node=None)
    atoms = _chain_atoms("1atn.pdb", "A")
    Popup.setup_preview_mode(popup, bpy.context, row)
    assert popup.preview_active
    assert len(H.evaluated_atom_positions([chain])) == sum(
        1 for _res, number in atoms if number <= popup.split_end)
    Popup.cleanup_preview_mode(popup, bpy.context)
    assert len(H.evaluated_atom_positions([chain])) == len(atoms)


@pytest.mark.integration
def test_the_domain_splitter_previews_the_cap_with_the_first_piece(scene):
    """Edit Chain's live preview of 1-80 and 81-372 draws the cap in the
    first piece, and the chain whole again once the preview is put back."""
    from proteinblender.core import domain_layout
    from proteinblender.operators import domain_splitter as ds
    mid = H.import_local("1atn.pdb", "1atn")
    chain = _chain_object(mid, "A")
    row = next(r for r in bpy.context.scene.outliner_items
               if r.item_type == "CHAIN" and r.parent_id == mid and r.name == "Chain A")
    molecule = H.sm().molecules[mid]
    whole, = domain_layout.current_layout(molecule, row.chain_id)
    low, high = domain_layout.chain_residue_range(molecule, row.chain_id)
    atoms = _chain_atoms("1atn.pdb", "A")
    ds.preview_layout(bpy.context, molecule, row.chain_id,
                      [domain_layout.DomainSpec(whole.name, low, 80, whole.domain_id),
                       domain_layout.DomainSpec("New", 81, high, None)], 0)
    try:
        assert len(H.evaluated_atom_positions([chain])) == sum(
            1 for _res, number in atoms if number <= 80)
    finally:
        ds.restore_preview(bpy.context)
    assert len(H.evaluated_atom_positions([chain])) == len(atoms)
