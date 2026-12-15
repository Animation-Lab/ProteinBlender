"""Ligands, ions and water: the non-polymer atoms of an imported structure.

Chains and domains are made of amino acids (or nucleotides). Everything else a
structure file carries - bound ligands and cofactors, metal and halide ions,
crystallographic water - is kept, but it is *not* part of any chain's residue
range and never lands inside a domain. Splitting a chain only ever deals with
its polymer residues.

Why this matters: PDB/mmCIF files usually number a chain's hetero residues after
its polymer, often from a round number (4BV3 numbers its protein 122-391, its
ligands 1392-1400 and its waters 2001-2124, all in chain A). Counting those as
chain residues stretched chain A to 122-2124 and pulled every ligand and water
into whichever domain covered the chain's end.

Instead, every ligand gets an object of its own, and the ions and the water one
object each, drawn in a style that suits them. Each ligand is parented to its
chain's object (:func:`follow_chains`), so it moves, hides, is copied and is
deleted with the chain; the ions and the water are parented to the protein. The
protein's pencil has a checkbox for each kind
(:func:`set_shown`): ligands start ticked, ions and water do not. A kind that is
ticked is drawn and listed in the PB Outliner: each ligand under the chain it
follows, the ions and the water under the protein, each row with its own eye:

    4BV3
    |- Chain A
    |  |- ligand: NAD    (ball and stick)
    |  '- ligand: APR
    |- Ions (4)          (spheres)
    '- Water (123)       (spheres, small)

What is a chain's is the file's to say: a residue it puts in a chain's
sequence belongs to the chain, though it is no amino acid
(:func:`mark_chain_residues`).

How the atoms are routed:

* Every atom gets an integer ``pb_group`` attribute on the shared mesh:
  ``POLYMER`` (0), ``LIGAND`` (1), ``ION`` (2) or ``WATER`` (3).
* Domain objects only draw atoms whose ``pb_group`` is ``POLYMER``
  (:func:`add_polymer_gate`, used by ``MoleculeWrapper._setup_domain_network``).
* The protein object draws whatever no domain claims. A mask node here feeds
  its domain Boolean join, so it never draws non-polymer atoms either.
* Every ligand atom also gets ``pb_ligand``, the number of the ligand it belongs
  to (:func:`ligands_of`); each ligand's object draws the atoms of its number,
  and the ions' and water's objects the atoms of their kind.
* Water is not among the protein's atoms: MolecularNodes drops it on import, and
  conformations, alignment and morphs match the protein's atoms one to one. The
  Water object draws a mesh of its own holding just the waters
  (:func:`_water_mesh`).

Files saved before this existed have no ``pb_group`` attribute. A Named
Attribute node reads a missing attribute as 0 (``POLYMER``), so the gates pass
everything and those files render exactly as they did. Files saved while a
protein's ligands were one object keep that object, without ``pb_ligand``.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Dict, List, Optional

import bpy
import numpy as np

logger = logging.getLogger(__name__)

ATTRIBUTE = "pb_group"
LIGAND_ATTRIBUTE = "pb_ligand"      # 1, 2, ... for each ligand's atoms, else 0

POLYMER, LIGAND, ION, WATER = 0, 1, 2, 3

CARBON = 6      # atomic number

# Custom properties on a group object.
GROUP_PROP = "pb_hetero_group"       # "LIGAND" / "ION" / "WATER"
OWNER_PROP = "pb_hetero_owner"       # the protein's molecule identifier
# Custom properties on one ligand's object.
LIGAND_PROP = "pb_ligand"            # its number in LIGAND_ATTRIBUTE
COPY_PROP = "pb_ligand_copy"         # 1, 2, ... on those a copied chain brought
HOME_PROP = "pb_ligand_home"         # the chain it follows (_chain_key)
PIECE_PROP = "pb_ligand_piece"       # the object of that chain, or of the piece of
                                     # it, that it is listed under (a pointer)
NAME_PROP = "pb_ligand_name"         # its outliner name, "ligand: NAD"
INFO_PROP = "pb_ligand_info"         # what it is and where, for its tooltip
ELEMENTS_PROP = "pb_ligand_elements"  # its atomic numbers, which every redrawn
                                      # swatch needs and the whole mesh holds
# On a plain object Realize Copies made from a group: the group it follows.
COPY_OF_PROP = "pb_hetero_copy_of"
# On a group whose realized copies replace it: it is hidden for good.
REPLACED_PROP = "pb_hetero_replaced"
# On a group realized while unticked: where its copies go when it is ticked.
PENDING_PROP = "pb_hetero_pending_copies"

# Node names in the protein's own MolecularNodes tree.
PARENT_MASK_NODE = "PB_Hetero_Mask"
PARENT_MASK_ATTR_NODE = "PB_Hetero_Mask_Attr"

# Node names in a domain tree.
GATE_ATTR_NODE = "PB_Polymer_Gate_Attr"
GATE_COMPARE_NODE = "PB_Polymer_Gate_Compare"
GATE_AND_NODE = "PB_Polymer_Gate_And"

# kind -> (key, outliner label, fallback style node, carbon color, icon).
# A group starts in its protein's style (:func:`import_style`); the style here
# is only used when the protein's style draws nothing for it.
KINDS = {
    LIGAND: ("LIGAND", "Ligands", "Style Ball and Stick", (0.20, 0.78, 0.35, 1.0), 'PHYSICS'),
    ION:    ("ION", "Ions", "Style Spheres", (0.60, 0.40, 0.85, 1.0), 'SHADING_SOLID'),
    WATER:  ("WATER", "Water", "Style Spheres", (0.35, 0.65, 1.00, 1.0), 'MOD_FLUIDSIM'),
}
KIND_BY_KEY = {spec[0]: kind for kind, spec in KINDS.items()}

# How a ligand's name starts in the outliner.
NAME_PREFIX = "ligand: "

# Water drawn at full van der Waals size buries the protein under a shell of
# spheres; a crystal's waters read better as small beads.
_WATER_SPHERE_SCALE = 0.4

# Polyatomic residues that are ions, not ligands. Single-atom residues (Zn, Na,
# Cl, Mg, ...) are recognised by size, so only multi-atom ions are listed.
POLYATOMIC_IONS = frozenset({
    "SO4", "PO4", "NO3", "NH4", "CO3", "SCN", "CYN", "OH", "PER",
    "PI", "2HP", "IOD", "BR", "AZI", "NO2", "SO3", "MOO", "WO4", "VO4",
})


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

#: Annotation :func:`mark_chain_residues` puts on an atom array: atoms of the
#: residues a chain's sequence has besides its amino acids and nucleotides.
IN_CHAIN = "pb_in_chain"

#: Two atoms nearer than this, in Angstrom, are bonded.
_BOND = 1.9


# A phosphodiester O3'-P bond is 1.6 A; successive phosphorus atoms of a strand
# are 5-7 A apart, for a trace that has nothing but them.
_O3_P_LINK = 2.2
_P_P_LINK = 8.0


def _free_nucleotides(array) -> np.ndarray:
    """Atoms of modified nucleotides that are bonded into no strand.

    The chemical dictionary lists GDP as "RNA linking", as it does the modified
    bases of a tRNA, so a name cannot tell a bound ligand from a chain residue.
    1EFC imported EF-Tu's chain A as 8-513: the protein is 8-393 and its GDP
    513. A modified nucleotide is a chain residue only when it is bonded into a
    strand; the four plain bases of RNA and DNA are never taken for ligands.
    """
    import biotite.structure as struc

    free = np.zeros(len(array), dtype=bool)
    odd = struc.filter_nucleotides(array) & ~struc.filter_canonical_nucleotides(array)
    if not odd.any():
        return free

    starts = struc.get_residue_starts(array, add_exclusive_stop=True)
    spans = list(zip(starts[:-1], starts[1:]))
    residue = np.repeat(np.arange(len(spans)), np.diff(starts))
    coord = array.coord
    nucleic = struc.filter_nucleotides(array)

    def of(name):
        return np.flatnonzero(nucleic & (array.atom_name == name))

    p_atoms, o3_atoms = of("P"), of("O3'")
    chain_ids = array.chain_id

    def strand_neighbour_p(here):
        """Phosphorus atoms of the residues just before and after ``here``'s
        in the same chain: a phosphorus-only trace links only along its own
        strand, never to another strand that passes within reach."""
        if not len(here) or not len(p_atoms):
            return p_atoms[:0]
        res = residue[here[0]]
        keep = ((np.abs(residue[p_atoms] - res) == 1)
                & (chain_ids[p_atoms] == chain_ids[here[0]]))
        return p_atoms[keep]

    def near(here, others, cutoff):
        """Whether an atom of *others* in another residue is within *cutoff*."""
        if not len(here) or not len(others):
            return False
        others = others[residue[others] != residue[here[0]]]
        if not len(others):
            return False
        gaps = coord[here][:, None] - coord[others][None]
        return bool((np.sqrt((gaps ** 2).sum(-1)) < cutoff).any())

    for start, stop in spans:
        if not odd[start]:
            continue
        atoms = np.arange(start, stop)
        p = atoms[array.atom_name[atoms] == "P"]
        o3 = atoms[array.atom_name[atoms] == "O3'"]
        linked = near(p, o3_atoms, _O3_P_LINK) or near(o3, p_atoms, _O3_P_LINK)
        if not linked and stop - start == 1:
            linked = near(p, strand_neighbour_p(p), _P_P_LINK)
        free[start:stop] = not linked
    return free


def polymer_mask(array) -> np.ndarray:
    """Boolean mask of the atoms of the chains: amino-acid and nucleotide
    residues (not a nucleotide bound as a ligand, :func:`_free_nucleotides`),
    and any other residue the file puts in a chain's sequence
    (:func:`mark_chain_residues`)."""
    import biotite.structure as struc
    try:
        nucleotide = struc.filter_nucleotides(array) & ~_free_nucleotides(array)
        mask = struc.filter_amino_acids(array) | nucleotide
    except Exception:
        logger.exception("Could not classify polymer atoms; treating all as polymer")
        return np.ones(len(array), dtype=bool)
    if IN_CHAIN in array.get_annotation_categories():
        mask |= getattr(array, IN_CHAIN)
    return mask


def mark_chain_residues(array, file) -> None:
    """Mark the residues a structure file puts in a chain's sequence although
    they are neither amino acids nor nucleotides, as :data:`IN_CHAIN`.

    1ATN's chain A starts with ACE, an acetyl cap bonded to Asp 1: no amino
    acid, but the first residue of the chain's sequence, so it is drawn, moved
    and split with chain A rather than listed as a ligand. The file says what
    its chains' sequences hold: an mmCIF gives each residue of one its place
    (``label_seq_id``, "." for the rest), and a PDB file lists a chain's
    residues before that chain's TER record, its ligands and waters after.

    A residue must also be bonded to an amino acid or nucleotide of its chain:
    some programs give every residue a place in the sequence, ligands too.
    Water and single atoms never join. A file that says nothing of its
    sequences leaves the array as it is.
    """
    import biotite.structure as struc
    if array is None or not len(array) or file is None:
        return
    try:
        listed = _listed_in_sequence(array, file)
        if listed is None:
            return
        standard = struc.filter_amino_acids(array) | struc.filter_nucleotides(array)
        starts = struc.get_residue_starts(array, add_exclusive_stop=True)
        joined = np.zeros(len(array), dtype=bool)
        for start, stop in zip(starts[:-1], starts[1:]):
            if (stop - start < 2 or standard[start] or not listed[start]
                    or struc.filter_solvent(array[start:start + 1])[0]):
                continue
            chain = (array.chain_id == array.chain_id[start]) & standard
            if not np.any(chain):
                continue
            near = np.linalg.norm(array.coord[start:stop, None, :]
                                  - array.coord[chain][None, :, :], axis=-1)
            if np.any(near < _BOND):
                joined[start:stop] = True
        if np.any(joined):
            array.set_annotation(IN_CHAIN, joined)
    except Exception:
        logger.exception("Could not read the chains' sequences; going by residue type")


def _listed_in_sequence(array, file) -> Optional[np.ndarray]:
    """Per atom: does the file put its residue in its chain's sequence? None
    when the file does not say."""
    from biotite.structure.io import pdb, pdbx
    if isinstance(file, (pdbx.CIFFile, pdbx.BinaryCIFFile)):
        return _listed_in_mmcif(array, file)
    if isinstance(file, pdb.PDBFile):
        return _listed_before_ter(array, file)
    return None


def _listed_in_mmcif(array, file) -> Optional[np.ndarray]:
    from biotite.structure.io.pdbx import MaskValue
    if "atom_id" not in array.get_annotation_categories():
        return None
    site = file.block["atom_site"]
    if "label_seq_id" not in site or "id" not in site:
        return None
    column = site["label_seq_id"]
    values = column.as_array(str)
    placed = ~np.isin(values, (".", "?", ""))
    if column.mask is not None:
        placed &= column.mask.array == MaskValue.PRESENT
    if not np.any(placed):
        return None
    ids = site["id"].as_array(str)
    listed = {int(atom) for atom in ids[placed]}
    return np.isin(array.atom_id, list(listed))


def _listed_before_ter(array, file) -> Optional[np.ndarray]:
    """Residues before their chain's TER record, in any model. A chain of the
    array may carry a copy's suffix ("A_2" in a biological assembly file):
    PDB chain identifiers are one letter."""
    from biotite.structure.io.pdb.hybrid36 import decode_hybrid36
    listed, ended, last = set(), set(), None
    for line in file.lines:
        record = line[:6]
        if record.startswith("MODEL"):
            ended, last = set(), None
        elif record in ("ATOM  ", "HETATM") and len(line) > 26:
            last = line[21]
            if last not in ended:
                listed.add((last.strip(), decode_hybrid36(line[22:26]), line[26].strip()))
        elif record.startswith("TER"):
            chain = line[21] if len(line) > 21 and line[21].strip() else last
            if chain is not None:
                ended.add(chain)
    if not ended:
        return None
    chains = np.array([str(chain)[:1].strip() for chain in array.chain_id])
    return np.array([(c, int(r), str(i).strip()) in listed for c, r, i
                     in zip(chains, array.res_id, array.ins_code)], dtype=bool)


def classify(array) -> np.ndarray:
    """Per-atom group code (POLYMER / LIGAND / ION / WATER) for an AtomArray."""
    import biotite.structure as struc

    n = len(array)
    groups = np.full(n, LIGAND, dtype=np.int32)
    if n == 0:
        return groups

    polymer = polymer_mask(array)
    try:
        water = struc.filter_solvent(array) & ~polymer
    except Exception:
        water = np.isin(array.res_name, ("HOH", "WAT", "DOD", "H2O")) & ~polymer

    # Ions: residues of a single atom, or a known polyatomic ion.
    starts = struc.get_residue_starts(array)
    sizes = np.diff(np.append(starts, n))
    per_residue_single = np.repeat(sizes == 1, sizes)
    named_ion = np.isin(np.char.upper(array.res_name.astype(str)), list(POLYATOMIC_IONS))
    ion = (per_residue_single | named_ion) & ~polymer & ~water

    groups[polymer] = POLYMER
    groups[water] = WATER
    groups[ion] = ION
    return groups


def _classify_from_mesh(mesh) -> Optional[np.ndarray]:
    """Fallback when the atom array does not line up with the mesh: classify
    from the attributes MolecularNodes writes on import."""
    attrs = mesh.attributes
    n = len(mesh.vertices)
    if n == 0 or "is_peptide" not in attrs:
        return None

    def read(name, dtype):
        if name not in attrs:
            return np.zeros(n, dtype=dtype)
        values = np.zeros(n, dtype=dtype)
        attrs[name].data.foreach_get("value", values)
        return values

    polymer = read("is_peptide", bool) | read("is_nucleic", bool)
    water = read("is_solvent", bool) & ~polymer
    chain = read("chain_id", np.int32)
    res = read("res_id", np.int32)

    groups = np.full(n, LIGAND, dtype=np.int32)
    keys = chain.astype(np.int64) * 10_000_000 + res
    _, inverse, counts = np.unique(keys, return_inverse=True, return_counts=True)
    ion = (counts[inverse] == 1) & ~polymer & ~water
    groups[polymer] = POLYMER
    groups[water] = WATER
    groups[ion] = ION
    return groups


@dataclass
class Ligand:
    """One ligand of a structure: what it is called and the atoms it is."""

    number: int             # its value in LIGAND_ATTRIBUTE
    name: str               # unique in its protein: "ligand: HEM A 142"
    info: str               # its full chemical name and its place, for a tooltip
    atoms: np.ndarray       # indices into the mesh
    copy: int = 0           # its COPY_PROP


def _linked_residues(array, groups, residue_of, edges):
    """Pairs of ligand residues that are one molecule.

    A glycan is a chain of sugar residues, and naming each sugar a ligand would
    let the middle of one be deleted. Two residues are one ligand when the file
    bonds them. An mmCIF's bonds between residues are not read, so sugars are
    also joined where a carbon and an oxygen of two of them are a bond apart.
    Bonds to a metal do not join: the CO on a heme is a ligand of its own.
    """
    import biotite.structure as struc

    organic = np.isin(np.char.upper(array.element.astype(str)),
                      ("C", "N", "O", "S", "P", "SE", "B"))
    usable = (groups == LIGAND) & organic
    pairs = set()
    if len(edges):
        ends = edges[usable[edges].all(axis=1)]
        pairs.update(map(tuple, residue_of[ends]))

    sugar = np.flatnonzero(usable & struc.filter_carbohydrates(array))
    if len(sugar) and len(np.unique(residue_of[sugar])) > 1:
        cells = struc.CellList(array[sugar], cell_size=2.0)
        close = cells.get_atoms(array.coord[sugar], radius=_GLYCOSIDIC[1])
        element = np.char.upper(array.element.astype(str))
        for i, row in enumerate(close):
            a = sugar[i]
            for b in sugar[row[row >= 0]]:
                if (residue_of[a] != residue_of[b]
                        and {element[a], element[b]} == {"C", "O"}
                        and np.linalg.norm(array.coord[a] - array.coord[b]) >= _GLYCOSIDIC[0]):
                    pairs.add((residue_of[a], residue_of[b]))
    return [(int(a), int(b)) for a, b in pairs if a != b]


# A C-O single bond between two sugars, in Angstrom, with room for an imprecise
# model and none for two atoms that merely touch.
_GLYCOSIDIC = (1.2, 1.65)


def _full_name(code) -> str:
    """The chemical component's full name, or an empty string."""
    try:
        import biotite.structure.info as info
        return str(info.full_name(code) or "")
    except Exception:
        return ""


def _place(chain, number, insertion) -> str:
    return " ".join(part for part in (chain, f"{number}{insertion}") if part)


def ligands_of(array, groups, edges=()) -> List[Ligand]:
    """The ligands among ``array``'s atoms, in file order.

    One per residue, or per chain of linked residues (:func:`_linked_residues`).
    Each is named for its residue code in the file, with its chain and residue
    number where the same code occurs again.
    """
    import biotite.structure as struc

    if not np.any(groups == LIGAND):
        return []
    starts = struc.get_residue_starts(array)
    sizes = np.diff(np.append(starts, len(array)))
    residue_of = np.repeat(np.arange(len(starts)), sizes)

    # Residue numbers are in file order, so the lowest of a ligand stands for it.
    residues = [int(r) for r in np.unique(residue_of[groups == LIGAND])]
    head = {r: r for r in residues}

    def find(r):
        while head[r] != r:
            r = head[r]
        return r

    edges = np.asarray(edges, dtype=np.int64).reshape(-1, 2)
    for a, b in _linked_residues(array, groups, residue_of, edges):
        a, b = find(a), find(b)
        head[max(a, b)] = min(a, b)
    members: Dict[int, List[int]] = {}
    for r in residues:
        members.setdefault(find(r), []).append(r)

    labels, places = [], []
    for parts in members.values():
        codes = [str(array.res_name[starts[r]]) for r in parts]
        label = "-".join(codes[:_LONGEST_CHAIN])
        if len(codes) > _LONGEST_CHAIN:
            label += f" +{len(codes) - _LONGEST_CHAIN}"
        labels.append(label)
        places.append([_place(str(array.chain_id[starts[r]]), int(array.res_id[starts[r]]),
                              str(array.ins_code[starts[r]]).strip()) for r in parts])

    found, names = [], set()
    for number, (parts, label, place) in enumerate(
            zip(members.values(), labels, places), start=1):
        name = NAME_PREFIX + label
        if labels.count(label) > 1:
            name = f"{name} {place[0]}"
        name = unique_name(name, names)
        names.add(name)
        info = []
        for r in parts:
            code = str(array.res_name[starts[r]])
            full = _full_name(code)
            where = f"Chain {array.chain_id[starts[r]]}, residue {array.res_id[starts[r]]}" \
                f"{str(array.ins_code[starts[r]]).strip()}"
            info.append(" - ".join(part for part in (code, full, where) if part))
        found.append(Ligand(number, name, "\n".join(info),
                            np.flatnonzero(np.isin(residue_of, parts) & (groups == LIGAND))))
    return found


# Sugars of a glycan written out in its name; the rest are counted.
_LONGEST_CHAIN = 4


def unique_name(name, taken) -> str:
    """``name``, or ``name (2)``, ... if it is one of ``taken``."""
    candidate, count = name, 1
    while candidate in taken:
        count += 1
        candidate = f"{name} ({count})"
    return candidate


def _ligands_from_mesh(obj, groups) -> List[Ligand]:
    """Fallback for :func:`ligands_of` without an atom array: one per residue,
    named for its place, as the mesh does not keep residue codes."""
    attrs = obj.data.attributes
    if "chain_id" not in attrs or "res_id" not in attrs:
        return []
    chain = np.zeros(len(groups), dtype=np.int32)
    res = np.zeros(len(groups), dtype=np.int32)
    attrs["chain_id"].data.foreach_get("value", chain)
    attrs["res_id"].data.foreach_get("value", res)
    letters = [str(c) for c in obj.get("chain_ids", ())]
    found = []
    atoms = np.flatnonzero(groups == LIGAND)
    places = list(dict.fromkeys(zip(chain[atoms].tolist(), res[atoms].tolist())))
    for number, (c, r) in enumerate(places, start=1):
        letter = letters[c] if 0 <= c < len(letters) else str(c)
        found.append(Ligand(
            number, f"{NAME_PREFIX}{letter} {r}", f"Chain {letter}, residue {r}",
            np.flatnonzero((groups == LIGAND) & (chain == c) & (res == r))))
    return found


def _mesh_array(wrapper):
    """The wrapper's atom array, atom for atom as its mesh has them, or None."""
    array = getattr(wrapper, "working_array", None)
    n = len(wrapper.molecule.object.data.vertices)
    if array is None or len(array) == n:
        return array
    # MolecularNodes drops solvent on import by default, so the mesh can be the
    # array minus its waters.
    try:
        import biotite.structure as struc
        dry = array[~struc.filter_solvent(array)]
        return dry if len(dry) == n else None
    except Exception:
        return None


def write_ligands(wrapper, groups) -> List[Ligand]:
    """Find the molecule's ligands and number their atoms on its mesh."""
    obj = wrapper.molecule.object
    mesh = obj.data
    array = _mesh_array(wrapper)
    if array is not None:
        edges = np.zeros(len(mesh.edges) * 2, dtype=np.int32)
        mesh.edges.foreach_get("vertices", edges)
        found = ligands_of(array, groups, edges.reshape(-1, 2))
    else:
        found = _ligands_from_mesh(obj, groups)
    if not found:
        return []
    numbers = np.zeros(len(mesh.vertices), dtype=np.int32)
    for ligand in found:
        numbers[ligand.atoms] = ligand.number
    _write_ints(mesh, LIGAND_ATTRIBUTE, numbers)
    return found


def _write_ints(mesh, name, values) -> None:
    attr = mesh.attributes.get(name)
    if attr is not None and (attr.data_type != 'INT' or attr.domain != 'POINT'):
        mesh.attributes.remove(attr)
        attr = None
    if attr is None:
        attr = mesh.attributes.new(name, 'INT', 'POINT')
    attr.data.foreach_set("value", values.astype(np.int32))
    mesh.update()


def write_attribute(wrapper) -> Optional[np.ndarray]:
    """Classify the molecule's atoms and store them as ``pb_group`` on its mesh."""
    obj = wrapper.molecule.object
    if obj is None or obj.type != 'MESH':
        return None
    mesh = obj.data

    groups = None
    array = _mesh_array(wrapper)
    if array is not None:
        groups = classify(array)
    if groups is None:
        groups = _classify_from_mesh(mesh)
    if groups is None:
        return None

    attr = mesh.attributes.get(ATTRIBUTE)
    if not np.any(groups == POLYMER):
        # Nothing here is a chain (a lone ligand file): leave the atoms
        # unclassified, so every domain gate reads POLYMER and they draw as
        # they always have.
        if attr is not None:
            mesh.attributes.remove(attr)
        return groups
    _write_ints(mesh, ATTRIBUTE, groups)
    return groups


def mesh_groups(obj, attribute=ATTRIBUTE) -> Optional[np.ndarray]:
    """The ``pb_group`` values stored on *obj*'s mesh, or None if it has none."""
    if obj is None or obj.type != 'MESH':
        return None
    attr = obj.data.attributes.get(attribute)
    if attr is None:
        return None
    values = np.zeros(len(obj.data.vertices), dtype=np.int32)
    attr.data.foreach_get("value", values)
    return values


def own_atoms(obj) -> Optional[np.ndarray]:
    """Which of its mesh's atoms a group object draws, as a boolean mask."""
    number = obj.get(LIGAND_PROP) if obj is not None else None
    attribute, value = ((ATTRIBUTE, kind_of(obj)) if number is None
                        else (LIGAND_ATTRIBUTE, int(number)))
    values = mesh_groups(obj, attribute)
    return None if values is None else values == value


# ---------------------------------------------------------------------------
# Node helpers
# ---------------------------------------------------------------------------

def _named_int(tree, name, attribute=ATTRIBUTE):
    node = tree.nodes.get(name)
    if node is None:
        node = tree.nodes.new("GeometryNodeInputNamedAttribute")
        node.name = name
    node = tree.nodes[name]
    node.data_type = 'INT'
    node.inputs["Name"].default_value = attribute
    return node


def _compare_int(tree, name, operation, value):
    node = tree.nodes.get(name)
    if node is None:
        node = tree.nodes.new("FunctionNodeCompare")
        node.name = name
    node = tree.nodes[name]
    node.data_type = 'INT'
    node.operation = operation
    _int_compare_input(node, "B").default_value = value
    return node


def _attribute_socket(node):
    # Named Attribute exposes one "Attribute" output per data type; the INT one
    # is the one enabled for data_type == 'INT'.
    for socket in node.outputs:
        if socket.name == "Attribute" and socket.enabled:
            return socket
    return node.outputs[0]


def _int_compare_input(node, name="A"):
    """The Compare node's INT socket *name* ("A" or "B").

    Older Blenders keep one hidden A/B pair per data type (index by type);
    newer ones expose only the active pair. Match on name + type + enabled so
    both work.
    """
    for socket in node.inputs:
        if socket.name == name and socket.type == 'INT' and socket.enabled:
            return socket
    for socket in node.inputs:
        if socket.name == name and socket.enabled:
            return socket
    return node.inputs[name]


def add_polymer_gate(tree, chain_selection_socket_name: str, chain_node_name: str):
    """Return a Boolean output = (chain selection) AND (pb_group == POLYMER).

    Used by a domain's tree so the domain never draws ligands, ions or water,
    even when their residue numbers fall inside its range. All nodes are
    resolved by name, never held across ``nodes.new`` (see
    ``domain_space.ensure_pivot_input`` for why that matters).
    """
    _named_int(tree, GATE_ATTR_NODE)
    _compare_int(tree, GATE_COMPARE_NODE, 'EQUAL', POLYMER)
    if tree.nodes.get(GATE_AND_NODE) is None:
        node = tree.nodes.new("FunctionNodeBooleanMath")
        node.name = GATE_AND_NODE
    and_node = tree.nodes[GATE_AND_NODE]
    and_node.operation = 'AND'
    attr = tree.nodes[GATE_ATTR_NODE]
    compare = tree.nodes[GATE_COMPARE_NODE]
    chain_node = tree.nodes[chain_node_name]

    attr.location = (chain_node.location.x, chain_node.location.y - 220)
    compare.location = (chain_node.location.x + 180, chain_node.location.y - 220)
    and_node.location = (chain_node.location.x + 180, chain_node.location.y - 60)

    for socket in list(and_node.inputs[0].links) + list(and_node.inputs[1].links):
        tree.links.remove(socket)
    tree.links.new(_attribute_socket(attr), _int_compare_input(compare))
    tree.links.new(chain_node.outputs[chain_selection_socket_name], and_node.inputs[0])
    tree.links.new(compare.outputs["Result"], and_node.inputs[1])
    return and_node.outputs["Boolean"]


def install_parent_mask(wrapper) -> bool:
    """Make the protein object stop drawing non-polymer atoms.

    The protein draws NOT(any domain mask); feeding "pb_group != POLYMER" into
    the same Boolean join adds the hetero atoms to what it skips. Idempotent.
    """
    obj = wrapper.molecule.object
    mod = obj.modifiers.get("MolecularNodes") if obj is not None else None
    tree = mod.node_group if mod is not None else None
    if tree is None or tree.nodes.get("Domain_Boolean_Join") is None:
        return False

    _named_int(tree, PARENT_MASK_ATTR_NODE)
    _compare_int(tree, PARENT_MASK_NODE, 'NOT_EQUAL', POLYMER)
    attr = tree.nodes[PARENT_MASK_ATTR_NODE]
    mask = tree.nodes[PARENT_MASK_NODE]
    join = tree.nodes["Domain_Boolean_Join"]
    attr.location = (join.location.x - 420, join.location.y + 260)
    mask.location = (join.location.x - 220, join.location.y + 260)
    if not _int_compare_input(mask).is_linked:
        tree.links.new(_attribute_socket(attr), _int_compare_input(mask))

    if mask.outputs["Result"].is_linked:
        return True

    # Find a free slot on the join chain (same rule the domain masks use).
    if not wrapper._refresh_domain_node_refs(tree):
        return False
    for join_node in wrapper.join_nodes:
        for i in range(1, 9):
            name = f"Input_{i}"
            if name in join_node.inputs and not join_node.inputs[name].is_linked:
                tree.links.new(mask.outputs["Result"], join_node.inputs[name])
                return True
    logger.warning("No free domain-join slot for the hetero mask on %s", obj.name)
    return False


# ---------------------------------------------------------------------------
# Group objects
# ---------------------------------------------------------------------------

def group_objects(wrapper) -> Dict[int, List[bpy.types.Object]]:
    """The existing group objects of a protein by kind: its ligands, one object
    each in file order, and its one ions and one water object."""
    parent = wrapper.molecule.object if wrapper.molecule else None
    found: Dict[int, List[bpy.types.Object]] = {}
    if parent is None:
        return found
    from .puppets import CONTROLLER_PROP
    holders = {parent.name, *(domain.object.name for _id, domain in _domains(wrapper))}
    for obj in bpy.data.objects:
        key = obj.get(GROUP_PROP)
        if (key in KIND_BY_KEY and obj.parent is not None
                and (obj.parent.name in holders or CONTROLLER_PROP in obj.parent)
                and obj.get(OWNER_PROP, wrapper.identifier) == wrapper.identifier
                and obj.users_collection):    # else deleted in the viewport
            found.setdefault(KIND_BY_KEY[key], []).append(obj)
    for objects in found.values():
        objects.sort(key=lambda obj: (int(obj.get(LIGAND_PROP, 0)), int(obj.get(COPY_PROP, 0))))
    return found


def all_objects(wrapper) -> List[bpy.types.Object]:
    """Every ligand, ion and water object of a protein."""
    return [obj for objects in group_objects(wrapper).values() for obj in objects]


def is_ligand(obj) -> bool:
    """Whether ``obj`` is one ligand, not a group of atoms."""
    return kind_of(obj) == LIGAND and LIGAND_PROP in obj


def ligand_name(obj) -> str:
    return str(obj.get(NAME_PROP) or obj.name)


def row_ids(molecule_id, groups) -> Dict[str, str]:
    """The outliner row id of each of a protein's group objects, by object name:
    puppets keep their members by these. ``groups`` as :func:`group_objects`."""
    ids, taken = {}, set()
    for kind, objects in groups.items():
        key = f"{molecule_id}_hetero_{KINDS[kind][0].lower()}"
        for obj in objects:
            if not is_ligand(obj):
                ids[obj.name] = key
                continue
            uid = f"{key}_{obj[LIGAND_PROP]}"
            if obj.get(COPY_PROP):
                uid += f".{obj[COPY_PROP]}"
            # One duplicated in the viewport has all that its original has.
            uid = unique_name(uid, taken)
            taken.add(uid)
            ids[obj.name] = uid
    return ids


def row_objects(row) -> List[bpy.types.Object]:
    """The object of an outliner row of a ligand, the ions or the water."""
    if row is None or row.item_type != 'HETERO' or not row.object_name:
        return []
    obj = bpy.data.objects.get(row.object_name)
    return [obj] if obj is not None else []


# ---------------------------------------------------------------------------
# Whose it is
#
# A ligand is parented to the object of its chain, or of the piece of it the
# ligand touches most while the chain is split into domains. What moves there,
# by hand, by keys, by a puppet or by a pose, carries the ligand with it.
# ---------------------------------------------------------------------------

#: How near a chain's atom is for a ligand to touch it, in Angstrom.
_CONTACT = 4.5


def _domains(wrapper):
    """[(id, domain)] of the domains that have an object in a scene."""
    found = []
    for domain_id, domain in getattr(wrapper, "domains", {}).items():
        try:
            if domain.object is not None and domain.object.users_collection:
                found.append((domain_id, domain))
        except ReferenceError:
            continue
    return found


def _chain_key(domain_id, domain) -> str:
    """What every piece of one chain, or of one copy of it, has in common."""
    if not getattr(domain, "is_copy", False):
        return str(domain.chain_id)
    return f"{domain.chain_id}|{getattr(domain, 'copy_group_id', '') or domain_id}"


def ligands_on(obj) -> List[bpy.types.Object]:
    """The ligands that ride on a chain's or a domain's object: its children."""
    return [child for child in obj.children if is_ligand(child)]


def ligands_listed_under(obj) -> List[bpy.types.Object]:
    """The ligands listed under a chain's or a domain's object: those riding on
    it, and those of its that a puppet holds or left with the protein."""
    return [other for other in bpy.data.objects
            if is_ligand(other) and other.users_collection and piece_of(other) == obj]


def home_domain(wrapper, obj):
    """The domain a ligand follows, or None."""
    piece = piece_of(obj) if is_ligand(obj) else None
    if piece is None:
        return None
    return next((domain for _id, domain in _domains(wrapper) if domain.object == piece), None)


def piece_of(obj):
    """The chain's or the domain's object a ligand is listed under: the one it
    follows, also while a puppet holds the ligand or holds the chain without it."""
    piece = obj.get(PIECE_PROP)
    return piece if piece is not None else obj.parent


def protein_of(obj):
    """The protein object a ligand, ions or water object belongs to, or None."""
    from ..utils.scene_manager import ProteinBlenderScene
    wrapper = ProteinBlenderScene.get_instance().molecules.get(obj.get(OWNER_PROP))
    molecule = getattr(wrapper, "molecule", None)
    return getattr(molecule, "object", None)


def attach(obj, parent) -> None:
    """Parent ``obj`` to another object where it stands.

    The difference goes into the parent inverse: its own transform may be keyed,
    and a hidden object's world matrix is not kept up.
    """
    from mathutils import Matrix
    from .model_morphsets import world_matrix

    frame = (world_matrix(obj.parent) @ obj.matrix_parent_inverse
             if obj.parent is not None else Matrix.Identity(4))
    obj.parent = parent
    obj.matrix_parent_inverse = world_matrix(parent).inverted() @ frame


class _Polymer:
    """The atoms of a protein's chains, as its ligands find those they touch.

    One for all the ligands of a protein: a structure can have hundreds.
    """

    def __init__(self, wrapper, obj):
        from scipy.spatial import cKDTree

        self._wrapper, mesh = wrapper, obj.data
        n = len(mesh.vertices)
        co = np.zeros(n * 3, dtype=np.float32)
        mesh.vertices.foreach_get("co", co)
        self._co = co.reshape(-1, 3)
        chain, residue = np.zeros(n, dtype=np.int32), np.zeros(n, dtype=np.int32)
        for name, values in (("chain_id", chain), ("res_id", residue)):
            if name in mesh.attributes:
                mesh.attributes[name].data.foreach_get("value", values)
        groups = mesh_groups(obj)
        atoms = np.flatnonzero(groups == POLYMER) if groups is not None else np.zeros(0, int)
        self._chain, self._residue = chain[atoms], residue[atoms]
        self._chains = [str(c) for c in obj.get("chain_ids", [])]
        self._places = self._co[atoms]
        self._tree = cKDTree(self._places) if len(atoms) else None

    def _of(self, domain, atoms):
        """Which of ``atoms`` are the domain's."""
        name = self._wrapper._resolve_chain_socket_name(domain.chain_id)
        if name not in self._chains:
            return np.zeros(len(atoms), dtype=bool)
        return ((self._chain[atoms] == self._chains.index(name))
                & (self._residue[atoms] >= domain.start) & (self._residue[atoms] <= domain.end))

    def touched_most(self, obj, domains):
        """The one of ``domains`` with the most atoms near a ligand's, or the nearest."""
        from scipy.spatial import cKDTree
        from .assembly import WORLD_SCALE

        own = own_atoms(obj)
        if self._tree is None or own is None or not own.any():
            return domains[0]
        ligand = self._co[own]
        near = self._tree.query_ball_point(ligand, _CONTACT * WORLD_SCALE)
        near = np.unique(np.concatenate([np.asarray(atoms, dtype=int) for atoms in near]))
        counts = [int(self._of(domain, near).sum()) for domain in domains]
        if max(counts):
            return domains[counts.index(max(counts))]
        distance, _ = cKDTree(ligand).query(self._places)
        everything = np.arange(len(self._places))
        return min(domains, key=lambda domain: distance[self._of(domain, everything)].min(
            initial=np.inf))


def _home_key(obj, chains, wrapper, polymer):
    """The chain an imported ligand follows: the one the file puts it in or, for
    sugars in a chain of their own, the one it touches most."""
    from .assembly import _chain_of_ligand

    own = _chain_of_ligand(obj)
    originals = {key: pieces for key, pieces in chains.items() if "|" not in key}
    for key, pieces in originals.items():
        if own is not None and wrapper._resolve_chain_socket_name(pieces[0].chain_id) == own:
            return key
    everything = [piece for pieces in originals.values() for piece in pieces]
    if not everything:
        return None
    return str(polymer().touched_most(obj, everything).chain_id)


def follow_chains(wrapper) -> None:
    """Parent each ligand to its chain, and each ligand, ions or water object in
    a puppet to the puppet, where it stands.

    After anything that makes, deletes or re-ranges a chain's domains, and after
    a puppet is made, changed or deleted. A ligand follows its chain, or the
    piece of it it touches most, and is listed under it (``PIECE_PROP``). A
    puppet the ligand is in carries it, on its chain when the chain is in that
    puppet too. A puppet that holds its chain without it leaves it with the
    protein, until the chain is out of that puppet.
    """
    groups = group_objects(wrapper)
    if not groups:
        return
    ligands = [obj for obj in groups.get(LIGAND, []) if is_ligand(obj)]
    chains = {}
    for domain_id, domain in _domains(wrapper):
        chains.setdefault(_chain_key(domain_id, domain), []).append(domain)
    made = []

    def polymer():
        if not made:
            made.append(_Polymer(wrapper, ligands[0]))
        return made[0]

    for obj in ligands:
        key = obj.get(HOME_PROP)
        if key is None:
            key = _home_key(obj, chains, wrapper, polymer)
        if key not in chains:
            if PIECE_PROP in obj:
                del obj[PIECE_PROP]
            continue
        obj[HOME_PROP] = key
        pieces = chains[key]
        obj[PIECE_PROP] = (pieces[0] if len(pieces) == 1
                           else polymer().touched_most(obj, pieces)).object
    _follow_puppets(wrapper, groups)


def _follow_puppets(wrapper, groups) -> None:
    """Parent each group object where :func:`follow_chains` says."""
    from .puppets import controllers

    protein = wrapper.molecule.object
    held = controllers()
    puppet_of = {member: name for name, members in held.items() for member in members}
    ids = row_ids(wrapper.identifier, groups)
    for objects in groups.values():
        for obj in objects:
            piece = obj.get(PIECE_PROP) if is_ligand(obj) else None
            piece = piece if piece is not None else protein
            own = bpy.data.objects.get(puppet_of.get(ids[obj.name], ""))
            carrier = piece.parent if piece.parent is not None and piece.parent.name in held else None
            if own is not None:
                home = piece if carrier == own else own
            else:
                home = protein if carrier is not None else piece
            if obj.parent != home:
                attach(obj, home)


def release_ligands(wrapper, obj) -> None:
    """Hand a domain object's ligands to the protein, before that object goes.
    :func:`follow_chains` gives them to the domains that replace it."""
    for ligand in ligands_on(obj):
        attach(ligand, wrapper.molecule.object)


def part_with(wrapper, domain_id) -> None:
    """Before the user's deletion of a domain: its ligands go to what is left of
    its chain, and with the last of the chain they are deleted."""
    pieces = dict(_domains(wrapper))
    domain = pieces.pop(domain_id, None)
    if domain is None:
        return
    key = _chain_key(domain_id, domain)
    if any(_chain_key(other, piece) == key for other, piece in pieces.items()):
        release_ligands(wrapper, domain.object)
        return
    for ligand in ligands_listed_under(domain.object):
        delete_ligand(ligand)


def copy_ligands(wrapper, source, domain_id) -> None:
    """Give a copy of the domain ``source`` copies of the ligands that follow it.

    Both domains turn about the same atoms, so what places a ligand on the one
    places its copy on the other.
    """
    from .assembly import realize_object_copy
    from .model_morphsets import world_matrix

    domain = wrapper.domains[domain_id]
    for ligand in ligands_listed_under(source.object):
        ligands = group_objects(wrapper).get(LIGAND, [])
        name = ligand_name(ligand)
        if ligand.get(COPY_PROP):
            name = re.sub(r" \(\d+\)$", "", name)
        copy = realize_object_copy(ligand, _tree(ligand), ligand.matrix_world, 0)
        _tree(copy).animation_data_clear()
        copy[COPY_PROP] = 1 + max(int(o.get(COPY_PROP, 0)) for o in ligands
                                  if o[LIGAND_PROP] == ligand[LIGAND_PROP])
        copy[NAME_PROP] = unique_name(name, {ligand_name(o) for o in ligands})
        copy[HOME_PROP] = _chain_key(domain_id, domain)
        copy[PIECE_PROP] = domain.object
        copy.name = f"{wrapper.molecule.object.name} {copy[NAME_PROP]}"
        _tree(copy).name = f"{copy.name}_nodes"
        copy.parent = domain.object
        # It rides on the copy: where a puppet holds the ligand, the copy stands
        # to the copy of the chain as the ligand stands to the chain.
        copy.matrix_parent_inverse = (
            ligand.matrix_parent_inverse.copy() if ligand.parent == source.object
            else world_matrix(source.object).inverted() @ world_matrix(ligand.parent)
            @ ligand.matrix_parent_inverse)
        copy.matrix_basis = ligand.matrix_basis.copy()
        set_visible(copy, is_visible(ligand))
        copy.select_set(False)


def counterparts(source, target):
    """[(ligand of ``source``, the same of ``target``)], of two proteins or of
    the objects of a domain and its copy."""
    if isinstance(source, bpy.types.Object):
        mine = {obj[LIGAND_PROP]: obj for obj in ligands_on(target)}
        return [(obj, mine[obj[LIGAND_PROP]]) for obj in ligands_on(source)
                if obj[LIGAND_PROP] in mine]
    mine = {_identity(obj): obj for obj in group_objects(target).get(LIGAND, [])}
    return [(obj, mine[_identity(obj)]) for obj in group_objects(source).get(LIGAND, [])
            if _identity(obj) in mine]


def stand(pairs, places) -> None:
    """Put the second ligand of each pair at the first's of ``places``: world
    matrices by the first's name."""
    from .model_morphsets import world_matrix

    for original, obj in pairs:
        if original.name in places:
            frame = world_matrix(obj.parent) @ obj.matrix_parent_inverse
            obj.matrix_basis = frame.inverted() @ places[original.name]


def _identity(obj):
    """What a ligand and its counterpart in a copy of the protein have in common."""
    return obj.get(LIGAND_PROP), obj.get(COPY_PROP, 0)


def _orphaned(obj) -> bool:
    """Whether what a group object rides on, or the chain's object a ligand is
    listed under while a puppet holds it, was deleted in the viewport."""
    if obj.parent is None or not obj.parent.users_collection:
        return True
    piece = obj.get(PIECE_PROP)
    return piece is not None and not piece.users_collection


def settle_orphans(wrappers) -> bool:
    """Look after the group objects whose chain's object, or whose puppet's
    controller, was deleted in the viewport: a ligand goes with its chain, or to
    what is left of it; ions and water go back to their protein. ``wrappers`` by
    identifier. Returns whether there were any."""
    orphans = [obj for obj in bpy.data.objects
               if kind_of(obj) is not None and obj.get(OWNER_PROP) in wrappers
               and (HOME_PROP in obj or not is_ligand(obj))
               and obj.users_collection and _orphaned(obj)]
    by_owner = {}
    for obj in orphans:
        by_owner.setdefault(obj[OWNER_PROP], []).append(obj)
    for owner, objects in by_owner.items():
        wrapper = wrappers[owner]
        homes = {_chain_key(domain_id, domain) for domain_id, domain in _domains(wrapper)}
        for obj in objects:
            if not is_ligand(obj) or obj[HOME_PROP] in homes:
                attach(obj, wrapper.molecule.object)
            else:
                delete_ligand(obj)
        follow_chains(wrapper)
    return bool(orphans)


def _parent_material(wrapper):
    try:
        style = wrapper.get_main_style_node()
    except Exception:
        style = None
    if style is not None and "Material" in style.inputs:
        return style.inputs["Material"].default_value
    return None


#: Keeps a ligand's atoms and drops the rest of the protein's, so that what is
#: drawn costs what one ligand costs.
KEEP_NODE = "PB Group Keep"


def _build_group_tree(tree, kind, material, style_name=None, ligand=None):
    from ..utils.molecularnodes.blender import nodes
    from . import domain_space

    _key, label, fallback, carbon, _icon = KINDS[kind]
    style_name = style_name or fallback

    for node in list(tree.nodes):
        if node.bl_idname not in ('NodeGroupInput', 'NodeGroupOutput'):
            tree.nodes.remove(node)
    tree.links.clear()

    group_in = nodes.get_input(tree)
    group_out = nodes.get_output(tree)
    group_in.location = (-900, 0)
    group_out.location = (500, 0)

    color = nodes.add_custom(tree, "Color Common", location=[-700, -200])
    color.node_tree = color.node_tree.copy()
    color.node_tree.name = f"Color Common_{tree.name}"
    if "Carbon" in color.inputs:
        color.inputs["Carbon"].default_value = carbon
    color.name = "PB Group Color"

    set_color = nodes.add_custom(tree, "Set Color", location=[-450, 0])
    set_color.name = "PB Group Set Color"

    style = nodes.add_custom(tree, style_name, location=[100, 0])
    style.name = "PB Group Style"

    if ligand is None:
        _named_int(tree, "PB Group Attr")
        _compare_int(tree, "PB Group Select", 'EQUAL', kind)
    else:
        _named_int(tree, "PB Group Attr", LIGAND_ATTRIBUTE)
        _compare_int(tree, "PB Group Select", 'EQUAL', ligand)
        keep = tree.nodes.new("GeometryNodeSeparateGeometry")
        keep.name = KEEP_NODE
        keep.domain = 'POINT'
        keep.location = (-600, 0)

    # Re-resolve everything by name now that all nodes exist.
    group_in = nodes.get_input(tree)
    group_out = nodes.get_output(tree)
    color = tree.nodes["PB Group Color"]
    set_color = tree.nodes["PB Group Set Color"]
    style = tree.nodes["PB Group Style"]
    attr = tree.nodes["PB Group Attr"]
    select = tree.nodes["PB Group Select"]
    attr.location = (-250, -260)
    select.location = (-80, -260)

    link = tree.links.new
    keep = tree.nodes.get(KEEP_NODE)
    if keep is None:
        link(group_in.outputs["Atoms"], set_color.inputs["Atoms"])
    else:
        link(group_in.outputs["Atoms"], keep.inputs["Geometry"])
        link(select.outputs["Result"], keep.inputs["Selection"])
        link(keep.outputs["Selection"], set_color.inputs["Atoms"])
    link(color.outputs["Color"], set_color.inputs["Color"])
    link(set_color.outputs["Atoms"], style.inputs["Atoms"])
    link(_attribute_socket(attr), _int_compare_input(select))
    link(select.outputs["Result"], style.inputs["Selection"])
    link(style.outputs[0], group_out.inputs["Geometry"])

    if material is not None and "Material" in style.inputs:
        style.inputs["Material"].default_value = material
    _tune_style(style)

    size = tree.nodes.new('ShaderNodeValue')
    size.name = SIZE_NODE
    size.label = "Size"
    size.location = (-250, 260)
    tree.nodes[SIZE_NODE].outputs[0].default_value = 1.0
    _wire_size(tree, kind)

    domain_space.ensure_pivot_input(tree)


def _water_mesh(wrapper) -> Optional[bpy.types.Mesh]:
    """A mesh of the structure's waters alone, in the protein's own coordinates,
    or None if it has none."""
    import biotite.structure as struc
    from ..utils.molecularnodes.entities.molecule.molecule import _create_object

    array = getattr(wrapper, "working_array", None)
    if array is None:
        return None
    water = struc.filter_solvent(array) & ~polymer_mask(array)
    if not water.any():
        return None
    obj, _frames = _create_object(
        array=array[water], name=f"{wrapper.molecule.object.name} Water", style=None)
    mesh = obj.data
    bpy.data.objects.remove(obj, do_unlink=True)
    attr = mesh.attributes.new(ATTRIBUTE, 'INT', 'POINT')
    attr.data.foreach_set("value", np.full(len(mesh.vertices), WATER, dtype=np.int32))
    # MolecularNodes numbers the chains of whatever atoms it is given, so the
    # waters' numbers are not the protein's, and an assembly of some chains
    # would draw another chain's waters.
    numbers = {name: i for i, name in enumerate(_chain_names(array))}
    chain = np.array([numbers[c] for c in array.chain_id[water]], dtype=np.int32)
    mesh.attributes["chain_id"].data.foreach_set("value", chain)
    return mesh


def _chain_names(array) -> List[str]:
    """Chain ids in the order their numbers run: the protein mesh's, then those
    of waters that have a chain of their own."""
    import biotite.structure as struc
    dry = [str(c) for c in np.unique(array.chain_id[~struc.filter_solvent(array)])]
    return dry + [str(c) for c in np.unique(array.chain_id) if str(c) not in dry]


def _create_group_object(wrapper, kind, material, mesh=None, ligand=None, like=None):
    """An object drawing the protein's atoms of ``kind``, or one ``ligand``.

    ``like`` is another ligand's object, whose node tree is copied: a structure
    can have hundreds of ligands, and building a tree takes far longer.
    """
    from . import domain_space

    parent = wrapper.molecule.object
    parent_mod = parent.modifiers.get("MolecularNodes")
    if parent_mod is None or parent_mod.node_group is None:
        return None
    key, label, _style, _carbon, _icon = KINDS[kind]

    # Share the protein's mesh, like a domain does: positions written to the
    # protein (conformations, morphs) move the ligands with it for free. Water
    # brings a mesh of its own.
    obj = parent.copy()
    if mesh is not None:
        obj.data = mesh
        array = getattr(wrapper, "working_array", None)
        if array is not None:
            obj["chain_ids"] = _chain_names(array)
    if hasattr(obj, 'pb_conformations'):
        obj.pb_conformations.states.clear()
    # It follows the protein as its child. Moved by the protein's own animation
    # and constraints as well, it would move twice as far.
    obj.animation_data_clear()
    obj.constraints.clear()
    for prop in list(obj.keys()):
        if prop.startswith("pb_") and prop not in (GROUP_PROP, OWNER_PROP):
            del obj[prop]
    obj.name = f"{parent.name} {ligand.name if ligand is not None else label}"
    obj[GROUP_PROP] = key
    obj[OWNER_PROP] = wrapper.identifier
    if ligand is not None:
        obj[LIGAND_PROP] = ligand.number
        if ligand.copy:
            obj[COPY_PROP] = ligand.copy
        obj[NAME_PROP] = ligand.name
        obj[INFO_PROP] = ligand.info
        obj[ELEMENTS_PROP] = sorted(elements(obj))

    collection = parent.users_collection[0] if parent.users_collection else bpy.context.scene.collection
    collection.objects.link(obj)

    for mod in list(obj.modifiers):
        obj.modifiers.remove(mod)
    tree = (_tree(like) if like is not None else parent_mod.node_group).copy()
    tree.name = f"{obj.name}_nodes"
    mod = obj.modifiers.new(name="DomainNodes", type='NODES')
    mod.node_group = tree
    if like is not None:
        _compare_int(tree, "PB Group Select", 'EQUAL', ligand.number)
    else:
        _build_group_tree(tree, kind, material, import_style(wrapper, kind),
                          ligand.number if ligand is not None else None)
        if ligand is not None:
            # Its ligands' trees share the one color group; the color itself
            # is each tree's own.
            tree.nodes[COLOR_NODE].node_tree.name = f"Color Common_{parent.name} {label}"
    if kind != LIGAND or not has_carbon(obj):
        # By element draws nothing in the color its swatch shows.
        set_color(obj, KINDS[kind][3], element=False)

    obj.matrix_world = parent.matrix_world.copy()
    obj.parent = parent
    obj.matrix_parent_inverse = parent.matrix_world.inverted()
    domain_space.copy_pivot(parent, obj)
    if ligand is not None:
        # Each turns about its own middle, not its protein's.
        co = np.zeros(len(obj.data.vertices) * 3, dtype=np.float32)
        obj.data.vertices.foreach_get("co", co)
        center = co.reshape(-1, 3)[ligand.atoms].mean(axis=0)
        domain_space.set_pivot_world(obj, domain_space.local_to_world(obj, center))
    obj.select_set(False)
    return obj


# ---------------------------------------------------------------------------
# Shown or not: the checkboxes in the protein's pencil
#
# A Switch on the group's own node tree, not the object's hide flags. An
# object Blender hides is not evaluated, so an assembly built or realized
# meanwhile would read a stale position off it; the eye's keyframes drive
# hide_viewport and would bring an unticked group back; and Alt+H would too.
# Off, the style behind the Switch is never evaluated, so it costs nothing.
# ---------------------------------------------------------------------------

SHOW_NODE = "PB Group Show"


def _show_switch(tree):
    """The Switch the group's geometry passes through, added if missing."""
    if tree.nodes.get(SHOW_NODE) is None:
        node = tree.nodes.new("GeometryNodeSwitch")
        node.name = SHOW_NODE
        node.label = "Shown"
        node.input_type = 'GEOMETRY'
        # nodes.new() can leave earlier node pointers stale: resolve by name.
        style = tree.nodes[STYLE_NODE]
        switch = tree.nodes[SHOW_NODE]
        switch.location = (style.location.x + 220, style.location.y)
        switch.inputs["Switch"].default_value = True
        fed = [link.to_socket for link in style.outputs[0].links]
        for link in list(style.outputs[0].links):
            tree.links.remove(link)
        tree.links.new(style.outputs[0], switch.inputs["True"])
        for socket in fed:
            tree.links.new(switch.outputs[0], socket)
    return tree.nodes[SHOW_NODE]


def is_shown(obj) -> bool:
    """Whether the group's kind is ticked in its protein's pencil."""
    tree = _tree(obj)
    switch = tree.nodes.get(SHOW_NODE) if tree is not None else None
    return switch is None or bool(switch.inputs["Switch"].default_value)


def _realized_copies(obj):
    return [o for o in bpy.data.objects if o.get(COPY_OF_PROP) == obj]


def realize_copies(obj, placements, replaced) -> List[bpy.types.Object]:
    """Stand a plain object at each placement an assembly drew the group at.

    ``placements`` are ``(matrix relative to the group's own, chain or None)``;
    ``replaced`` says the group itself is not one of them. Unticked, nothing is
    drawn, so nothing is made until it is ticked. Returns what was made.
    """
    obj[PENDING_PROP] = json.dumps(json.loads(obj.get(PENDING_PROP, "[]")) + [
        [[list(row) for row in matrix], None if chain is None else int(chain)]
        for matrix, chain in placements])
    if replaced:
        obj[REPLACED_PROP] = True
    made = _make_pending_copies(obj) if is_shown(obj) else []
    if replaced:
        obj.hide_render = True      # as Realize hides a replaced chain
        obj.hide_set(True)
    return made


def _make_pending_copies(obj) -> List[bpy.types.Object]:
    from mathutils import Matrix
    from .assembly import realize_object_copy

    pending = json.loads(obj.get(PENDING_PROP, "[]"))
    if PENDING_PROP in obj:
        del obj[PENDING_PROP]
    made = []
    for index, (matrix, chain) in enumerate(pending):
        copy = realize_object_copy(
            obj, _tree(obj), obj.matrix_world @ Matrix(matrix), index, chain)
        # Placed beside the group under the same parent: a replaced group is
        # hidden, and Blender leaves a hidden object's world matrix behind.
        copy.matrix_basis = obj.matrix_basis @ Matrix(matrix)
        # A copy is not the protein's own group object.
        for key in (GROUP_PROP, OWNER_PROP, REPLACED_PROP):
            if key in copy:
                del copy[key]
        copy[COPY_OF_PROP] = obj
        made.append(copy)
    return made


def set_shown(obj, shown) -> None:
    """Tick or untick a group. Unticked, it keeps its look and its keys."""
    if shown and PENDING_PROP in obj:
        for copy in _make_pending_copies(obj):
            set_visible(copy, True)     # its group may be hidden: replaced
    for target in [obj, *_realized_copies(obj)]:
        tree = _tree(target)
        if tree is None:
            continue
        _show_switch(tree).inputs["Switch"].default_value = bool(shown)
        # Nothing is drawn, so nothing should be box-selected either.
        target.hide_select = not shown
        if not shown and target.name in bpy.context.view_layer.objects:
            target.select_set(False)
    # Ticking is asking to see it, whatever the eye was left on - unless the
    # eye is keyed, when the keys decide, or its realized copies stand in for it.
    if shown and not obj.get(REPLACED_PROP) and not _visibility_is_keyed(obj):
        set_visible(obj, True)


def _visibility_is_keyed(obj) -> bool:
    from ..utils.animation import get_fcurves_from_action
    ad = obj.animation_data
    if not ad or not ad.action:
        return False
    return any(fcurve.data_path == "hide_viewport"
               for fcurve in get_fcurves_from_action(ad.action, ad))


# ---------------------------------------------------------------------------
# Appearance: representation, color, size
#
# Edited from the pencil on a group's outliner row (operators/hetero_edit.py)
# and keyed from Create Keyframe. Everything lives on the group's own node
# tree, under fixed node names, so a key's data path stays valid whatever
# style is swapped in later.
# ---------------------------------------------------------------------------

STYLE_NODE = "PB Group Style"
COLOR_NODE = "PB Group Color"          # Color Common: colors by element
SET_COLOR_NODE = "PB Group Set Color"
SOLID_NODE = "PB Group Solid"          # Combine Color: one color for all atoms
SIZE_NODE = "PB Group Size"            # Value: 1.0 = the style's own size
_SIZE_PREFIX = "PB Group Size x "

# Which representations make sense for each kind. Cartoon and Ribbon follow a
# protein backbone a ligand or an ion does not have, and draw nothing; every
# other style draws something for all of them (a lone ion as a sphere).
_DRAWABLE = ('ball_and_stick', 'sticks', 'spheres', 'surface')
STYLES_FOR_KIND = {LIGAND: _DRAWABLE, ION: _DRAWABLE, WATER: _DRAWABLE}


def import_style(wrapper, kind) -> str:
    """The style node a new group is drawn with: its protein's, so a protein
    imported as Surface gets surface ligands too, unless that style draws
    nothing for the group (Cartoon, Ribbon), when the kind's own default is
    used."""
    from .visual_style import STYLE_TREES
    style = getattr(wrapper, "style", None)
    if style in STYLES_FOR_KIND[kind]:
        return STYLE_TREES[style]
    return KINDS[kind][2]

# The style inputs that set how big a style draws, scaled together by Size.
_SIZE_SOCKETS = {
    "Style Spheres": ("Sphere Radii",),
    "Style Ball and Stick": ("Sphere Radii", "Bond Radius"),
    "Style Sticks": ("Radius",),
    "Style Surface": ("Scale Radii",),
}


def kind_of(obj) -> Optional[int]:
    """LIGAND / ION / WATER for a group object, None for anything else."""
    if obj is None:
        return None
    return KIND_BY_KEY.get(obj.get(GROUP_PROP))


def _tree(obj):
    mod = obj.modifiers.get("DomainNodes") if obj is not None else None
    return mod.node_group if mod is not None else None


def _style_tree_name(style_node) -> Optional[str]:
    tree = getattr(style_node, "node_tree", None)
    if tree is None:
        return None
    return next((name for name in _SIZE_SOCKETS if name in tree.name), tree.name)


def _tune_style(style_node):
    """Settings every group style gets, whichever style was swapped in.

    Point-cloud spheres render as faceted diamonds in EEVEE at the few atoms an
    ion group has; real mesh spheres cost nothing at that size.
    """
    inputs = style_node.inputs
    if "Sphere As Mesh" in inputs:
        inputs["Sphere As Mesh"].default_value = True
    if "Sphere Subdivisions" in inputs:
        inputs["Sphere Subdivisions"].default_value = 3


def _base_size(style_node, socket_name, kind) -> float:
    """What a size socket would be at Size 1.0: the style's own default.

    Water drawn at full van der Waals size buries the protein under a shell of
    spheres, so its spheres start at a crystal-bead size instead.
    """
    if kind == WATER and socket_name == "Sphere Radii":
        return _WATER_SPHERE_SCALE
    for item in style_node.node_tree.interface.items_tree:
        if (item.item_type == 'SOCKET' and item.in_out == 'INPUT'
                and item.name == socket_name):
            return float(item.default_value)
    return 1.0


def _wire_size(tree, kind):
    """Feed the Size value, times each size input's default, into the style.

    Rebuilt after every style swap: the inputs that set a style's size differ
    from style to style, but the Size node (and any keys on it) stays put.
    """
    for node in [n for n in tree.nodes if n.name.startswith(_SIZE_PREFIX)]:
        tree.nodes.remove(node)
    style = tree.nodes.get(STYLE_NODE)
    if style is None or tree.nodes.get(SIZE_NODE) is None:
        return
    names = [name for name in _SIZE_SOCKETS.get(_style_tree_name(style), ())
             if name in style.inputs]
    bases = {name: _base_size(style, name, kind) for name in names}
    for index, name in enumerate(names):
        node = tree.nodes.new('ShaderNodeMath')
        node.name = _SIZE_PREFIX + name
        node.operation = 'MULTIPLY'
        node.location = (-80, 300 + 120 * index)
    # nodes.new() can leave earlier node pointers stale: resolve by name.
    style = tree.nodes[STYLE_NODE]
    size = tree.nodes[SIZE_NODE]
    for name in names:
        node = tree.nodes[_SIZE_PREFIX + name]
        node.inputs[0].default_value = bases[name]
        tree.links.new(size.outputs[0], node.inputs[1])
        tree.links.new(node.outputs[0], style.inputs[name])


def get_style(obj) -> Optional[str]:
    from .visual_style import get_object_style
    return get_object_style(obj)


def set_style(obj, style) -> bool:
    """Draw a group object in ``style`` (one of :data:`STYLES_FOR_KIND`)."""
    from . import visual_style
    from ..utils.molecularnodes.blender import nodes

    kind = kind_of(obj)
    tree = _tree(obj)
    if kind is None or tree is None or style not in STYLES_FOR_KIND[kind]:
        return False
    node = tree.nodes.get(STYLE_NODE)
    if node is None:
        return False
    if get_style(obj) == style:
        return True
    material = (node.inputs["Material"].default_value
                if "Material" in node.inputs else None)
    visual_style.style_tree(style)
    nodes.swap(node, visual_style.STYLE_TREES[style])

    # swap() puts a new node in the old one's place, under a new name.
    node = tree.nodes.get(STYLE_NODE) or next(
        n for n in tree.nodes
        if n.type == 'GROUP' and n.node_tree is not None
        and n.node_tree.name.startswith("Style "))
    node.name = STYLE_NODE
    node = tree.nodes[STYLE_NODE]
    select = tree.nodes.get("PB Group Select")
    if select is not None and not node.inputs["Selection"].is_linked:
        tree.links.new(select.outputs["Result"], node.inputs["Selection"])
    if material is not None and "Material" in node.inputs:
        node.inputs["Material"].default_value = material
    _tune_style(node)
    _wire_size(tree, kind)
    obj.data.update_tag()
    return True


def _solid_node(tree, create=False):
    node = tree.nodes.get(SOLID_NODE)
    if node is None and create:
        node = tree.nodes.new('FunctionNodeCombineColor')
        node.name = SOLID_NODE
        node.mode = 'RGB'
        node.location = (-700, 120)
        node = tree.nodes[SOLID_NODE]
    return node


def _set_color_input(tree):
    set_color = tree.nodes.get(SET_COLOR_NODE)
    if set_color is None:
        return None
    return next((s for s in set_color.inputs if s.name == "Color"), None)


def elements(obj) -> set:
    """Atomic numbers of the group's own atoms."""
    if ELEMENTS_PROP in obj:
        return set(obj[ELEMENTS_PROP])
    own = own_atoms(obj)
    attr = obj.data.attributes.get("atomic_number") if own is not None else None
    if attr is None:
        return set()
    values = np.zeros(len(own), dtype=np.int32)
    attr.data.foreach_get("value", values)
    return {int(z) for z in np.unique(values[own])}


def has_carbon(obj) -> bool:
    """Whether coloring by element draws any atom in the group's own color."""
    return CARBON in elements(obj)


def shows_its_color(obj) -> bool:
    """Whether the group's color is one it is drawn in. Colored by element it
    is its carbons' color, and water and most ions have none."""
    return not by_element(obj) or has_carbon(obj)


def swatch_color(obj):
    """The color a swatch shows for a group, or None if it is drawn in no one."""
    return get_color(obj) if shows_its_color(obj) else None


def by_element(obj) -> bool:
    """True while the group is colored by element (carbon in its own color)."""
    tree = _tree(obj)
    socket = _set_color_input(tree) if tree is not None else None
    if socket is None or not socket.is_linked:
        return True
    return socket.links[0].from_node.name != SOLID_NODE


def get_color(obj):
    """The group's color: its carbon color by element, or its solid color."""
    tree = _tree(obj)
    if tree is None:
        return None
    if by_element(obj):
        node = tree.nodes.get(COLOR_NODE)
        if node is None or "Carbon" not in node.inputs:
            return None
        return tuple(node.inputs["Carbon"].default_value)
    solid = _solid_node(tree)
    return tuple(solid.inputs[c].default_value for c in ("Red", "Green", "Blue")) + (1.0,)


def color_sockets(obj):
    """The sockets that hold the color the group is drawn in now - the ones a
    color keyframe goes on."""
    tree = _tree(obj)
    if tree is None:
        return []
    if by_element(obj):
        node = tree.nodes.get(COLOR_NODE)
        return ([node.inputs["Carbon"]] if node is not None and "Carbon" in node.inputs
                and has_carbon(obj) else [])
    solid = _solid_node(tree)
    return [solid.inputs[c] for c in ("Red", "Green", "Blue")] if solid is not None else []


def set_color(obj, color, element: Optional[bool] = None) -> bool:
    """Color a group object.

    By element, ``color`` becomes the carbon color and every other element keeps
    its own (nitrogen blue, oxygen red, ...), the usual way to show a ligand.
    Otherwise every atom is drawn in ``color``. ``element=None`` keeps the
    current mode, unless by element there is no carbon to take the color.
    """
    tree = _tree(obj)
    if tree is None:
        return False
    if element is None:
        element = by_element(obj) and has_carbon(obj)
    socket = _set_color_input(tree)
    if socket is None:
        return False
    rgba = tuple(color) + (1.0,) * (4 - len(color))
    if element:
        node = tree.nodes.get(COLOR_NODE)
        if node is None:
            return False
        if "Carbon" in node.inputs:
            node.inputs["Carbon"].default_value = rgba[:4]
        source = node.outputs["Color"]
    else:
        solid = _solid_node(tree, create=True)
        for channel, value in zip(("Red", "Green", "Blue"), rgba):
            solid.inputs[channel].default_value = value
        source = solid.outputs["Color"]
    socket = _set_color_input(tree)
    if not socket.is_linked or socket.links[0].from_socket != source:
        for link in list(socket.links):
            tree.links.remove(link)
        tree.links.new(source, socket)
    obj.data.update_tag()
    return True


def get_size(obj) -> float:
    tree = _tree(obj)
    node = tree.nodes.get(SIZE_NODE) if tree is not None else None
    return float(node.outputs[0].default_value) if node is not None else 1.0


def set_size(obj, factor) -> bool:
    """Scale the group's spheres and bonds; 1.0 is the style's own size."""
    tree = _tree(obj)
    node = tree.nodes.get(SIZE_NODE) if tree is not None else None
    if node is None:
        return False
    node.outputs[0].default_value = max(0.0, float(factor))
    obj.data.update_tag()
    return True


# ---------------------------------------------------------------------------
# Visibility and keyframes
#
# The outliner eye normally hides an object for the view layer (hide_set),
# which Blender cannot animate. A group also sets ``hide_viewport`` and
# ``hide_render``, which it can, so whatever the eye shows is what a
# visibility key records. Keying hands the state over to hide_viewport alone,
# so scrubbing back to a visible key shows the group again.
# ---------------------------------------------------------------------------

def is_visible(obj, view_layer=None) -> bool:
    try:
        hidden = obj.hide_get(view_layer=view_layer) if view_layer else obj.hide_get()
    except RuntimeError:
        hidden = False
    return not (hidden or obj.hide_viewport)


def set_visible(obj, visible, view_layer=None) -> None:
    try:
        if view_layer is not None:
            obj.hide_set(not visible, view_layer=view_layer)
        else:
            obj.hide_set(not visible)
    except RuntimeError:
        pass
    obj.hide_viewport = not visible
    obj.hide_render = not visible


def _size_socket(obj):
    tree = _tree(obj)
    node = tree.nodes.get(SIZE_NODE) if tree is not None else None
    return node.outputs[0] if node is not None else None


def keyframe(obj, frame, *, visibility=False, color=False, size=False) -> int:
    """Key the chosen channels of a group object at ``frame``; returns how
    many channels were keyed."""
    keyed = 0
    if visibility:
        hidden = not is_visible(obj)
        try:
            obj.hide_set(False)
        except RuntimeError:
            pass
        obj.hide_viewport = obj.hide_render = hidden
        obj.keyframe_insert("hide_viewport", frame=frame)
        obj.keyframe_insert("hide_render", frame=frame)
        keyed += 1
    if color:
        from ..utils.animation import keyframe_color_properties
        keyed += keyframe_color_properties(obj, frame)
    if size:
        socket = _size_socket(obj)
        if socket is not None:
            socket.keyframe_insert("default_value", frame=frame)
            keyed += 1
    return keyed


def delete_keyframes(obj, frame, *, visibility=True, color=True, size=True) -> None:
    """Remove a group's visibility / color / size keys at ``frame``."""
    targets = []
    if visibility:
        targets += [(obj, "hide_viewport"), (obj, "hide_render")]
    tree = _tree(obj)
    if color and tree is not None:
        # The active inputs may carry a pose fade. Its generated endpoints
        # belong to the starting key, even on a frame with other channels.
        from ..utils.animation import remove_color_keyframes
        remove_color_keyframes(obj, frame)
        # Also clear old keys left behind by a change of coloring mode.
        node = tree.nodes.get(COLOR_NODE)
        if not by_element(obj) and node is not None and "Carbon" in node.inputs:
            targets.append((node.inputs["Carbon"], "default_value"))
        solid = _solid_node(tree)
        if by_element(obj) and solid is not None:
            targets += [(solid.inputs[c], "default_value") for c in ("Red", "Green", "Blue")]
    if size:
        socket = _size_socket(obj)
        if socket is not None:
            targets.append((socket, "default_value"))
    for owner, path in targets:
        try:
            owner.keyframe_delete(path, frame=frame)
        except RuntimeError:
            pass   # nothing keyed there


def keyed_frames(obj) -> set:
    """Frames with a visibility, color, size or transform key on the group."""
    from ..utils.animation import get_fcurves_from_action
    frames = set()
    tree = _tree(obj)
    for owner in (obj, tree):
        ad = getattr(owner, "animation_data", None) if owner is not None else None
        if not ad or not ad.action:
            continue
        for fcurve in get_fcurves_from_action(ad.action, ad):
            if owner != obj and "PB Group" not in fcurve.data_path:
                continue
            frames.update(int(round(k.co[0])) for k in fcurve.keyframe_points
                          if k.type not in {'JITTER', 'GENERATED'})
    return frames


def create(wrapper, source=None, domains=None) -> List[bpy.types.Object]:
    """Classify the protein's atoms and give each ligand, the ions and the water
    an object.

    Call after the protein's domain infrastructure exists. Does nothing for a
    structure with no polymer at all (a lone ligand keeps its current look),
    and nothing for kinds the structure doesn't have. Ligands start ticked, ions
    and water do not; a copy of the protein ``source`` starts as ``source``
    looks, with the ligands it still has, each on the copy of its chain:
    ``domains`` gives the copy's domain id for each of the source's.
    """
    # A copy's mesh carries the source's classes. Once the file was reopened the
    # atoms it was classified from are gone, and there is no polymer to find.
    groups = mesh_groups(wrapper.molecule.object) if source is not None else None
    if groups is None:
        groups = write_attribute(wrapper)
    if groups is None or not np.any(groups == POLYMER):
        return []
    existing = group_objects(wrapper)
    originals = group_objects(source) if source is not None else {}
    present = {kind for kind in KINDS if np.any(groups == kind)}
    if present:
        install_parent_mask(wrapper)
    material = _parent_material(wrapper)
    created = []

    def add(kind, **kwargs):
        obj = _create_group_object(wrapper, kind, material, **kwargs)
        if obj is not None:
            set_shown(obj, kind == LIGAND)
            created.append(obj)
        return obj

    if LIGAND in present and LIGAND not in existing:
        first = None
        for ligand in _ligands_to_make(wrapper, groups, source, originals.get(LIGAND, [])):
            obj = add(LIGAND, ligand=ligand, like=first)
            first = first or obj
    if ION in present and ION not in existing:
        add(ION)
    if WATER not in existing:
        donor = originals.get(WATER)
        water = donor[0].data if donor else _water_mesh(wrapper)
        if water is not None or WATER in present:
            add(WATER, mesh=water)

    if source is not None:
        _copy_appearance(source, wrapper, domains or {})
    follow_chains(wrapper)
    return created


def _ligands_to_make(wrapper, groups, source, originals):
    """The ligands a protein gets an object for; None is one for them all."""
    if source is None:
        return write_ligands(wrapper, groups)
    # A copy: its mesh was copied with the source's numbers on it, and whatever
    # was renamed or deleted there is renamed or gone here.
    made = []
    for obj in originals:
        own = own_atoms(obj)
        if not is_ligand(obj):
            made.append(None)
        elif own is not None:
            made.append(Ligand(int(obj[LIGAND_PROP]), ligand_name(obj),
                               str(obj.get(INFO_PROP, "")), np.flatnonzero(own),
                               int(obj.get(COPY_PROP, 0))))
    return made


def _copy_appearance(source, target, domains) -> None:
    """Draw ``target``'s groups as ``source``'s are: ticks, eye, look, place."""
    from . import domain_space

    held = {domain.object.name: domain_id for domain_id, domain in _domains(source)}
    originals = {(kind, _identity(obj)): obj
                 for kind, objects in group_objects(source).items() for obj in objects}
    for kind, objects in group_objects(target).items():
        for obj in objects:
            original = originals.get((kind, _identity(obj)))
            if original is None:
                continue
            style = get_style(original)
            if style is not None:
                set_style(obj, style)
            color = get_color(original)
            if color is not None:
                set_color(obj, color, element=by_element(original))
            set_size(obj, get_size(original))
            if is_ligand(original):
                domain_space.copy_pivot(original, obj)
                home = domains.get(held.get(original.parent.name))
                if home in target.domains and target.domains[home].object is not None:
                    # Placed against its chain's copy as it is against the chain.
                    obj.parent = target.domains[home].object
                    obj[HOME_PROP] = _chain_key(home, target.domains[home])
                obj.matrix_parent_inverse = original.matrix_parent_inverse.copy()
                obj.matrix_basis = original.matrix_basis.copy()
            set_shown(obj, is_shown(original))
            set_visible(obj, is_visible(original))


def _delete_object(obj) -> None:
    """Remove a group object with its node tree and whatever it alone used."""
    from . import assembly

    assembly.forget_object(obj)
    trees = [m.node_group for m in obj.modifiers if m.type == 'NODES' and m.node_group]
    mesh = obj.data
    bpy.data.objects.remove(obj, do_unlink=True)
    if mesh.users == 0:     # Water's own; the others share the protein's
        bpy.data.meshes.remove(mesh)
    for tree in trees:
        if tree.users:
            continue
        subs = [n.node_tree for n in tree.nodes if getattr(n, "node_tree", None) is not None
                and n.node_tree.name.startswith("Color Common_")]
        bpy.data.node_groups.remove(tree)
        for sub in subs:
            if sub.users == 0:
                bpy.data.node_groups.remove(sub)


def delete_ligand(obj) -> bool:
    """Delete one ligand, with the copies Realize Copies made of it."""
    if not is_ligand(obj):
        return False
    for copy in _realized_copies(obj):
        _delete_object(copy)
    _delete_object(obj)
    return True


def rename(wrapper, obj, name) -> str:
    """Call a ligand ``name``, or ``name (2)`` if another of its protein's is
    called that. An empty name changes nothing. Returns what it is called."""
    name = " ".join(name.split())
    if not name or name == ligand_name(obj):
        return ligand_name(obj)
    others = {ligand_name(o) for o in group_objects(wrapper).get(LIGAND, []) if o != obj}
    obj[NAME_PROP] = unique_name(name, others)
    obj.name = f"{wrapper.molecule.object.name} {obj[NAME_PROP]}"
    return obj[NAME_PROP]


def remove(wrapper) -> None:
    """Delete a protein's group objects and their node trees."""
    for obj in all_objects(wrapper):
        _delete_object(obj)


def counts(wrapper) -> Dict[int, int]:
    """How many of each kind the protein has, ticked or not (for the outliner's
    and the pencil's labels): its ligands, and its ion and water residues."""
    result = {}
    for kind, objects in sorted(group_objects(wrapper).items()):
        if is_ligand(objects[0]):
            result[kind] = len(objects)
            continue
        own = own_atoms(objects[0])
        if own is None:
            continue
        attrs = objects[0].data.attributes
        chain = np.zeros(len(own), dtype=np.int32)
        res = np.zeros(len(own), dtype=np.int32)
        if "chain_id" in attrs:
            attrs["chain_id"].data.foreach_get("value", chain)
        if "res_id" in attrs:
            attrs["res_id"].data.foreach_get("value", res)
        keys = chain.astype(np.int64) * 10_000_000 + res
        result[kind] = int(len(np.unique(keys[own])))
    return result


def chain_index(obj) -> Optional[int]:
    """The one chain a ligand's atoms are of, as its mesh numbers chains, or
    None if it has several or is no ligand."""
    if not is_ligand(obj) or "chain_id" not in obj.data.attributes:
        return None
    own = own_atoms(obj)
    if own is None or not own.any():
        return None
    chain = np.zeros(len(own), dtype=np.int32)
    obj.data.attributes["chain_id"].data.foreach_get("value", chain)
    found = np.unique(chain[own])
    return int(found[0]) if len(found) == 1 else None


def polymer_chain_ids(obj) -> Optional[set]:
    """Integer chain ids that contain polymer atoms, or None without pb_group."""
    groups = mesh_groups(obj)
    if groups is None or "chain_id" not in obj.data.attributes:
        return None
    chain = np.zeros(len(groups), dtype=np.int32)
    obj.data.attributes["chain_id"].data.foreach_get("value", chain)
    return set(int(c) for c in np.unique(chain[groups == POLYMER]))
