"""A free nucleotide such as GDP is a ligand; a modified base in an RNA is not.

Found 2026-11-30 on 1EFC (EF-Tu with GDP): chain A read 8-513, where the file
numbers the protein 8-393 and the GDP 513, and the GDP was in no Ligands group.
The chemical dictionary lists GDP as "RNA linking", the same as the modified
bases of a tRNA, so going by residue name alone took it for a chain residue.

Ground truth is the PDB text: ``ATOM`` and ``MODRES`` records are the polymer,
and ``HET`` names the rest.
"""

import gzip

import bpy
import numpy as np
import pytest

import helpers as H

pytestmark = pytest.mark.integration


def _records(filename):
    with gzip.open(H.data_path(filename), "rt") as handle:
        return handle.read().splitlines()


def _polymer(filename, chain):
    """Residue numbers of the chain's ATOM and MODRES records."""
    lines = _records(filename)
    ids = {int(line[22:26]) for line in lines
           if line.startswith("ATOM  ") and line[21] == chain}
    return ids | {int(line[18:22]) for line in lines
                  if line.startswith("MODRES") and line[16] == chain}


def _named(filename, name):
    return {(line[21], int(line[22:26])) for line in _records(filename)
            if line.startswith("HETATM") and line[17:20].strip() == name}


def _chain_row(scene, mid, letter):
    return next(it for it in scene.outliner_items
                if it.item_type == "CHAIN" and it.parent_id == mid
                and it.name == f"Chain {letter}")


def _mesh_groups(obj):
    """{res_id: set(pb_group)} stored on the mesh, read as raw data."""
    mesh = obj.data
    out = {}
    res, grp = (np.zeros(len(mesh.vertices), dtype=np.int32) for _ in range(2))
    mesh.attributes["res_id"].data.foreach_get("value", res)
    mesh.attributes["pb_group"].data.foreach_get("value", grp)
    for r, g in zip(res, grp):
        out.setdefault(int(r), set()).add(int(g))
    return out


@pytest.mark.parametrize("letter", ["A", "B"])
def test_gdp_does_not_stretch_its_chain(scene, letter):
    expected = _polymer("1efc.pdb.gz", letter)
    assert (min(expected), max(expected)) == (8, 393)    # sanity: the file
    mid = H.import_local("1efc.pdb.gz", "1efc")
    row = _chain_row(scene, mid, letter)
    assert (row.chain_start, row.chain_end) == (8, 393)


def test_gdp_gets_a_ligands_group(scene, sm):
    assert _named("1efc.pdb.gz", "GDP") == {("A", 513), ("B", 514)}
    mid = H.import_local("1efc.pdb.gz", "1efc")
    H.show_groups(mid, "ligands")
    rows = [it for it in scene.outliner_items
            if it.item_type == "HETERO" and it.parent_id == mid]
    assert [r.name.split()[0] for r in rows] == ["Ligands"]
    # 513 is GDP alone: no water shares it, and water is not in this mesh.
    groups = _mesh_groups(sm.molecules[mid].molecule.object)
    ligand_group = 1
    assert groups[513] == {ligand_group}
    assert groups[393] == {0}


def test_modified_bases_stay_in_their_rna(scene, sm):
    """1OB2 chain B is a tRNA whose modified bases are HETATM records too."""
    modified = {int(line[18:22]) for line in _records("1ob2.pdb.gz")
                if line.startswith("MODRES") and line[16] == "B"}
    assert len(modified) >= 5                            # sanity: the file
    mid = H.import_local("1ob2.pdb.gz", "1ob2")
    mesh_obj = sm.molecules[mid].molecule.object
    mesh = mesh_obj.data
    res, grp, chain = (np.zeros(len(mesh.vertices), dtype=np.int32) for _ in range(3))
    for name, arr in (("res_id", res), ("pb_group", grp), ("chain_id", chain)):
        mesh.attributes[name].data.foreach_get("value", arr)
    in_b = chain == list(mesh_obj["chain_ids"]).index("B")
    for res_id in sorted(modified):
        here = grp[in_b & (res == res_id)]
        assert len(here) and set(here.tolist()) == {0}, res_id
