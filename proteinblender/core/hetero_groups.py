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

Instead, each kind gets one object of its own, parented to the protein so it
moves with it and drawn in a style that suits it. All three start off: the
protein's pencil has a checkbox for each (:func:`set_shown`), and a group that
is ticked is drawn and listed under the protein in the PB Outliner with its own
eye:

    4BV3
    |- Chain A
    |- Ligands    (ball and stick)
    |- Ions       (spheres)
    '- Water      (spheres, small)

How the atoms are routed:

* Every atom gets an integer ``pb_group`` attribute on the shared mesh:
  ``POLYMER`` (0), ``LIGAND`` (1), ``ION`` (2) or ``WATER`` (3).
* Domain objects only draw atoms whose ``pb_group`` is ``POLYMER``
  (:func:`add_polymer_gate`, used by ``MoleculeWrapper._setup_domain_network``).
* The protein object draws whatever no domain claims. A mask node here feeds
  its domain Boolean join, so it never draws non-polymer atoms either.
* Each group object draws only atoms of its own kind.
* Water is not among the protein's atoms: MolecularNodes drops it on import, and
  conformations, alignment and morphs match the protein's atoms one to one. The
  Water object draws a mesh of its own holding just the waters
  (:func:`_water_mesh`).

Files saved before this existed have no ``pb_group`` attribute. A Named
Attribute node reads a missing attribute as 0 (``POLYMER``), so the gates pass
everything and those files render exactly as they did.
"""

from __future__ import annotations

import json
import logging
from typing import Dict, List, Optional

import bpy
import numpy as np

logger = logging.getLogger(__name__)

ATTRIBUTE = "pb_group"

POLYMER, LIGAND, ION, WATER = 0, 1, 2, 3

CARBON = 6      # atomic number

# Custom properties on a group object.
GROUP_PROP = "pb_hetero_group"       # "LIGAND" / "ION" / "WATER"
OWNER_PROP = "pb_hetero_owner"       # the protein's molecule identifier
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

# A phosphodiester O3'-P bond is 1.6 A; successive phosphorus atoms of a strand
# are 5-7 A apart, for a trace that has nothing but them.
_O3_P_LINK = 2.2
_P_P_LINK = 8.0


def _free_nucleotides(array) -> np.ndarray:
    """Atoms of modified nucleotides that are bonded into no strand.

    The chemical dictionary lists GDP as "RNA linking", as it does the modified
    bases of a tRNA, so a name cannot tell a bound ligand from a chain residue.
    The four plain bases of RNA and DNA are never taken for ligands.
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

    def near(here, others, cutoff):
        """Whether an atom of *others* in another residue is within *cutoff*."""
        if not len(here) or not len(others):
            return False
        others = others[residue[others] != residue[here[0]]]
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
            linked = near(p, p_atoms, _P_P_LINK)
        free[start:stop] = not linked
    return free


def polymer_mask(array) -> np.ndarray:
    """Boolean mask of atoms that belong to amino-acid or nucleotide residues
    of a chain, so not a nucleotide bound as a ligand."""
    import biotite.structure as struc
    try:
        nucleotide = struc.filter_nucleotides(array) & ~_free_nucleotides(array)
        return struc.filter_amino_acids(array) | nucleotide
    except Exception:
        logger.exception("Could not classify polymer atoms; treating all as polymer")
        return np.ones(len(array), dtype=bool)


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


def write_attribute(wrapper) -> Optional[np.ndarray]:
    """Classify the molecule's atoms and store them as ``pb_group`` on its mesh."""
    obj = wrapper.molecule.object
    if obj is None or obj.type != 'MESH':
        return None
    mesh = obj.data
    n = len(mesh.vertices)

    groups = None
    array = getattr(wrapper, "working_array", None)
    if array is not None:
        if len(array) != n:
            # MolecularNodes drops solvent on import by default, so the mesh
            # can be the array minus its waters.
            try:
                import biotite.structure as struc
                dry = array[~struc.filter_solvent(array)]
                array = dry if len(dry) == n else None
            except Exception:
                array = None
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
    if attr is not None and (attr.data_type != 'INT' or attr.domain != 'POINT'):
        mesh.attributes.remove(attr)
        attr = None
    if attr is None:
        attr = mesh.attributes.new(ATTRIBUTE, 'INT', 'POINT')
    attr.data.foreach_set("value", groups.astype(np.int32))
    mesh.update()
    return groups


def mesh_groups(obj) -> Optional[np.ndarray]:
    """The ``pb_group`` values stored on *obj*'s mesh, or None if it has none."""
    if obj is None or obj.type != 'MESH':
        return None
    attr = obj.data.attributes.get(ATTRIBUTE)
    if attr is None:
        return None
    values = np.zeros(len(obj.data.vertices), dtype=np.int32)
    attr.data.foreach_get("value", values)
    return values


# ---------------------------------------------------------------------------
# Node helpers
# ---------------------------------------------------------------------------

def _named_int(tree, name):
    node = tree.nodes.get(name)
    if node is None:
        node = tree.nodes.new("GeometryNodeInputNamedAttribute")
        node.name = name
    node = tree.nodes[name]
    node.data_type = 'INT'
    node.inputs["Name"].default_value = ATTRIBUTE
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

def group_objects(wrapper) -> Dict[int, bpy.types.Object]:
    """The existing group objects of a protein, keyed by kind."""
    parent = wrapper.molecule.object if wrapper.molecule else None
    found = {}
    if parent is None:
        return found
    for child in parent.children:
        key = child.get(GROUP_PROP)
        if key in KIND_BY_KEY and child.get(OWNER_PROP, wrapper.identifier) == wrapper.identifier:
            found[KIND_BY_KEY[key]] = child
    return found


def _parent_material(wrapper):
    try:
        style = wrapper.get_main_style_node()
    except Exception:
        style = None
    if style is not None and "Material" in style.inputs:
        return style.inputs["Material"].default_value
    return None


def _build_group_tree(tree, kind, material, style_name=None):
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

    _named_int(tree, "PB Group Attr")
    _compare_int(tree, "PB Group Select", 'EQUAL', kind)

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
    link(group_in.outputs["Atoms"], set_color.inputs["Atoms"])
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


def _create_group_object(wrapper, kind, material, mesh=None):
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
    for prop in list(obj.keys()):
        if prop.startswith("pb_") and prop not in (GROUP_PROP, OWNER_PROP):
            del obj[prop]
    obj.name = f"{parent.name} {label}"
    obj[GROUP_PROP] = key
    obj[OWNER_PROP] = wrapper.identifier

    collection = parent.users_collection[0] if parent.users_collection else bpy.context.scene.collection
    collection.objects.link(obj)

    for mod in list(obj.modifiers):
        obj.modifiers.remove(mod)
    tree = parent_mod.node_group.copy()
    tree.name = f"{obj.name}_nodes"
    mod = obj.modifiers.new(name="DomainNodes", type='NODES')
    mod.node_group = tree
    _build_group_tree(tree, kind, material, import_style(wrapper, kind))
    if kind != LIGAND or not has_carbon(obj):
        # By element draws nothing in the color its swatch shows.
        set_color(obj, KINDS[kind][3], element=False)

    obj.matrix_world = parent.matrix_world.copy()
    obj.parent = parent
    obj.matrix_parent_inverse = parent.matrix_world.inverted()
    domain_space.copy_pivot(parent, obj)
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
    """Whether the group is ticked in its protein's pencil."""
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
    groups = mesh_groups(obj)
    attr = obj.data.attributes.get("atomic_number") if groups is not None else None
    if attr is None:
        return set()
    values = np.zeros(len(groups), dtype=np.int32)
    attr.data.foreach_get("value", values)
    return {int(z) for z in np.unique(values[groups == kind_of(obj)])}


def has_carbon(obj) -> bool:
    """Whether coloring by element draws any atom in the group's own color."""
    return CARBON in elements(obj)


def shows_its_color(obj) -> bool:
    """Whether the group's color is one it is drawn in. Colored by element it
    is its carbons' color, and water and most ions have none."""
    return not by_element(obj) or has_carbon(obj)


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
        sockets = color_sockets(obj)
        for socket in sockets:
            socket.keyframe_insert("default_value", frame=frame)
        keyed += bool(sockets)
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
        node = tree.nodes.get(COLOR_NODE)
        if node is not None and "Carbon" in node.inputs:
            targets.append((node.inputs["Carbon"], "default_value"))
        solid = _solid_node(tree)
        if solid is not None:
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
                          if k.type != 'JITTER')
    return frames


def create(wrapper, source=None) -> List[bpy.types.Object]:
    """Classify the protein's atoms and give each non-polymer kind its object.

    Call after the protein's domain infrastructure exists. Does nothing for a
    structure with no polymer at all (a lone ligand keeps its current look),
    and nothing for kinds the structure doesn't have. New groups start
    unticked; a copy of the protein ``source`` starts as ``source`` looks.
    """
    groups = write_attribute(wrapper)
    if groups is None or not np.any(groups == POLYMER):
        return []
    existing = group_objects(wrapper)
    meshes = {kind: None for kind in KINDS if np.any(groups == kind)}
    if meshes:
        install_parent_mask(wrapper)
    if WATER not in meshes and WATER not in existing:
        donor = group_objects(source).get(WATER) if source is not None else None
        water = donor.data if donor is not None else _water_mesh(wrapper)
        if water is not None:
            meshes[WATER] = water

    material = _parent_material(wrapper)
    created = []
    for kind, mesh in meshes.items():
        if kind in existing:
            continue
        obj = _create_group_object(wrapper, kind, material, mesh)
        if obj is not None:
            set_shown(obj, False)
            created.append(obj)
    if source is not None:
        _copy_appearance(source, wrapper)
    return created


def _copy_appearance(source, target) -> None:
    """Draw ``target``'s groups as ``source``'s are: ticks, eye and look."""
    originals = group_objects(source)
    for kind, obj in group_objects(target).items():
        original = originals.get(kind)
        if original is None:
            continue
        style = get_style(original)
        if style is not None:
            set_style(obj, style)
        color = get_color(original)
        if color is not None:
            set_color(obj, color, element=by_element(original))
        set_size(obj, get_size(original))
        set_shown(obj, is_shown(original))
        set_visible(obj, is_visible(original))


def remove(wrapper) -> None:
    """Delete a protein's group objects and their node trees."""
    for obj in group_objects(wrapper).values():
        trees = [m.node_group for m in obj.modifiers if m.type == 'NODES' and m.node_group]
        mesh = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if mesh.users == 0:     # Water's own; the others share the protein's
            bpy.data.meshes.remove(mesh)
        for tree in trees:
            for node in tree.nodes:
                sub = getattr(node, "node_tree", None)
                if sub is not None and sub.name.startswith("Color Common_") and sub.users <= 1:
                    tree.nodes.remove(node)
                    bpy.data.node_groups.remove(sub)
                    break
            if tree.users == 0:
                bpy.data.node_groups.remove(tree)


def counts(wrapper) -> Dict[int, int]:
    """Number of residues of each kind the protein has a group for, ticked or
    not (for the outliner's and the pencil's labels)."""
    result = {}
    for kind, obj in sorted(group_objects(wrapper).items()):
        groups = mesh_groups(obj)
        if groups is None:
            continue
        attrs = obj.data.attributes
        n = len(groups)
        chain = np.zeros(n, dtype=np.int32)
        res = np.zeros(n, dtype=np.int32)
        if "chain_id" in attrs:
            attrs["chain_id"].data.foreach_get("value", chain)
        if "res_id" in attrs:
            attrs["res_id"].data.foreach_get("value", res)
        keys = chain.astype(np.int64) * 10_000_000 + res
        result[kind] = int(len(np.unique(keys[groups == kind])))
    return result


def polymer_chain_ids(obj) -> Optional[set]:
    """Integer chain ids that contain polymer atoms, or None without pb_group."""
    groups = mesh_groups(obj)
    if groups is None or "chain_id" not in obj.data.attributes:
        return None
    chain = np.zeros(len(groups), dtype=np.int32)
    obj.data.attributes["chain_id"].data.foreach_get("value", chain)
    return set(int(c) for c in np.unique(chain[groups == POLYMER]))
