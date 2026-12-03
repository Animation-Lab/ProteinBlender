"""Sequence-guided superposition, with atom identity independent of residue numbering.

Coordinates are imported atom-mesh coordinates (0.01 Blender units / Angstrom),
not evaluated surfaces or domain poses. Pure numerical functions have no bpy
side effects; dialog analysis can therefore be cancelled without touching data.
"""
from dataclasses import dataclass
import json
import re

import numpy as np

SCALE = .01
IDENTITY_KEY = 'pb_alignment_identity'
AA = dict(zip(
    'ALA ARG ASN ASP CYS GLN GLU GLY HIS ILE LEU LYS MET PHE PRO SER THR TRP TYR VAL'.split(),
    'ARNDCQEGHILKMFPSTWYV'))
AA.update(MSE='M', SEC='C', PYL='K', HYP='P')
BACKBONE = {'N', 'CA', 'C', 'O', 'OXT'}


@dataclass
class AtomIdentity:
    chain: list
    residue: list
    insertion: list
    residue_name: list
    atom_name: list
    element: list

    @classmethod
    def from_array(cls, array):
        return cls(*[getattr(array, attr).tolist() for attr in
                     ('chain_id', 'res_id', 'ins_code', 'res_name', 'atom_name', 'element')])


def _imported_array(molecule):
    import biotite.structure as struc
    array = molecule.working_array
    # PB imports always request del_solvent=True. MN retains the unfiltered
    # AtomArray on its Python molecule, while its mesh contains the filtered one.
    if array is not None and len(array) != len(molecule.object.data.vertices):
        array = array[~struc.filter_solvent(array)]
    return array


def store_identity(molecule):
    """Preserve exact identifiers, including insertion codes, across file loads."""
    array = _imported_array(molecule)
    if array is not None and len(array) == len(molecule.object.data.vertices):
        molecule.object.data[IDENTITY_KEY] = json.dumps(
            AtomIdentity.from_array(array).__dict__, separators=(',', ':'))


def read_identity(molecule):
    obj = molecule.object
    saved = obj.data.get(IDENTITY_KEY)
    if saved:
        identity = AtomIdentity(**json.loads(saved))
    else:
        # Existing unsaved scenes predate identity persistence. Their original
        # AtomArray is still complete. A reconstructed minimal wrapper isn't.
        array = _imported_array(molecule)
        if array is None or not np.any(np.asarray(array.atom_name) == 'CA'):
            raise ValueError('Re-import this structure to recover its atom identities.')
        identity = AtomIdentity.from_array(array)
    if any(len(values) != len(obj.data.vertices) for values in identity.__dict__.values()):
        raise ValueError('Atom data has changed. Re-import the structure before aligning.')
    return identity


def positions(obj):
    result = np.empty(len(obj.data.vertices) * 3, dtype=np.float64)
    obj.data.vertices.foreach_get('co', result)
    return result.reshape(-1, 3) / SCALE


def protein_chains(identity):
    """Ordered residues with a genuine amino-acid CA, excluding ions/ligands."""
    residues = {}
    for i, (chain, res, ins, name, atom, element) in enumerate(zip(
            identity.chain, identity.residue, identity.insertion,
            identity.residue_name, identity.atom_name, identity.element)):
        if name not in AA:
            continue
        key = (chain, res, ins)
        residue = residues.setdefault(key, {'key': key, 'name': name, 'atoms': {}})
        if atom in residue['atoms']:
            raise ValueError('Multiple alternate atoms remain. Import one alternate location.')
        residue['atoms'][atom] = i
        if atom == 'CA' and element.upper() == 'C':
            residue['ca'] = i
    chains = {}
    for residue in residues.values():
        if 'ca' in residue:
            chains.setdefault(residue['key'][0], []).append(residue)
    if not chains:
        raise ValueError('No protein alpha carbons found. Choose a protein structure.')
    return chains


def sequence_pair(first, second):
    from biotite.sequence import ProteinSequence
    from biotite.sequence.align import SubstitutionMatrix, align_optimal
    a = ''.join(AA[r['name']] for r in first)
    b = ''.join(AA[r['name']] for r in second)
    if a == b:
        return np.column_stack((np.arange(len(a)), np.arange(len(b)))), 1.0
    # Bound quadratic memory in a popup; large structures can use one chain.
    if len(a) * len(b) > 16_000_000:
        raise ValueError('These chains are too long for interactive matching. Use shorter chains.')
    alignment = align_optimal(ProteinSequence(a), ProteinSequence(b),
                             SubstitutionMatrix.std_protein_matrix(),
                             gap_penalty=(-10, -1), terminal_penalty=False,
                             max_number=1)[0]
    pairs = alignment.trace[np.all(alignment.trace >= 0, axis=1)]
    identity = sum(a[i] == b[j] for i, j in pairs) / max(1, len(pairs))
    return pairs, identity


def rigid_fit(fixed, mobile):
    """Proper Kabsch rotation; never reflects or scales a molecular structure."""
    fixed, mobile = np.asarray(fixed), np.asarray(mobile)
    if len(fixed) < 3 or min(np.linalg.matrix_rank(x - x.mean(0), tol=1e-6)
                             for x in (fixed, mobile)) < 2:
        raise ValueError('At least three non-collinear matched alpha carbons are needed.')
    f, m = fixed.mean(0), mobile.mean(0)
    u, _, vt = np.linalg.svd((mobile - m).T @ (fixed - f))
    correction = np.eye(3)
    correction[-1, -1] = np.linalg.det(u @ vt)
    rotation = u @ correction @ vt
    return rotation, f - m @ rotation


@dataclass
class Match:
    source_indices: np.ndarray
    target_indices: np.ndarray
    start: np.ndarray
    end: np.ndarray
    summary: dict
    source_context: np.ndarray | None = None


def parse_regions(text, default_chain='ALL'):
    """Inclusive residue intervals; insertion variants of a number stay together."""
    if not text.strip():
        return []
    result = []
    for token in text.split(','):
        parts = token.strip().split(':', 1)
        chain, span = (parts if len(parts) == 2 else (default_chain, parts[0]))
        if chain == 'ALL':
            raise ValueError('Prefix each region with its chain, for example A:1-40,B:10-50.')
        match = re.fullmatch(r'(-?\d+)(?:-(-?\d+))?', span.strip())
        if not match:
            raise ValueError('Use residue ranges such as 1-40,65-76 or A:1-40,B:10-50.')
        start = int(match[1])
        end = int(match[2]) if match[2] is not None else start
        if end < start:
            raise ValueError('A residue range must end at or after its start.')
        result.append((chain.strip(), start, end))
    return result


def in_regions(key, regions):
    return not regions or any(key[0] == chain and start <= key[1] <= end
                              for chain, start, end in regions)


def match_structures(source, target, source_chain='ALL', target_chain='ALL', fit='CORE', *,
                     source_region='', target_region='', fit_region='', chain_pairs='',
                     source_coordinates=None, target_coordinates=None):
    if source.object == target.object and (source_coordinates is None or target_coordinates is None):
        raise ValueError('Choose two different structures.')
    a, b = read_identity(source), read_identity(target)
    ac, bc = protein_chains(a), protein_chains(b)
    for chains, text, chain in ((ac, source_region, source_chain), (bc, target_region, target_chain)):
        regions = parse_regions(text, chain)
        if regions:
            for name in list(chains):
                chains[name] = [r for r in chains[name] if in_regions(r['key'], regions)]
                if not chains[name]:
                    del chains[name]
            if not chains:
                raise ValueError('The selected residue region contains no protein alpha carbons.')
    if (source_chain == 'ALL') != (target_chain == 'ALL'):
        raise ValueError('Choose Whole protein for both structures, or select two chains.')
    if chain_pairs.strip():
        if source_chain != 'ALL' or target_chain != 'ALL':
            raise ValueError('Use Whole protein with explicit chain pairing.')
        assignments = []
        for entry in chain_pairs.split(','):
            pair = tuple(x.strip() for x in entry.split(':'))
            if len(pair) != 2 or pair[0] not in ac or pair[1] not in bc:
                raise ValueError('Use available chain pairs such as A:B,C:D.')
            assignments.append(pair)
        if (len({a for a, b in assignments}) != len(assignments) or
                len({b for a, b in assignments}) != len(assignments)):
            raise ValueError('Each chain can appear only once in the chain pairing.')
        cache = {}
    elif source_chain != 'ALL':
        if source_chain not in ac or target_chain not in bc:
            raise ValueError('The selected chain is no longer available.')
        assignments = [(source_chain, target_chain)]
        cache = {}
    else:
        from scipy.optimize import linear_sum_assignment
        cache, names_a, names_b = {}, list(ac), list(bc)
        if len(names_a) * len(names_b) > 1024:
            raise ValueError('Choose a specific chain pair for this large assembly.')
        scores = np.zeros((len(ac), len(bc)))
        for i, ca in enumerate(names_a):
            for j, cb in enumerate(names_b):
                pairs, identity = sequence_pair(ac[ca], bc[cb])
                cache[ca, cb] = pairs, identity
                # Names only break sequence-equivalent ties. They never override
                # a better sequence match (author chain labels need not agree).
                scores[i, j] = identity * len(pairs) + (1e-6 if ca == cb else 0)
        ii, jj = linear_sum_assignment(-scores)
        assignments = [(names_a[i], names_b[j]) for i, j in zip(ii, jj)]

    atoms_a, atoms_b, cas_a, cas_b, mapping, residues = [], [], [], [], [], []
    matches, identical = 0, 0
    for ca, cb in assignments:
        pairs, identity = cache.get((ca, cb), (None, None))
        if pairs is None:
            pairs, identity = sequence_pair(ac[ca], bc[cb])
        if len(pairs) < 3 or identity < .3:
            continue
        mapping.append(f'{ca or "(blank)"} → {cb or "(blank)"}')
        for i, j in pairs:
            ra, rb = ac[ca][i], bc[cb][j]
            cas_a.append(ra['ca'])
            cas_b.append(rb['ca'])
            matches += 1
            identical += AA[ra['name']] == AA[rb['name']]
            residues.append([list(ra['key']), list(rb['key'])])
            same = ra['name'] == rb['name']
            for atom, ia in ra['atoms'].items():
                ib = rb['atoms'].get(atom)
                if ib is not None and (same or atom in BACKBONE) and a.element[ia] == b.element[ib]:
                    atoms_a.append(ia)
                    atoms_b.append(ib)
    if matches < 3:
        raise ValueError('No suitable protein match (at least 3 residues and 30% sequence identity).')
    if source_chain == 'ALL' and len(mapping) != len(assignments):
        raise ValueError('Some chains do not match. Choose a specific chain pair.')
    p = positions(source.object) if source_coordinates is None else np.asarray(source_coordinates)
    q = positions(target.object) if target_coordinates is None else np.asarray(target_coordinates)
    if not np.isfinite(p).all() or not np.isfinite(q).all():
        raise ValueError('The structure contains invalid atom coordinates.')
    fixed, mobile = p[cas_a], q[cas_b]
    selected = np.arange(matches)
    if fit == 'REGION':
        anchors = parse_regions(fit_region, source_chain)
        if not anchors:
            raise ValueError('Choose an alignment anchor region on the start structure.')
        selected = np.asarray([i for i, pair in enumerate(residues) if in_regions(pair[0], anchors)])
        if len(selected) < 3:
            raise ValueError('The alignment anchor must contain at least three paired alpha carbons.')
    if fit == 'NONE':
        from mathutils import Matrix
        from .domain_space import get_pivot
        fixed_space = source.object.matrix_world @ Matrix.Translation(-get_pivot(source.object))
        moving_space = target.object.matrix_world @ Matrix.Translation(-get_pivot(target.object))
        try:
            transform = np.asarray(fixed_space.inverted() @ moving_space)
        except ValueError:
            raise ValueError('The start structure has a zero scale; restore its scale before morphing.')
        q = q @ transform[:3, :3].T + transform[:3, 3] / SCALE
        mobile = q[cas_b]
    if fit == 'NONE':
        rotation, translation = np.eye(3), np.zeros(3)
        distances = np.linalg.norm(mobile - fixed, axis=1)
    else:
        minimum = max(3, int(np.ceil(matches / 2)))
        for _ in range(30 if fit == 'CORE' else 1):
            rotation, translation = rigid_fit(fixed[selected], mobile[selected])
            distances = np.linalg.norm(mobile @ rotation + translation - fixed, axis=1)
            if fit != 'CORE' or distances[selected].max() <= 2 or len(selected) <= minimum:
                break
            remove = max(1, min(int(np.ceil(len(selected) * .1)),
                                int(np.ceil(np.sum(distances[selected] > 2) * .5))))
            remove = min(remove, len(selected) - minimum)
            selected = selected[np.argsort(distances[selected])[:-remove]]
        # Refit after the last pruning pass, too.
        rotation, translation = rigid_fit(fixed[selected], mobile[selected])
        distances = np.linalg.norm(mobile @ rotation + translation - fixed, axis=1)
    order = np.argsort(atoms_a)
    ia, ib = np.asarray(atoms_a)[order], np.asarray(atoms_b)[order]
    total_a = sum(map(len, ac.values())) if source_chain == 'ALL' else len(ac[source_chain])
    total_b = sum(map(len, bc.values())) if target_chain == 'ALL' else len(bc[target_chain])
    summary = dict(mapping=mapping, residues=matches, fit_residues=len(selected),
                   identity=identical / matches, source_residues=total_a,
                   target_residues=total_b, atoms=len(ia),
                   rmsd=float(np.sqrt(np.mean(distances ** 2))),
                   fit_rmsd=float(np.sqrt(np.mean(distances[selected] ** 2))),
                   residue_pairs=residues, fit=fit, fit_region=fit_region,
                   source_region=source_region, target_region=target_region,
                   chain_pairs=chain_pairs, fit_pairs=[residues[i] for i in selected],
                   omitted_atoms=[len(p) - len(ia), len(q) - len(ib)])
    return Match(ia, ib, p[ia] * SCALE, (q[ib] @ rotation + translation) * SCALE, summary)


# ---------------------------------------------------------------------------
# Fitting a docked partner from a reference complex
# ---------------------------------------------------------------------------

#: One-letter codes of the plain nucleotides; anything else in a strand is "N".
NUCLEOTIDE_CODES = {'A': 'A', 'C': 'C', 'G': 'G', 'U': 'U', 'T': 'T', 'I': 'N', 'N': 'N',
                    'DA': 'A', 'DC': 'C', 'DG': 'G', 'DT': 'T', 'DU': 'U', 'DI': 'N', 'DN': 'N'}
WATER = {'HOH', 'WAT', 'DOD', 'H2O', 'SOL', 'TIP', 'TIP3'}
NUCLEIC_BACKBONE = ("P", "C4'")
#: Backbone atoms a strand residue may be matched by: ``(atom name, residue
#: key)``. A known nucleotide classifies by any of them, so an incomplete but
#: matchable backbone (no C1', say) still fits as DNA/RNA.
NUCLEIC_BACKBONE_ATOMS = (("P", 'p'), ("C4'", 'c4'), ("C3'", 'c3'),
                          ("O3'", 'o3'), ("C1'", 'c1'))
#: :attr:`PartnerFit.method` of a partner that matched nothing and was only
#: carried along by the anchor's fit: not a partner alignment.
ANCHOR_FALLBACK = 'ANCHOR_FALLBACK'


def _residues(identity):
    """``{(chain, res, ins): {'key', 'name', 'atoms'}}`` in file order."""
    residues = {}
    for i, (chain, res, ins, name, atom) in enumerate(zip(
            identity.chain, identity.residue, identity.insertion,
            identity.residue_name, identity.atom_name)):
        key = (chain, res, ins)
        residue = residues.setdefault(key, {'key': key, 'name': name, 'atoms': {}})
        residue['atoms'].setdefault(atom, i)
    return residues


def _is_strand_nucleotide(residue):
    """A known nucleotide with any backbone atom (P, C4', C3', O3', C1'), or
    a modified one carrying a backbone phosphorus and its sugar (C4', C1').
    A bound GDP/ATP names its phosphates PA, PB...: it is a ligand."""
    if residue['name'] in AA:
        return False
    atoms = residue['atoms']
    if residue['name'] in NUCLEOTIDE_CODES:
        return any(name in atoms for name, _key in NUCLEIC_BACKBONE_ATOMS)
    return 'P' in atoms and "C4'" in atoms and "C1'" in atoms


def nucleic_chains(identity):
    """Ordered nucleotide residues per chain, with their backbone atoms.

    ``{chain: [{'key', 'name', 'atoms', 'code', 'p', 'c4', 'c3', 'o3', 'c1'}]}``;
    each backbone key is present only when the residue has that atom (``p``
    is missing on a 5' residue without a phosphate). Empty when there is no
    DNA/RNA.
    """
    chains = {}
    for residue in _residues(identity).values():
        if not _is_strand_nucleotide(residue):
            continue
        atoms = residue['atoms']
        residue['code'] = NUCLEOTIDE_CODES.get(residue['name'], 'N')
        for name, key in NUCLEIC_BACKBONE_ATOMS:
            if name in atoms:
                residue[key] = atoms[name]
        chains.setdefault(residue['key'][0], []).append(residue)
    return chains


def ligand_groups(identity):
    """Heavy atoms of each non-polymer residue (ligands and ions, not water).

    ``{(chain, res, ins, residue name): [atom indices]}``.
    """
    groups = {}
    for residue in _residues(identity).values():
        if residue['name'] in AA or residue['name'] in WATER or _is_strand_nucleotide(residue):
            continue
        chain, res, ins = residue['key']
        heavy = [i for atom, i in residue['atoms'].items()
                 if str(identity.element[i]).upper() not in ('H', 'D')]
        if heavy:
            groups[(chain, res, ins, residue['name'])] = sorted(heavy)
    return groups


def _nucleic_pairs(first, second):
    """Index pairs of two nucleotide strands, aligned by sequence."""
    a = ''.join(r['code'] for r in first)
    b = ''.join(r['code'] for r in second)
    if a == b:
        return np.column_stack((np.arange(len(a)), np.arange(len(b))))
    if len(a) * len(b) > 16_000_000:
        raise ValueError('These strands are too long to match. Use shorter strands.')
    from biotite.sequence import Alphabet, GeneralSequence
    from biotite.sequence.align import SubstitutionMatrix, align_optimal
    letters = 'ACGTUN'
    alphabet = Alphabet(list(letters))
    scores = np.full((len(letters), len(letters)), -4, dtype=np.int32)
    np.fill_diagonal(scores, 5)
    t, u, n = letters.index('T'), letters.index('U'), letters.index('N')
    scores[t, u] = scores[u, t] = 5
    scores[n, :] = scores[:, n] = 0
    matrix = SubstitutionMatrix(alphabet, alphabet, scores)
    alignment = align_optimal(GeneralSequence(alphabet, list(a)), GeneralSequence(alphabet, list(b)),
                              matrix, gap_penalty=(-10, -1), terminal_penalty=False,
                              max_number=1)[0]
    return alignment.trace[np.all(alignment.trace >= 0, axis=1)]


@dataclass
class PartnerFit:
    """Rigid transform placing a partner as a reference complex has it.

    ``target_coords @ rotation + translation`` (Angstrom, mesh-local) lands on
    the source (reference complex) coordinates, as :func:`rigid_fit`.
    A partner that matched nothing and only rides along with the anchor's
    fit has ``method == ANCHOR_FALLBACK`` and ``matched == 0``: check
    :attr:`aligned` before reporting a partner alignment.
    """
    rotation: np.ndarray
    translation: np.ndarray
    method: str            # 'PROTEIN_CA' | 'NUCLEIC_BACKBONE' | 'LIGAND_ATOMS' | 'ANCHOR_FALLBACK'
    rmsd: float | None = None
    matched: int = 0

    @property
    def matched_atoms(self) -> int:
        return self.matched

    @property
    def aligned(self) -> bool:
        """Whether the partner itself was fitted (some atoms matched)."""
        return self.method != ANCHOR_FALLBACK and self.matched > 0


def fit_matrix(rotation, translation):
    """4x4 (Blender units) taking target mesh-local points to source mesh-local."""
    matrix = np.eye(4)
    matrix[:3, :3] = np.asarray(rotation).T
    matrix[:3, 3] = np.asarray(translation) * SCALE
    return matrix


def _fit(fixed, mobile, method):
    rotation, translation = rigid_fit(fixed, mobile)
    rmsd = float(np.sqrt(np.mean(np.sum((mobile @ rotation + translation - fixed) ** 2, axis=1))))
    return PartnerFit(rotation, translation, method, rmsd, len(fixed))


def _protein_points(a, b, source_chain, target_chain):
    try:
        ac, bc = protein_chains(a), protein_chains(b)
    except ValueError:
        return None
    if source_chain not in ac or target_chain not in bc:
        return None
    pairs, identity = sequence_pair(ac[source_chain], bc[target_chain])
    if len(pairs) < 3 or identity < .3:
        return None
    return ([ac[source_chain][i]['ca'] for i, _ in pairs],
            [bc[target_chain][j]['ca'] for _, j in pairs])


def _nucleic_points(a, b, source_chain, target_chain):
    an, bn = nucleic_chains(a), nucleic_chains(b)
    if source_chain not in an or target_chain not in bn:
        return None
    ia, ib = [], []
    for i, j in _nucleic_pairs(an[source_chain], bn[target_chain]):
        ra, rb = an[source_chain][i], bn[target_chain][j]
        for _name, atom in NUCLEIC_BACKBONE_ATOMS:
            if atom in ra and atom in rb:
                ia.append(ra[atom])
                ib.append(rb[atom])
    return (ia, ib) if len(ia) >= 3 else None


def _ligand_points(a, b, source_chain, target_chain):
    """Heavy atoms matched by name between same-named ligands of two chains."""
    la, lb = ligand_groups(a), ligand_groups(b)
    ia, ib = [], []
    used = set()
    for key_a, atoms_a in la.items():
        if key_a[0] != source_chain:
            continue
        key_b = next((k for k in lb if k[0] == target_chain and k[3] == key_a[3]
                      and k not in used), None)
        if key_b is None:
            continue
        used.add(key_b)
        by_name = {b.atom_name[i]: i for i in lb[key_b]}
        for i in atoms_a:
            j = by_name.get(a.atom_name[i])
            if j is not None and a.element[i] == b.element[j]:
                ia.append(i)
                ib.append(j)
    return (ia, ib) if len(ia) >= 3 else None


def fit_partner(a, p, b, q, source_chain, target_chain, anchor_fit=None):
    """:func:`fit_partner_from_complex` on identities and Angstrom coordinates."""
    p, q = np.asarray(p, dtype=np.float64), np.asarray(q, dtype=np.float64)
    for method, finder in (('PROTEIN_CA', _protein_points),
                           ('NUCLEIC_BACKBONE', _nucleic_points),
                           ('LIGAND_ATOMS', _ligand_points)):
        found = finder(a, b, source_chain, target_chain)
        if found is None:
            continue
        ia, ib = found
        if not len(ia):
            continue  # no correspondence is no alignment
        try:
            return _fit(p[ia], q[ib], method)
        except ValueError:
            continue  # collinear or too few: try the next kind
    if anchor_fit is not None:
        if isinstance(anchor_fit, PartnerFit):
            rotation, translation = anchor_fit.rotation, anchor_fit.translation
        else:
            rotation, translation = anchor_fit
        return PartnerFit(np.asarray(rotation, dtype=np.float64),
                          np.asarray(translation, dtype=np.float64), ANCHOR_FALLBACK, None, 0)
    raise ValueError(f'Chain {target_chain or "(blank)"} matches nothing in chain '
                     f'{source_chain or "(blank)"} of the reference complex, and no '
                     f'anchor fit was given to carry it along.')


def fit_partner_from_complex(source_mol, target_mol, source_chain, target_chain, anchor_fit=None):
    """Fit ``target_chain`` of ``target_mol`` (a scene template) onto
    ``source_chain`` of ``source_mol`` (a reference complex).

    Proteins fit by matched alpha carbons, DNA/RNA by the backbone atoms
    both strands have (P, C4', C3', O3', C1'), ligands by same-named heavy
    atoms. A partner with nothing to match is carried along by
    ``anchor_fit`` (the anchor's ``(rotation, translation)`` or
    :class:`PartnerFit`) and reported as ``ANCHOR_FALLBACK`` with no matched
    atoms, never as a partner alignment. Returns a :class:`PartnerFit`;
    raises ValueError when nothing fits and no anchor fit is given.
    """
    a, b = read_identity(source_mol), read_identity(target_mol)
    return fit_partner(a, positions(source_mol.object), b, positions(target_mol.object),
                       source_chain, target_chain, anchor_fit)
