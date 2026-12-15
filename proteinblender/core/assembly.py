"""Deposited biological assemblies (BIOMT / mmCIF) for ProteinBlender.

A deposited structure often contains only the asymmetric unit - the smallest
piece the crystallographer had to solve. The *biological* assembly, the thing
that exists in a cell, is that unit repeated under a set of symmetry
operators: a dimer, a ring, a viral capsid. Those operators ship with the
file, as ``REMARK 350`` BIOMT records in PDB or ``pdbx_struct_assembly_gen``
in mmCIF, and MolecularNodes already parses both into
``object.mn.biological_assemblies``.

This module is the ProteinBlender side of that: reading what a molecule
offers, deciding whether any of it is worth showing, and wiring the
geometry-nodes assembly node into the objects that are actually on screen.

**Why the copies go on the domain objects.** A ProteinBlender import creates
one object per domain on top of the molecule object, all sharing one mesh.
The molecule object only draws the atoms *no* domain covers, and since import
gives every chain a domain, it renders nothing at all - verified by rendering
it in isolation, which produces zero covered pixels. Inserting the assembly
node into the molecule object alone would therefore build a perfectly correct
assembly that nobody can see. The node goes into every domain object, and
into the molecule object too so that a molecule whose domains have been
deleted still assembles.

The copies are geometry-nodes *instances*, not real geometry - the same
tradeoff ChimeraX makes when it shows a capsid as graphical clones rather
than atomic copies. One capsid's atoms are stored once no matter how many
copies are drawn.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import List, Optional

import bpy
import numpy as np

logger = logging.getLogger(__name__)

#: Name given to every assembly node this module inserts, so they can be found
#: again for removal without keeping bpy pointers around (which a later
#: ``nodes.new()``/``nodes.remove()`` would silently invalidate).
ASSEMBLY_NODE_NAME = "PB_Assembly"

#: Where the built assembly id is stashed, on the inserted node itself, so it
#: survives a save/load without needing a parallel property to keep in sync.
_ASSEMBLY_ID_KEY = "pb_assembly_id"

#: The settings a *generated* symmetry was built from, as a JSON blob on the
#: same node, for the same reason: the Symmetry dialog has to reopen showing
#: what the user actually built, and the scene-level pb_symmetry_* sliders
#: cannot answer that - they are a single set of controls standing in for
#: whichever protein is active, so by the time a second protein is built they
#: describe that one instead. Living on the node means the record is created,
#: saved and destroyed with the build it describes.
_ASSEMBLY_PARAMS_KEY = "pb_assembly_params"
_ASSEMBLY_OWNER_KEY = "pb_assembly_owner"

#: MolecularNodes stores structures at 1/100 scale, so an Angstrom of operator
#: translation is 0.01 Blender units.
WORLD_SCALE = 0.01

#: The assembly picker's entry for "no assembly at all - the structure as the
#: file deposited it". Not an assembly id: no depositor numbers an assembly
#: this, and :func:`available_assemblies` never yields it. It is the state the
#: picker starts in, because it is what is on screen before anything is built,
#: and choosing it again is the one-step way back from any build.
ASYMMETRIC_UNIT_ID = "ASU"

#: Label and tooltip for that entry, kept here so the picker and the button
#: that applies it cannot drift apart.
ASYMMETRIC_UNIT_LABEL = "Asymmetric Unit - as deposited"
ASYMMETRIC_UNIT_DESCRIPTION = (
    "Show the structure exactly as the file deposited it, removing any "
    "assembly or generated symmetry built on top of it")

#: Node group inputs driving the assembly animation. Factor 0 puts every copy
#: back on the asymmetric unit, 1 builds the deposited assembly; Stagger
#: spreads the copies' arrivals across that span instead of moving them
#: together.
FACTOR_SOCKET = "Factor"
STAGGER_SOCKET = "Stagger"


@dataclass(frozen=True)
class AssemblyInfo:
    """One deposited assembly, as offered to the UI."""

    assembly_id: str
    #: How many transformed copies this assembly places. One transform per
    #: chain set, so this is the number of *operator applications*, which is
    #: what the file's own BIOMT numbering counts.
    transform_count: int
    chain_ids: List[str]
    #: False when every transform is the identity. Chain membership can still
    #: make such an assembly differ from the asymmetric unit.
    has_symmetry: bool
    description: str = ''

    @property
    def label(self) -> str:
        chains = ", ".join(self.chain_ids)
        if self.description and self.description not in {'?', '.'}:
            return f"Assembly {self.assembly_id} — {self.description}"
        return f"Assembly {self.assembly_id} — chains {chains}"

    @property
    def tooltip(self) -> str:
        return (f'{self.transform_count} transformation applications; '
                f'chains {", ".join(self.chain_ids)}. Counts refer to placements, not protein subunits.')


@dataclass
class AssemblyOperator:
    rotation: np.ndarray
    translation: np.ndarray
    chain_ids: tuple

    def __iter__(self):
        return iter((self.rotation, self.translation))


def _molecule_object(molecule) -> Optional[bpy.types.Object]:
    try:
        return molecule.object
    except (AttributeError, ReferenceError):
        return None


def _raw_assemblies(molecule) -> dict:
    """The parsed assemblies MolecularNodes stored on the molecule object.

    Returns ``{}`` rather than raising for every way this can be absent: no
    object, no ``mn`` properties, a structure whose file carried no assembly
    records (stored as the JSON string ``"null"``), or unparseable JSON.
    """
    obj = _molecule_object(molecule)
    if obj is None:
        return {}

    raw = getattr(getattr(obj, "mn", None), "biological_assemblies", "")
    if not raw:
        return {}

    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        logger.warning("could not parse biological_assemblies on %s", obj.name)
        return {}

    return parsed if isinstance(parsed, dict) else {}


def _is_identity(matrix) -> bool:
    try:
        return bool(np.allclose(np.array(matrix, dtype=float), np.eye(4), atol=1e-6))
    except (ValueError, TypeError):
        return False


def available_assemblies(molecule) -> List[AssemblyInfo]:
    """Every assembly the molecule's file described, in file order."""
    infos = []
    from .assembly_metadata import read
    descriptions = read(molecule).get('descriptions', {})
    for assembly_id, transforms in _raw_assemblies(molecule).items():
        if not transforms:
            continue

        chain_ids, has_symmetry = [], False
        for transform in transforms:
            if not isinstance(transform, dict):
                # A parser returning the wrong shape is a bug worth hearing
                # about rather than silently rendering nothing.
                logger.warning(
                    "assembly %s has a %s transform, expected the documented "
                    "dict", assembly_id, type(transform).__name__)
                continue
            for chain in transform.get("chain_ids", []):
                if chain not in chain_ids:
                    chain_ids.append(chain)
            if not _is_identity(transform.get("matrix")):
                has_symmetry = True

        infos.append(AssemblyInfo(
            assembly_id=str(assembly_id),
            transform_count=len(transforms),
            chain_ids=chain_ids,
            has_symmetry=has_symmetry,
            description=descriptions.get(str(assembly_id), ''),
        ))
    return infos


def buildable_assemblies(molecule) -> List[AssemblyInfo]:
    """Include identity placements: their chain subsets can differ from the ASU."""
    return available_assemblies(molecule)


def has_buildable_symmetry(molecule) -> bool:
    """Whether this molecule has symmetry worth offering the user.

    Deliberately *not* "does the file mention an assembly". Almost every
    deposited structure carries an assembly record, and for a monomer that
    record is a single identity transform - the asymmetric unit relabelled.
    Gating the UI on mere presence would put a symmetry panel on every
    monomer, where building it would visibly do nothing.
    """
    return any(info.has_symmetry for info in available_assemblies(molecule))


def get_assembly_info(molecule, assembly_id: str) -> Optional[AssemblyInfo]:
    for info in available_assemblies(molecule):
        if info.assembly_id == str(assembly_id):
            return info
    return None


# --------------------------------------------------------------------------
# Building
# --------------------------------------------------------------------------

def _target_objects(molecule) -> List[bpy.types.Object]:
    """The objects an assembly has to be wired into to be visible.

    Every domain object (what the user actually sees) plus the molecule object
    (which draws any atoms no domain covers - nothing at all in a normal
    import, but everything if the domains have been deleted).
    """
    targets = []

    molobj = _molecule_object(molecule)
    if molobj is not None:
        targets.append(molobj)

    for domain in getattr(molecule, "domains", {}).values():
        try:
            obj = domain.object
        except (AttributeError, ReferenceError):
            continue
        if obj is not None and obj not in targets:
            targets.append(obj)

    # Ligands, ions and water are drawn by objects of their own (see
    # core/hetero_groups.py); every copy of the protein carries them too, as
    # it did when they rode inside the chain domains.
    try:
        from .hetero_groups import all_objects
        for obj in all_objects(molecule):
            if obj not in targets:
                targets.append(obj)
    except (AttributeError, ReferenceError):
        pass

    return [o for o in targets if any(m.type == "NODES" for m in o.modifiers)]


def _node_group_of(obj) -> Optional[bpy.types.NodeTree]:
    modifier = next((m for m in obj.modifiers if m.type == "NODES"), None)
    return modifier.node_group if modifier is not None else None


def _existing_assembly_nodes(group) -> list:
    """Assembly nodes in this tree, resolved by name at point of use.

    Never cache these across a ``nodes.new()`` / ``nodes.remove()`` - Blender
    reallocates the node collection and invalidates held references.
    """
    return [n for n in group.nodes if n.name.startswith(ASSEMBLY_NODE_NAME)]


def is_assembly_built(molecule) -> bool:
    for obj in _target_objects(molecule):
        group = _node_group_of(obj)
        if group is not None and _existing_assembly_nodes(group):
            return True
    return False


def record_build_params(molecule, params: dict) -> bool:
    """Stash the settings a build came from, on the node that build made.

    Called after :func:`apply_operators` rather than through it, because the
    operators are the same shape whether they came from a file or from the
    generator - only a generated build has settings worth reopening a dialog
    on. Returns True if at least one node took the record.
    """
    try:
        payload = json.dumps(params, sort_keys=True)
    except (TypeError, ValueError):
        logger.exception("could not serialise build params %r", params)
        return False

    written = 0
    for obj in _target_objects(molecule):
        group = _node_group_of(obj)
        if group is None:
            continue
        for node in _existing_assembly_nodes(group):
            node[_ASSEMBLY_PARAMS_KEY] = payload
            written += 1
    return written > 0


def built_build_params(molecule) -> Optional[dict]:
    """The settings the current build came from, or None if it carries none.

    None covers both "nothing is built" and "what is built is a deposited
    assembly", neither of which the generator has settings for.
    """
    for obj in _target_objects(molecule):
        group = _node_group_of(obj)
        if group is None:
            continue
        for node in _existing_assembly_nodes(group):
            stored = node.get(_ASSEMBLY_PARAMS_KEY)
            if stored is None:
                continue
            try:
                decoded = json.loads(str(stored))
            except (TypeError, ValueError):
                logger.warning("unreadable build params on %s", node.name)
                return None
            return decoded if isinstance(decoded, dict) else None
    return None


def built_assembly_id(molecule) -> Optional[str]:
    """Which assembly is currently built, read back off the node itself."""
    for obj in _target_objects(molecule):
        group = _node_group_of(obj)
        if group is None:
            continue
        for node in _existing_assembly_nodes(group):
            stored = node.get(_ASSEMBLY_ID_KEY)
            if stored is not None:
                return str(stored)
    return None




def build_assembly(molecule, assembly_id: str) -> bool:
    """Build a deposited assembly, replacing whatever was built before.

    Each operator is applied as a *placement* of the whole structure, in the
    coordinate frame the file deposited it in - which is what ChimeraX's
    ``sym`` does, and the only way the copies land where the depositor meant.

    MolecularNodes' own assembly node cannot be reused for this. It splits the
    structure into per-chain *centred* instances first, which throws away where
    each chain sits relative to the crystallographic origin - the exact thing a
    BIOMT operator is defined against. The copies then rotate about each
    chain's own centroid and pile up on the original: right in number, wrong in
    space. For 4ins that put consecutive copies 0.0095 apart instead of 0.303.

    Returns True if the assembly reached at least one object.
    """
    info = get_assembly_info(molecule, assembly_id)
    if info is None:
        logger.warning("no assembly %r on %s", assembly_id, molecule)
        return False

    operators = _operators_for(molecule, assembly_id)
    if not operators:
        return False

    return apply_operators(molecule, operators, str(assembly_id))


def apply_operators(molecule, operators, tag: str, targets=None,
                    sites=None) -> bool:
    """Place a copy of the molecule under each operator.

    The one path both deposited assemblies and generated symmetry go through:
    an operator is a (3x3 rotation, 3-vector translation in Angstrom) pair, and
    where it came from makes no difference past this point.

    ``sites`` numbers the copies, one per operator - a filament's place in its
    whole lattice for each, where its ends have shrunk (see
    :func:`_write_points`). Given, it also lets the list be empty: a filament
    shrunk away to nothing is still a filament.
    """
    if not operators and sites is None:
        return False

    # Rebuilding from scratch keeps this idempotent, and means a failed
    # half-build cannot leave two assembly nodes stacked in one tree.
    clear_assembly(molecule)

    wired = 0
    for obj in (_target_objects(molecule) if targets is None else targets):
        group = _node_group_of(obj)
        if group is None:
            continue
        try:
            if _wire_assembly_into(obj, group, molecule, tag, operators, sites):
                wired += 1
        except Exception:
            logger.exception("could not wire the assembly into %s", obj.name)

    return wired > 0


def replace_operators(molecule, operators, sites=None) -> bool:
    """Put the current build's copies somewhere else, or keep fewer of them.

    For a change *to* a build - a cutaway, a filament laid along a new path -
    where :func:`apply_operators` is for making one. It starts from nothing,
    so on its own it spreads a build made from one chain across the whole
    protein and drops the settings recorded with it: the build then reopens in
    its dialog as something it is not.
    """
    tag = built_assembly_id(molecule)
    if tag is None:
        return False

    params = built_build_params(molecule)
    reached = []
    for obj in _target_objects(molecule):
        group = _node_group_of(obj)
        if group is not None and _existing_assembly_nodes(group):
            reached.append(obj)

    if not apply_operators(molecule, operators, tag, targets=reached,
                           sites=sites):
        return False
    if params is not None:
        record_build_params(molecule, params)
    return True


def _point_attributes(operators):
    """The per-copy attributes a point cloud carries, as arrays.

    Each operator is stored as an axis and an angle rather than a finished
    matrix, because that is what makes the assembly animatable: rotating
    about the same axis by a fraction of the angle *is* the interpolation
    from the identity to that operator. ``delay`` is the copy's place in the
    arrival order, normalised so the last copy still finishes at factor 1.
    """
    from mathutils import Matrix as BlenderMatrix

    count = len(operators)
    axes = np.zeros((count, 3))
    angles = np.zeros(count)
    translations = np.zeros((count, 3))
    for i, (rotation, translation) in enumerate(operators):
        quaternion = BlenderMatrix(np.asarray(rotation).tolist()).to_quaternion()
        angle = float(quaternion.angle)
        # A zero rotation leaves the axis undefined; pick one so the maths
        # downstream stays finite.
        axes[i] = tuple(quaternion.axis) if abs(angle) > 1e-9 else (0.0, 0.0, 1.0)
        angles[i] = angle
        translations[i] = np.asarray(translation, dtype=float) * WORLD_SCALE
    delays = np.arange(count, dtype=float) / max(count - 1, 1)
    return axes, angles, translations, delays


_POINT_LAYOUT = (("axis", "FLOAT_VECTOR"), ("trans", "FLOAT_VECTOR"),
                 ("pivot", "FLOAT_VECTOR"), ("angle", "FLOAT"),
                 ("delay", "FLOAT"), ("site", "INT"))

#: Where each copy stands in its build as a whole, as written to the points.
SITE_ATTRIBUTE = "site"


def _write_points(mesh, operators, pivot, sites=None, tints=None, hidden=None,
                  styles=None) -> None:
    """Make ``mesh`` one point per operator, carrying that operator.

    Resizes the mesh in place when the count has changed, so the object, its
    node tree and every reference to them stay what they were.

    Each point also carries its ``site``: which copy of the build it is. That
    is its place in the operator list unless ``sites`` says otherwise, as it
    does for a filament with its ends shrunk, whose first point may be its
    tenth subunit. ``tints``, ``hidden`` and ``styles`` are written as
    :func:`write_tints`, :func:`write_hidden` and :func:`write_styles` take them.
    """
    axes, angles, translations, delays = _point_attributes(operators)
    count = len(operators)
    if sites is None or len(sites) != count:
        sites = range(count)
    if len(mesh.vertices) != count:
        mesh.clear_geometry()
        mesh.vertices.add(count)
        # Points sit at the origin; the node tree positions them from the
        # attributes, so a factor change re-places them without a rebuild.
        # Written, not assumed: added vertices are not cleared, and stray
        # NaNs left the cloud with a bounding box of NaN on Blender 5.1.
        mesh.vertices.foreach_set("co", np.zeros(count * 3, dtype=np.float32))
    pivots = np.tile(np.asarray(pivot, dtype=float), (count, 1))
    values = {"axis": axes, "trans": translations, "pivot": pivots,
              "angle": angles, "delay": delays,
              "site": np.fromiter(sites, dtype=np.int32, count=count)}
    for name, kind in _POINT_LAYOUT:
        attribute = mesh.attributes.get(name)
        if (attribute is None or attribute.domain != "POINT"
                or attribute.data_type != kind):
            if attribute is not None:
                mesh.attributes.remove(attribute)
            attribute = mesh.attributes.new(name, kind, "POINT")
        dtype = np.int32 if kind == "INT" else np.float32
        attribute.data.foreach_set(
            "vector" if kind == "FLOAT_VECTOR" else "value",
            np.ascontiguousarray(values[name], dtype=dtype).ravel())
    write_tints(mesh, tints)
    write_hidden(mesh, hidden)
    write_styles(mesh, styles)
    mesh.update()


def write_styles(mesh, styles) -> None:
    """Give each point of a cloud the style its copy is drawn in: an int array
    of style numbers, 0 for the chain's own, or None for none.

    None leaves a cloud with no style attribute at all, or clears the one it
    has, as :func:`write_tints` does. Does not call ``mesh.update()``.
    """
    attribute = mesh.attributes.get(STYLE_ATTRIBUTE)
    if styles is None:
        if attribute is None:
            return
        styles = np.zeros(len(mesh.vertices), dtype=np.int32)
    if (attribute is None or attribute.domain != "POINT"
            or attribute.data_type != "INT"):
        if attribute is not None:
            mesh.attributes.remove(attribute)
        attribute = mesh.attributes.new(STYLE_ATTRIBUTE, "INT", "POINT")
    attribute.data.foreach_set("value", np.ascontiguousarray(styles, dtype=np.int32))


def write_hidden(mesh, hidden) -> None:
    """Mark the copies a cloud's points should not draw: a bool array, or None.

    None leaves a cloud with no hidden attribute at all, or clears the one it
    has, as :func:`write_tints` does. Does not call ``mesh.update()``.
    """
    attribute = mesh.attributes.get(HIDDEN_ATTRIBUTE)
    if hidden is None:
        if attribute is None:
            return
        hidden = np.zeros(len(mesh.vertices), dtype=bool)
    if (attribute is None or attribute.domain != "POINT"
            or attribute.data_type != "BOOLEAN"):
        if attribute is not None:
            mesh.attributes.remove(attribute)
        attribute = mesh.attributes.new(HIDDEN_ATTRIBUTE, "BOOLEAN", "POINT")
    attribute.data.foreach_set("value", np.ascontiguousarray(hidden, dtype=bool))


def write_tints(mesh, tints) -> None:
    """Give each point of a cloud its tint: an ``(n, 4)`` array, or None for none.

    None leaves a cloud with no tint attribute at all, or clears the one it
    has, so a build nobody has painted costs nothing. Does not call
    ``mesh.update()``; the caller does, once.
    """
    attribute = mesh.attributes.get(TINT_ATTRIBUTE)
    if tints is None:
        if attribute is None:
            return
        tints = np.zeros((len(mesh.vertices), 4), dtype=np.float32)
    if (attribute is None or attribute.domain != "POINT"
            or attribute.data_type != "FLOAT_COLOR"):
        if attribute is not None:
            mesh.attributes.remove(attribute)
        attribute = mesh.attributes.new(TINT_ATTRIBUTE, "FLOAT_COLOR", "POINT")
    attribute.data.foreach_set(
        "color", np.ascontiguousarray(tints, dtype=np.float32).ravel())


def point_sites(mesh) -> np.ndarray:
    """Which copy each point of a cloud is (its ``site``), as an int array."""
    count = len(mesh.vertices)
    attribute = mesh.attributes.get(SITE_ATTRIBUTE)
    if attribute is None or attribute.data_type != "INT":
        return np.arange(count, dtype=np.int32)
    sites = np.zeros(count, dtype=np.int32)
    attribute.data.foreach_get("value", sites)
    return sites


def _tints(molecule, obj, sites):
    from . import subunit_colors
    return subunit_colors.tints_for(molecule, obj, sites)


def _hidden(molecule, obj, sites):
    from . import subunit_colors
    return subunit_colors.hidden_for(molecule, obj, sites)


def _styles(molecule, obj, sites):
    from . import subunit_colors
    return subunit_colors.styles_for(molecule, obj, sites)


def point_clouds_of(molecule):
    """``(object, points object)`` for every point cloud the build drew with."""
    found = []
    for obj in _target_objects(molecule):
        group = _node_group_of(obj)
        if group is None:
            continue
        for node in _existing_assembly_nodes(group):
            if node.node_tree is None:
                continue
            for points, _chain in _point_clouds(node.node_tree):
                if points is not None and points.data is not None:
                    found.append((obj, points))
    return found


def _object_pivot(obj) -> np.ndarray:
    """``obj``'s pivot in canonical mesh space, or zero when it has none.

    Read off the object's modifier rather than off the point cloud's ``pivot``
    attribute: a filament shrunk away to zero copies empties its point cloud,
    so the cloud has no vertex left to recover the pivot from when copies
    return.
    """
    from . import domain_space

    try:
        return np.array(domain_space.get_pivot(obj), dtype=float)
    except Exception:
        return np.zeros(3)


def update_operator_points(molecule, operators, sites=None) -> bool:
    """Re-place an existing build's copies without rebuilding anything.

    :func:`apply_operators` tears the assembly down and constructs a fresh
    point cloud, a fresh node group and a fresh node in every target tree. That
    is right for a new build, and wrong for anything that has to keep up with
    a mouse drag or a frame change: removing and re-adding objects on every
    tick is the churn that invalidates node pointers, fights the undo stack,
    throws away animation keyed on the assembly node, and is explicitly unsafe
    from inside a depsgraph or frame-change handler.

    This writes the new copies straight into the point clouds the build
    already has - resizing them when the count has changed - so no datablock
    is created or destroyed and it is safe to call as often as the viewport
    asks.

    Refuses, returning False for the caller to fall back to a full rebuild,
    when there is nothing built to write into, or when the build places its
    chains differently from one another (a deposited assembly), since one
    operator list cannot describe that.

    ``sites`` as :func:`apply_operators` takes them; with them, an empty list
    is a filament shrunk away to nothing rather than a mistake.
    """
    if not operators and sites is None:
        return False

    meshes = []
    for obj in _target_objects(molecule):
        group = _node_group_of(obj)
        if group is None:
            continue
        for node in _existing_assembly_nodes(group):
            if node.node_tree is None:
                continue
            for points, chain in _point_clouds(node.node_tree):
                if chain is not None or points is None or points.data is None:
                    return False
                meshes.append((obj, points.data))
    if not meshes:
        return False

    numbered = list(sites) if sites is not None else list(range(len(operators)))
    for obj, mesh in meshes:
        _write_points(mesh, operators, _object_pivot(obj), sites,
                      _tints(molecule, obj, numbered), _hidden(molecule, obj, numbered),
                      _styles(molecule, obj, numbered))
    return True


def sync_pivot(obj) -> None:
    """Re-place ``obj``'s copies for the pivot it has now.

    Each point cloud stores the pivot its object had when the build was wired
    (see :func:`_build_points_object` for why the placement needs it). A pivot
    set later - by the pivot buttons, or on each piece a split makes - left
    every copy but the original standing somewhere else. Called whenever a
    pivot is written (``domain_space.set_pivot_local``).
    """
    group = _node_group_of(obj)
    if group is None:
        return
    nodes = _existing_assembly_nodes(group)
    if not nodes:
        return
    from . import domain_space
    pivot = np.asarray(domain_space.get_pivot(obj), dtype=np.float32)
    for node in nodes:
        if node.node_tree is None:
            continue
        for points, _chain in _point_clouds(node.node_tree):
            if points is None or points.data is None:
                continue
            mesh = points.data
            attribute = mesh.attributes.get("pivot")
            if attribute is None or attribute.data_type != "FLOAT_VECTOR":
                continue
            attribute.data.foreach_set("vector", np.tile(pivot, len(mesh.vertices)))
            mesh.update()
    obj.update_tag()


def capture_build(obj):
    """What one domain object's assembly node draws, as plain data, or None.

    Taken just before a domain object is deleted, so the objects that replace
    it can draw the same copies (:func:`restore_build`). An assembly is drawn
    by a node on each domain object; a split used to delete the chain's object
    and make pieces with no node, collapsing a filament to its one subunit.
    Plain data, because the object it was read from is about to go.
    """
    group = _node_group_of(obj)
    nodes = _existing_assembly_nodes(group) if group is not None else []
    if not nodes or nodes[0].node_tree is None:
        return None
    node = nodes[0]
    clouds = list(_point_clouds(node.node_tree))
    # A domain draws one chain, so its build is one cloud; a per-chain tree
    # only ever sits on a molecule object, which a domain change never replaces.
    if len(clouds) != 1 or clouds[0][1] is not None or clouds[0][0] is None:
        return None
    mesh = clouds[0][0].data
    count = len(mesh.vertices)

    def read(name, width, dtype=float):
        attribute = mesh.attributes.get(name)
        flat = np.zeros(count * width, dtype=dtype)
        if attribute is not None:
            attribute.data.foreach_get("vector" if width == 3 else "value", flat)
        return flat.reshape(count, width) if width == 3 else flat

    from mathutils import Quaternion
    axes, angles, translations = read("axis", 3), read("angle", 1), read("trans", 3)
    operators = [(np.array(Quaternion(axes[i].tolist(), float(angles[i])).to_matrix()),
                  translations[i] / WORLD_SCALE) for i in range(count)]

    prefix = f'nodes["{node.name}"]'
    curves = []
    animation = group.animation_data
    if animation is not None and animation.action is not None:
        from ..utils.animation import get_fcurves_from_action
        for curve in get_fcurves_from_action(animation.action, animation):
            if curve.data_path.startswith(prefix):
                curves.append((curve.data_path[len(prefix):], curve.array_index,
                               [(k.co[0], k.co[1], k.interpolation)
                                for k in curve.keyframe_points]))
    return {
        "tag": node.get(_ASSEMBLY_ID_KEY, ""),
        "operators": operators,
        "sites": point_sites(mesh).tolist(),
        "props": {key: node[key] for key in node.keys()},
        "inputs": {socket.identifier: socket.default_value for socket in node.inputs
                   if socket.type in {"VALUE", "INT", "BOOLEAN"}},
        "curves": curves,
    }


def restore_build(obj, molecule, state):
    """Wire a captured build into ``obj``, as :func:`_wire_assembly_into` would.

    Carries the numbering of each copy, the node's factor and stagger, any
    keyframes on them, and the settings recorded with the build. Does nothing
    to an object that already draws an assembly.
    """
    group = _node_group_of(obj)
    if group is None or _existing_assembly_nodes(group):
        return
    tree = _assembly_node_tree(_build_points_object(
        obj, molecule, state["tag"], state["operators"], state["sites"]))
    node = _add_assembly_node(group, tree)
    if node is None:
        return
    for key, value in state["props"].items():
        node[key] = value
    for socket in node.inputs:
        if socket.identifier in state["inputs"]:
            socket.default_value = state["inputs"][socket.identifier]
    _sync_styles_of(molecule, obj)
    if state["curves"]:
        from ..utils.animation import get_fcurves_from_action
        prefix = f'nodes["{node.name}"]'
        for suffix, index, keys in state["curves"]:
            path = prefix + suffix
            owner_path, attribute = path.rsplit(".", 1)
            owner = group.path_resolve(owner_path)
            for frame, value, _ in keys:
                setattr(owner, attribute, value)
                group.keyframe_insert(path, index=index, frame=frame)
        animation = group.animation_data
        for curve in get_fcurves_from_action(animation.action, animation):
            match = next((keys for suffix, index, keys in state["curves"]
                          if curve.data_path == prefix + suffix
                          and curve.array_index == index), None)
            if match is None:
                continue
            by_frame = {round(frame, 3): mode for frame, _, mode in match}
            for point in curve.keyframe_points:
                mode = by_frame.get(round(point.co[0], 3))
                if mode is not None:
                    point.interpolation = mode
    obj.update_tag()


def reaches(molecule, targets=None) -> bool:
    """Whether the built assembly is wired into exactly these objects.

    ``targets`` as :func:`apply_operators` takes them: None for the whole
    molecule. A build that reaches the same objects can be re-placed in place
    (:func:`update_operator_points`); one that should reach others - a new
    source, a domain split since - has to be built again.
    """
    expected = _target_objects(molecule) if targets is None else list(targets)
    reached = set()
    for obj in _target_objects(molecule):
        group = _node_group_of(obj)
        if group is not None and _existing_assembly_nodes(group):
            reached.add(obj.name)
    return bool(reached) and reached == {obj.name for obj in expected}


def _operators_for(molecule, assembly_id: str):
    """Placements with chain membership expressed in the imported chain names."""
    operators = []
    from .assembly_metadata import read
    chain_map = read(molecule).get('chains', {})
    for transform in _raw_assemblies(molecule).get(str(assembly_id), []):
        if not isinstance(transform, dict):
            continue
        matrix = np.array(transform.get("matrix"), dtype=float)
        if matrix.shape != (4, 4):
            continue
        chains = tuple(dict.fromkeys(chain_map.get(c, c) for c in transform.get('chain_ids', [])))
        operators.append(AssemblyOperator(matrix[:3, :3], matrix[:3, 3], chains))
    return operators


def _wire_assembly_into(obj, group, molecule, assembly_id, operators,
                        sites=None) -> bool:
    """Respect the deposited chain membership on each placement."""
    domain = next((d for d in molecule.domains.values() if d.object == obj), None)
    chain = (molecule._resolve_chain_socket_name(domain.chain_id) if domain is not None
             else _chain_of_ligand(obj))
    if chain is not None:
        chosen = [op for op in operators if not isinstance(op, AssemblyOperator) or chain in op.chain_ids]
        # The numbering belongs to the whole list; a chain that only some
        # placements draw is numbered by its own.
        kept = sites if len(chosen) == len(operators) else None
        tree = _assembly_node_tree(_build_points_object(obj, molecule, assembly_id, chosen, kept))
    else:
        chains = list(obj.get('chain_ids', []))
        selections = [[op for op in operators if not isinstance(op, AssemblyOperator) or c in op.chain_ids]
                      for c in chains]
        if all(len(ops) == len(operators) for ops in selections):
            tree = _assembly_node_tree(_build_points_object(
                obj, molecule, assembly_id, operators, sites))
        else:
            tree = _chain_assembly_tree(obj, molecule, assembly_id, selections)
    node = _add_assembly_node(group, tree)
    if node is None:
        return False

    node[_ASSEMBLY_ID_KEY] = str(assembly_id)
    _sync_styles_of(molecule, obj)
    return True


def _chain_of_ligand(obj):
    """The chain a ligand's atoms are all of, or None for anything else."""
    from . import hetero_groups
    index = hetero_groups.chain_index(obj)
    chains = list(obj.get('chain_ids', []))
    return chains[index] if index is not None and 0 <= index < len(chains) else None


def _build_points_object(obj, molecule, assembly_id, operators, sites=None):
    """One point per operator, carrying that operator's rotation.

    The position is not simply the operator's translation. ProteinBlender's
    node tree has already shifted the geometry by ``-pivot`` by the time our
    node sees it, so for a point ``co`` the tree is handing us ``co - pivot``
    and we need the copy to land at ``R @ co + s*t - pivot``. Solving for the
    translation to apply to what we actually receive:

        R @ (co - pivot) + x  ==  R @ co + s*t - pivot
        x                     ==  R @ pivot + s*t - pivot

    Miss that term and every copy is offset by the pivot, which for a domain
    is nowhere near the origin.
    """
    pivot = _object_pivot(obj)

    name = f".pb_assembly_{molecule.identifier}_{assembly_id}_{obj.name}"

    existing = bpy.data.objects.get(name)
    if existing is not None:
        bpy.data.objects.remove(existing, do_unlink=True)

    mesh = bpy.data.meshes.new(name)
    numbered = list(sites) if sites is not None else list(range(len(operators)))
    _write_points(mesh, operators, pivot, sites, _tints(molecule, obj, numbered),
                  _hidden(molecule, obj, numbered), _styles(molecule, obj, numbered))

    points = bpy.data.objects.new(name, mesh)
    points[_ASSEMBLY_OWNER_KEY] = molecule.object
    points.hide_viewport = True
    points.hide_render = True
    points.hide_select = True
    for collection in obj.users_collection:
        collection.objects.link(points)
        break
    else:
        bpy.context.scene.collection.objects.link(points)

    return points


def _add_assembly_node(group, tree):
    """Instance the incoming geometry onto the operator points."""
    if tree is None:
        return None

    from ..utils.molecularnodes.blender import nodes as mn_nodes

    node = group.nodes.new("GeometryNodeGroup")
    node.node_tree = tree
    node.name = ASSEMBLY_NODE_NAME
    mn_nodes.insert_last_node(group, node)

    # Re-resolve by name: insert_last_node ran nodes.new(), and any reference
    # held across that is no longer safe to touch.
    return next((n for n in group.nodes if n.name.startswith(ASSEMBLY_NODE_NAME)),
                None)


def _chain_selection(tree, geometry, index):
    """Separate a styled chain, including source geometry wrapped in instances."""
    realize = tree.nodes.new('GeometryNodeRealizeInstances')
    tree.links.new(geometry, realize.inputs[0])
    attr = tree.nodes.new('GeometryNodeInputNamedAttribute')
    attr.data_type = 'INT'
    attr.inputs['Name'].default_value = 'chain_id'
    compare = tree.nodes.new('FunctionNodeCompare')
    compare.data_type = 'INT'
    compare.operation = 'EQUAL'
    # Blender 5.2 exposes only the active typed sockets; earlier versions keep
    # the other socket types hidden in the collection.
    inputs = [s for s in compare.inputs if s.type == 'INT' and s.enabled]
    tree.links.new(attr.outputs['Attribute'], inputs[0])
    inputs[1].default_value = index
    separate = tree.nodes.new('GeometryNodeSeparateGeometry')
    separate.domain = 'POINT'
    tree.links.new(realize.outputs[0], separate.inputs['Geometry'])
    tree.links.new(compare.outputs[0], separate.inputs['Selection'])
    return separate.outputs['Selection']


def _chain_assembly_tree(obj, molecule, assembly_id, selections):
    name = f'Assembly pb_assembly_{molecule.identifier}_{assembly_id}_{obj.name}_chains'
    tree = bpy.data.node_groups.new(name, 'GeometryNodeTree')
    tree[_ASSEMBLY_OWNER_KEY] = molecule.object
    tree.interface.new_socket('Geometry', in_out='INPUT', socket_type='NodeSocketGeometry')
    for name, default in ((FACTOR_SOCKET, 1.0), (STAGGER_SOCKET, 0.0)):
        socket = tree.interface.new_socket(name, in_out='INPUT', socket_type='NodeSocketFloat')
        socket.min_value, socket.max_value, socket.default_value = 0.0, 1.0, default
    tree.interface.new_socket('Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')
    source = tree.nodes.new('NodeGroupInput')
    output = tree.nodes.new('NodeGroupOutput')
    join = tree.nodes.new('GeometryNodeJoinGeometry')
    tree.links.new(join.outputs[0], output.inputs[0])
    for index, operators in enumerate(selections):
        if not operators:
            continue
        points = _build_points_object(obj, molecule, f'{assembly_id}_chain{index}', operators)
        branch = _assembly_node_tree(points)
        branch['pb_assembly_chain'] = index
        node = tree.nodes.new('GeometryNodeGroup')
        node.node_tree = branch
        tree.links.new(_chain_selection(tree, source.outputs[0], index), node.inputs[0])
        for name in (FACTOR_SOCKET, STAGGER_SOCKET):
            tree.links.new(source.outputs[name], node.inputs[name])
        tree.links.new(node.outputs[0], join.inputs[0])
    return tree


def _assembly_node_tree(points):
    """Geometry in, the same geometry placed at every operator out."""
    name = f"Assembly {points.name.lstrip('.')}"
    existing = bpy.data.node_groups.get(name)
    if existing is not None:
        bpy.data.node_groups.remove(existing)

    tree = bpy.data.node_groups.new(name, "GeometryNodeTree")
    tree['pb_assembly_points'] = points
    if points.get(_ASSEMBLY_OWNER_KEY) is not None:
        tree[_ASSEMBLY_OWNER_KEY] = points[_ASSEMBLY_OWNER_KEY]
    tree.interface.new_socket("Geometry", in_out="INPUT",
                              socket_type="NodeSocketGeometry")
    factor = tree.interface.new_socket(
        FACTOR_SOCKET, in_out="INPUT", socket_type="NodeSocketFloat")
    factor.min_value, factor.max_value, factor.default_value = 0.0, 1.0, 1.0
    stagger = tree.interface.new_socket(
        STAGGER_SOCKET, in_out="INPUT", socket_type="NodeSocketFloat")
    stagger.min_value, stagger.max_value, stagger.default_value = 0.0, 1.0, 0.0
    tree.interface.new_socket("Geometry", in_out="OUTPUT",
                              socket_type="NodeSocketGeometry")

    node = tree.nodes.new
    link = tree.links.new

    group_in = node("NodeGroupInput");  group_in.location = (-900, 0)
    group_out = node("NodeGroupOutput"); group_out.location = (700, 0)

    def attribute(attr_name, data_type, y):
        reader = node("GeometryNodeInputNamedAttribute")
        reader.location = (-900, y)
        reader.data_type = data_type
        reader.inputs["Name"].default_value = attr_name
        return reader.outputs["Attribute"]

    axis = attribute("axis", "FLOAT_VECTOR", -200)
    trans = attribute("trans", "FLOAT_VECTOR", -340)
    pivot_attr = attribute("pivot", "FLOAT_VECTOR", -480)
    angle = attribute("angle", "FLOAT", -620)
    delay = attribute("delay", "FLOAT", -760)

    def math(operation, a, b=None, loc=(0, 0)):
        m = node("ShaderNodeMath")
        m.operation = operation
        m.location = loc
        _plug(link, m.inputs[0], a)
        if b is not None:
            _plug(link, m.inputs[1], b)
        return m.outputs[0]

    def vector_math(operation, a, b=None, loc=(0, 0), scale=None):
        m = node("ShaderNodeVectorMath")
        m.operation = operation
        m.location = loc
        _plug(link, m.inputs[0], a)
        if b is not None:
            _plug(link, m.inputs[1], b)
        if scale is not None:
            _plug(link, m.inputs["Scale"], scale)
        return m.outputs["Vector"]

    # Each copy waits for its share of the timeline before it starts moving.
    # With Stagger at 0 every copy shares the same factor and they assemble
    # together; at 1 the last copy only begins as the first one finishes.
    start = math("MULTIPLY", delay, group_in.outputs[STAGGER_SOCKET], loc=(-650, -700))
    # Even maximum delay must finish at progress 1 (and start at 0).
    start = math("MINIMUM", start, 0.9999, loc=(-580, -760))
    span = math("SUBTRACT", 1.0, start, loc=(-500, -700))
    safe_span = math("MAXIMUM", span, 1e-4, loc=(-350, -700))
    elapsed = math("SUBTRACT", group_in.outputs[FACTOR_SOCKET], start, loc=(-350, -560))
    raw = math("DIVIDE", elapsed, safe_span, loc=(-200, -620))

    clamp = node("ShaderNodeClamp")
    clamp.location = (-50, -620)
    link(raw, clamp.inputs["Value"])
    clamp.inputs["Min"].default_value = 0.0
    clamp.inputs["Max"].default_value = 1.0
    local_factor = clamp.outputs["Result"]

    # Rotating about the operator's own axis by a fraction of its angle is the
    # exact interpolation from the identity to that operator.
    partial_angle = math("MULTIPLY", angle, local_factor, loc=(100, -500))
    rotation = node("FunctionNodeAxisAngleToRotation")
    rotation.location = (250, -420)
    link(axis, rotation.inputs["Axis"])
    link(partial_angle, rotation.inputs["Angle"])

    # The tree has already shifted geometry by -pivot, so a copy belongs at
    # rotate(pivot) - pivot + factor * translation. At factor 0 that is zero,
    # putting every copy back exactly on the asymmetric unit.
    rotate_pivot = node("FunctionNodeRotateVector")
    rotate_pivot.location = (400, -250)
    link(pivot_attr, rotate_pivot.inputs["Vector"])
    link(rotation.outputs["Rotation"], rotate_pivot.inputs["Rotation"])

    swung = vector_math("SUBTRACT", rotate_pivot.outputs["Vector"], pivot_attr,
                        loc=(550, -250))
    moved = vector_math("SCALE", trans, scale=local_factor, loc=(550, -400))
    position = vector_math("ADD", swung, moved, loc=(700, -320))

    object_info = node("GeometryNodeObjectInfo")
    object_info.location = (-650, 200)
    object_info.transform_space = "ORIGINAL"
    object_info.inputs["Object"].default_value = points

    set_position = node("GeometryNodeSetPosition")
    set_position.location = (250, 200)
    link(object_info.outputs["Geometry"], set_position.inputs["Geometry"])
    link(position, set_position.inputs["Position"])

    to_instance = node("GeometryNodeGeometryToInstance")
    to_instance.location = (-650, 60)
    link(group_in.outputs[0], to_instance.inputs[0])

    instance_on = node("GeometryNodeInstanceOnPoints")
    instance_on.location = (500, 120)
    link(set_position.outputs["Geometry"], instance_on.inputs["Points"])
    link(to_instance.outputs[0], instance_on.inputs["Instance"])
    link(rotation.outputs["Rotation"], instance_on.inputs["Rotation"])
    instance_on.name = "PB Instance Copies"
    stage = _tint_stage(tree, ("PB Instance Copies", 0))
    tree.links.new(stage, next(n for n in tree.nodes
                               if n.type == "GROUP_OUTPUT").inputs[0])

    if hasattr(tree, "color_tag"):
        tree.color_tag = "GEOMETRY"
    return tree


#: The per-copy color each point carries, as (red, green, blue, strength).
#: Strength 0 leaves a copy its own color; 1 paints it this color.
TINT_ATTRIBUTE = "pb_tint"

#: Name of the node that starts the tint stage, to find it again.
TINT_NODE_NAME = "PB Tint Realize"

#: The per-copy flag that takes a copy out of the drawing (``write_hidden``).
HIDDEN_ATTRIBUTE = "pb_hidden"

#: Name of the node that drops the hidden copies, to find it again.
HIDE_NODE_NAME = "PB Hide"


def _hide_stage(tree, copies_from):
    """Drop the copies whose point is marked hidden, before any is realized.

    The flag rides from the point to its instance, as the tint does, and a
    cloud without it hides nothing. The points stay where they are, so a
    hidden copy keeps its place in the arrival order and comes back where it
    was. Returns ``(node name, output index)`` of what is left.
    """
    made = {}
    for name, kind, location in (
            ("PB Hide Flag", "GeometryNodeInputNamedAttribute", (700, -300)),
            (HIDE_NODE_NAME, "GeometryNodeDeleteGeometry", (900, 120))):
        created = tree.nodes.new(kind)
        created.name = name
        created.location = location
        made[name] = created.name
    flag, drop = tree.nodes[made["PB Hide Flag"]], tree.nodes[made[HIDE_NODE_NAME]]
    flag.data_type = "BOOLEAN"
    flag.inputs["Name"].default_value = HIDDEN_ATTRIBUTE
    drop.domain = "INSTANCE"
    source_name, source_index = copies_from
    tree.links.new(tree.nodes[source_name].outputs[source_index], drop.inputs["Geometry"])
    tree.links.new(_socket(flag, "Attribute", outputs=True), drop.inputs["Selection"])
    return drop.name, 0


def has_hide_stage(tree) -> bool:
    """Whether an assembly tree can hide its copies (older builds cannot)."""
    return any(n.name == HIDE_NODE_NAME for n in tree.nodes)


def ensure_hide_stage(molecule) -> int:
    """Splice the hide stage into painting trees built before it existed.

    It goes in front of the tint stage's realize, so a hidden copy is neither
    drawn nor painted. Returns how many trees were given one.
    """
    added = 0
    for tree in _tint_trees(molecule):
        if has_hide_stage(tree):
            continue
        realize = tree.nodes[TINT_NODE_NAME]
        links = realize.inputs["Geometry"].links
        if not links:
            continue
        source = links[0].from_socket
        index = list(source.node.outputs).index(source)
        name, out = _hide_stage(tree, (source.node.name, index))
        tree.links.new(tree.nodes[name].outputs[out],
                       tree.nodes[TINT_NODE_NAME].inputs["Geometry"])
        added += 1
    return added


def _tint_trees(molecule):
    """The assembly trees of ``molecule`` that have a tint stage."""
    for obj in _target_objects(molecule):
        group = _node_group_of(obj)
        if group is None:
            continue
        for node in _existing_assembly_nodes(group):
            if node.node_tree is None:
                continue
            for tree in _point_trees(node.node_tree):
                if has_tint_stage(tree):
                    yield tree


def _socket(node, name, kind=None, outputs=False):
    """A node's socket by name - the active one, where a type has several.

    Blender 5.2 exposes only the sockets of a node's active type; earlier
    versions keep the others in the collection, hidden.
    """
    sockets = node.outputs if outputs else node.inputs
    return next(s for s in sockets if s.name == name and s.enabled
                and (kind is None or s.type == kind))


def _tint_stage(tree, copies_from):
    """Paint the copies that carry a tint, and leave the rest as instances.

    A copy is an instance of the one styled geometry, so it cannot be a color
    of its own while it stays one. The copies with a tint are realized - only
    those, so a filament of hundreds with three subunits picked out realizes
    three - and their ``Color`` attribute, which every style's material reads,
    is mixed towards the tint by its strength. Each point's tint rides along
    from the point to its instance and from the instance to the atoms it
    realizes.

    ``copies_from`` is ``(node name, output index)`` of the instanced copies;
    the hidden ones are dropped first (:func:`_hide_stage`).
    Every node is made first and wired by name afterwards: ``nodes.new()``
    can reallocate the collection under any pointer held across it.
    Returns the stage's output socket.
    """
    copies_from = _hide_stage(tree, copies_from)
    made = {}
    for name, kind, location in (
            ("PB Tint", "GeometryNodeInputNamedAttribute", (700, -500)),
            ("PB Tint Split", "FunctionNodeSeparateColor", (900, -500)),
            ("PB Tint Test", "FunctionNodeCompare", (1100, -400)),
            (TINT_NODE_NAME, "GeometryNodeRealizeInstances", (1100, 120)),
            ("PB Tint Own Color", "GeometryNodeInputNamedAttribute", (1100, -650)),
            ("PB Tint Paint", "FunctionNodeCombineColor", (1100, -800)),
            ("PB Tint Mix", "ShaderNodeMix", (1300, -600)),
            ("PB Tint Store", "GeometryNodeStoreNamedAttribute", (1500, 120))):
        created = tree.nodes.new(kind)
        created.name = name
        created.location = location
        made[name] = created.name
    nodes = {name: tree.nodes[actual] for name, actual in made.items()}
    link = tree.links.new

    tint, split = nodes["PB Tint"], nodes["PB Tint Split"]
    tint.data_type = "FLOAT_COLOR"
    tint.inputs["Name"].default_value = TINT_ATTRIBUTE
    link(_socket(tint, "Attribute", outputs=True), split.inputs[0])
    alpha = _socket(split, "Alpha", outputs=True)

    tinted = nodes["PB Tint Test"]
    tinted.data_type = "FLOAT"
    tinted.operation = "GREATER_THAN"
    first, second = [x for x in tinted.inputs if x.type == "VALUE" and x.enabled][:2]
    link(alpha, first)
    second.default_value = 1e-4

    realize = nodes[TINT_NODE_NAME]
    source_name, source_index = copies_from
    link(tree.nodes[source_name].outputs[source_index], realize.inputs["Geometry"])
    link(tinted.outputs[0], realize.inputs["Selection"])

    own, paint = nodes["PB Tint Own Color"], nodes["PB Tint Paint"]
    own.data_type = "FLOAT_COLOR"
    own.inputs["Name"].default_value = "Color"
    for channel in ("Red", "Green", "Blue"):
        link(_socket(split, channel, outputs=True), paint.inputs[channel])
    paint.inputs["Alpha"].default_value = 1.0

    mix = nodes["PB Tint Mix"]
    mix.data_type = "RGBA"
    mix.blend_type = "MIX"
    link(alpha, _socket(mix, "Factor", "VALUE"))
    link(_socket(own, "Attribute", outputs=True), _socket(mix, "A", "RGBA"))
    link(paint.outputs[0], _socket(mix, "B", "RGBA"))

    store = nodes["PB Tint Store"]
    store.data_type = "FLOAT_COLOR"
    store.domain = "POINT"
    store.inputs["Name"].default_value = "Color"
    link(realize.outputs[0], store.inputs["Geometry"])
    link(tinted.outputs[0], store.inputs["Selection"])
    link(_socket(mix, "Result", "RGBA", outputs=True), _socket(store, "Value", "RGBA"))
    return store.outputs[0]


#: The per-copy style each point carries: 0 for its chain's own style, else
#: that style's number (``visual_style.NUMBERED_STYLE_ITEMS``).
STYLE_ATTRIBUTE = "pb_style"

#: The assembly tree's inputs that bring in the chain's colored atoms, and
#: which of them its style draws, for its subunits' own styles to draw too.
ATOMS_SOCKET = "Atoms"
ATOMS_SELECTION_SOCKET = "Atoms Selection"

#: Names of the nodes that put each copy in its own style.
STYLE_JOIN_NAME = "PB Style Join"
_STYLE_FLAG_NAME = "PB Style Flag"
_OWN_STYLE_NAME = "PB Style Own"
_STYLE_BRANCH = "PB Style "          # + style, then " Instance", " Test", " Copies"


def has_style_stage(tree) -> bool:
    """Whether an assembly tree can draw its copies in styles of their own."""
    return any(n.name == STYLE_JOIN_NAME for n in tree.nodes)


def sync_style_stage(molecule) -> None:
    """Give each chain's assembly tree a way to draw every style its subunits
    are set to, and no other.

    A copy is an instance of the chain's one styled geometry. A subunit with
    a style of its own is drawn from the chain's colored atoms passed through
    that style, instanced on its point instead (:func:`_style_stage`); the
    hide and tint stages after it treat it as any other copy. A style no
    subunit of the chain uses any more is taken out, so it costs nothing.
    """
    from . import subunit_colors

    overrides = subunit_colors.style_overrides(molecule)
    for obj in _target_objects(molecule):
        chain = subunit_colors.chain_of(molecule, obj)
        if chain is None:
            continue
        group = _node_group_of(obj)
        if group is None:
            continue
        wanted = sorted({style for name, style in overrides.items()
                         if subunit_colors.parse_key(name)[1] == chain})
        for node in _existing_assembly_nodes(group):
            tree = node.node_tree
            # A deposited assembly's per-chain tree has no subunits to style.
            if tree is None or tree.get('pb_assembly_points') is None:
                continue
            if not wanted and not has_style_stage(tree):
                continue
            _style_stage(tree, wanted, obj)
            _wire_atoms(group, node.name, obj)


def _sync_styles_of(molecule, obj) -> None:
    """:func:`sync_style_stage`, for a build just wired into ``obj``."""
    from . import subunit_colors
    try:
        if subunit_colors.style_overrides(molecule):
            sync_style_stage(molecule)
    except ReferenceError:
        pass


def _style_stage(tree, wanted, obj) -> None:
    """Make ``tree`` draw each copy in the style its point names.

    The copies of the chain's own style keep their instance node, which now
    takes only the points naming no style; each style in ``wanted`` gets a
    branch that draws the atoms in it and instances that on its own points;
    a join hands all of them on to the hide stage. Every node is made first
    and wired by name afterwards: ``nodes.new()`` can reallocate the
    collection under any pointer held across it.
    """
    from . import visual_style

    interface = tree.interface
    present = {item.name for item in interface.items_tree
               if getattr(item, "in_out", None) == "INPUT"}
    if ATOMS_SOCKET not in present:
        interface.new_socket(ATOMS_SOCKET, in_out="INPUT", socket_type="NodeSocketGeometry")
    if ATOMS_SELECTION_SOCKET not in present:
        socket = interface.new_socket(ATOMS_SELECTION_SOCKET, in_out="INPUT",
                                      socket_type="NodeSocketBool")
        socket.default_value = True

    if not has_style_stage(tree):
        made = {}
        for name, kind, location in (
                (_STYLE_FLAG_NAME, "GeometryNodeInputNamedAttribute", (250, 400)),
                (_OWN_STYLE_NAME, "FunctionNodeCompare", (400, 400)),
                (STYLE_JOIN_NAME, "GeometryNodeJoinGeometry", (650, 120))):
            created = tree.nodes.new(kind)
            created.name = name
            created.location = location
            made[name] = created.name
        flag = tree.nodes[made[_STYLE_FLAG_NAME]]
        flag.data_type = "INT"
        flag.inputs["Name"].default_value = STYLE_ATTRIBUTE
        own = tree.nodes[made[_OWN_STYLE_NAME]]
        own.data_type = "INT"
        own.operation = "EQUAL"
        first, second = [x for x in own.inputs if x.type == "INT" and x.enabled][:2]
        tree.links.new(_socket(flag, "Attribute", outputs=True), first)
        second.default_value = 0
        copies = tree.nodes["PB Instance Copies"]
        tree.links.new(own.outputs[0], copies.inputs["Selection"])
        # Whatever took the copies now takes them all, joined.
        onward = [link.to_socket for link in tree.links
                  if link.from_node.name == "PB Instance Copies"]
        join = tree.nodes[made[STYLE_JOIN_NAME]]
        tree.links.new(tree.nodes["PB Instance Copies"].outputs[0], join.inputs[0])
        for socket in onward:
            tree.links.new(join.outputs[0], socket)

    branches = {n.name[len(_STYLE_BRANCH):] for n in tree.nodes
                if n.name.startswith(_STYLE_BRANCH) and n.type == "GROUP"}
    for style in branches - set(wanted):
        for suffix in ("", " Instance", " Test", " Copies"):
            node = tree.nodes.get(f"{_STYLE_BRANCH}{style}{suffix}")
            if node is not None:
                tree.nodes.remove(node)

    for offset, style in enumerate(wanted):
        if style not in branches:
            _style_branch(tree, style, offset)
        _match_own_style(tree.nodes[f"{_STYLE_BRANCH}{style}"],
                         visual_style.find_style_node(obj))


def _style_branch(tree, style, offset) -> None:
    """Draw the chain's atoms in ``style`` on the points that name it."""
    from . import visual_style

    y = -1000 - 300 * offset
    made = {}
    for suffix, kind, x in (("", "GeometryNodeGroup", -300),
                            (" Instance", "GeometryNodeGeometryToInstance", -50),
                            (" Test", "FunctionNodeCompare", 150),
                            (" Copies", "GeometryNodeInstanceOnPoints", 400)):
        created = tree.nodes.new(kind)
        created.name = f"{_STYLE_BRANCH}{style}{suffix}"
        created.location = (x, y)
        made[suffix] = created.name
    nodes = {suffix: tree.nodes[name] for suffix, name in made.items()}
    link = tree.links.new
    group_in = next(n for n in tree.nodes if n.type == "GROUP_INPUT")
    copies = tree.nodes["PB Instance Copies"]

    styled = nodes[""]
    styled.node_tree = visual_style.style_tree(style)
    link(group_in.outputs[ATOMS_SOCKET], styled.inputs["Atoms"])
    link(group_in.outputs[ATOMS_SELECTION_SOCKET], styled.inputs["Selection"])
    link(styled.outputs[0], nodes[" Instance"].inputs[0])

    test = nodes[" Test"]
    test.data_type = "INT"
    test.operation = "EQUAL"
    first, second = [x for x in test.inputs if x.type == "INT" and x.enabled][:2]
    link(_socket(tree.nodes[_STYLE_FLAG_NAME], "Attribute", outputs=True), first)
    second.default_value = visual_style.style_number(style)

    placed = nodes[" Copies"]
    for name in ("Points", "Rotation"):
        source = copies.inputs[name].links
        if source:
            link(source[0].from_socket, placed.inputs[name])
    link(nodes[" Instance"].outputs[0], placed.inputs["Instance"])
    link(test.outputs[0], placed.inputs["Selection"])
    link(placed.outputs[0], tree.nodes[STYLE_JOIN_NAME].inputs[0])


def _match_own_style(branch, own) -> None:
    """Give a subunit's style the chain's material and quality, so it is lit,
    shaded and made as finely as the rest; its other settings are its own."""
    if own is None:
        return
    for name, kind in (("Material", "MATERIAL"), ("Quality", "INT")):
        mine = next((s for s in branch.inputs if s.name == name and s.type == kind), None)
        theirs = next((s for s in own.inputs if s.name == name and s.type == kind), None)
        # Only when it differs: this runs on every frame a color is keyed.
        if (mine is None or theirs is None or theirs.is_linked
                or mine.default_value == theirs.default_value):
            continue
        mine.default_value = theirs.default_value


def _wire_atoms(group, node_name, obj) -> None:
    """Feed an assembly node the atoms its chain's own style draws, and which."""
    from . import visual_style

    own = visual_style.find_style_node(obj)
    node = group.nodes.get(node_name)
    if own is None or node is None or own.id_data != group:
        return
    for theirs, mine in (("Atoms", ATOMS_SOCKET), ("Selection", ATOMS_SELECTION_SOCKET)):
        source = own.inputs.get(theirs)
        target = node.inputs.get(mine)
        if source is None or target is None:
            continue
        if source.links:
            if not (target.links and target.links[0].from_socket == source.links[0].from_socket):
                group.links.new(source.links[0].from_socket, target)
        elif (hasattr(source, "default_value")
              and target.default_value != source.default_value):
            target.default_value = source.default_value


def has_tint_stage(tree) -> bool:
    """Whether an assembly tree can paint its copies (older builds cannot)."""
    return any(n.name == TINT_NODE_NAME for n in tree.nodes)


def _point_trees(tree):
    """The trees under ``tree`` that instance copies onto a point cloud."""
    if tree.get('pb_assembly_points') is not None:
        yield tree
        return
    for node in tree.nodes:
        if node.type == 'GROUP' and node.node_tree is not None:
            yield from _point_trees(node.node_tree)


def ensure_tint_stage(molecule) -> int:
    """Splice the tint stage into assembly trees built before it existed.

    Returns how many trees were given one. A tree built since has it already.
    """
    added = 0
    for obj in _target_objects(molecule):
        group = _node_group_of(obj)
        if group is None:
            continue
        for node in _existing_assembly_nodes(group):
            if node.node_tree is None:
                continue
            for tree in _point_trees(node.node_tree):
                if has_tint_stage(tree):
                    continue
                output = next((n for n in tree.nodes if n.type == 'GROUP_OUTPUT'), None)
                if output is None or not output.inputs[0].links:
                    continue
                source = output.inputs[0].links[0].from_socket
                index = list(source.node.outputs).index(source)
                stage = _tint_stage(tree, (source.node.name, index))
                output = next(n for n in tree.nodes if n.type == 'GROUP_OUTPUT')
                tree.links.new(stage, output.inputs[0])
                added += 1
    return added


def _plug(link, socket, value):
    """Link ``value`` into ``socket`` if it is a socket, else set it."""
    if hasattr(value, "is_output"):
        link(value, socket)
    else:
        socket.default_value = value


def clear_assembly(molecule) -> bool:
    """Remove every assembly node, restoring the asymmetric unit.

    Returns True if anything was removed.
    """
    removed = False
    # A build that is gone, or about to be replaced, must not come back on
    # the next domain made from a chain it used to cover.
    carry = getattr(molecule, "_carry", None)
    if carry:
        carry["assembly"].clear()
    points, trees = _assembly_datablocks(molecule)

    for obj in _target_objects(molecule):
        group = _node_group_of(obj)
        if group is None:
            continue

        # Re-resolve after every removal: nodes.remove() reallocates the
        # collection, so a list captured up front goes stale mid-loop.
        while True:
            nodes = _existing_assembly_nodes(group)
            if not nodes:
                break
            _unlink_and_remove(group, nodes[0])
            removed = True

    _purge_assembly_datablocks(points, trees)
    return removed


def _assembly_datablocks(molecule):
    """Find this assembly's resources by references, including older files.

    Names are not ownership: `1stm` is a prefix of `1stm_001`. Removing by
    prefix used to delete the second protein's placement data while rebuilding
    the first. Explicit owner references also cover an interrupted half-build.
    """
    points, trees = set(), set()

    def visit(tree):
        if tree is None or tree in trees:
            return
        trees.add(tree)
        points.update(obj for obj, _ in _point_clouds(tree))
        for node in tree.nodes:
            if node.type == 'GROUP' and node.node_tree:
                visit(node.node_tree)

    for _, node in _assembly_nodes(molecule):
        visit(node.node_tree)
    owner = _molecule_object(molecule)
    if owner is not None:
        points.update(obj for obj in bpy.data.objects if obj.get(_ASSEMBLY_OWNER_KEY) == owner)
        trees.update(tree for tree in bpy.data.node_groups if tree.get(_ASSEMBLY_OWNER_KEY) == owner)
    return points, trees


def forget_object(obj) -> None:
    """Take one object out of its protein's assembly, before it is deleted."""
    group = _node_group_of(obj)
    if group is None:
        return
    points, trees = set(), set()

    def visit(tree):
        if tree is None or tree in trees:
            return
        trees.add(tree)
        points.update(cloud for cloud, _ in _point_clouds(tree) if cloud is not None)
        for node in tree.nodes:
            if node.type == 'GROUP' and node.node_tree and node.node_tree.get(_ASSEMBLY_OWNER_KEY):
                visit(node.node_tree)

    for node in _existing_assembly_nodes(group):
        visit(node.node_tree)
    while _existing_assembly_nodes(group):
        _unlink_and_remove(group, _existing_assembly_nodes(group)[0])
    _purge_assembly_datablocks(points, trees)


def _purge_assembly_datablocks(points, trees) -> None:
    """Drop the exact point clouds and node groups captured before unlinking."""
    for obj in points:
        mesh = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if mesh is not None and mesh.users == 0:
            bpy.data.meshes.remove(mesh)

    while True:
        unused = [tree for tree in trees if not tree.users]
        if not unused:
            break
        for tree in unused:
            trees.remove(tree)
            bpy.data.node_groups.remove(tree)


def _unlink_and_remove(group, node) -> None:
    """Take a node out of the chain, reconnecting what it sat between."""
    upstream = None
    if node.inputs and node.inputs[0].links:
        upstream = node.inputs[0].links[0].from_socket

    downstream = [link.to_socket for link in node.outputs[0].links] if node.outputs else []

    group.nodes.remove(node)

    if upstream is not None:
        for socket in downstream:
            group.links.new(upstream, socket)


# --------------------------------------------------------------------------
# Animation
# --------------------------------------------------------------------------

def _assembly_nodes(molecule):
    """Every assembly node across the molecule's objects, freshly resolved."""
    for obj in _target_objects(molecule):
        group = _node_group_of(obj)
        if group is None:
            continue
        for node in _existing_assembly_nodes(group):
            yield group, node


def set_assembly_factor(molecule, factor: float, stagger: Optional[float] = None) -> bool:
    """How far through assembling the copies are.

    0 leaves every copy sitting on the asymmetric unit, 1 is the deposited
    assembly, and anything between is a real intermediate - each copy rotated
    part of the way about its own operator's axis.
    """
    touched = False
    for _group, node in _assembly_nodes(molecule):
        _set_socket(node, FACTOR_SOCKET, float(factor))
        if stagger is not None:
            _set_socket(node, STAGGER_SOCKET, float(stagger))
        touched = True
    return touched


def get_assembly_factor(molecule) -> Optional[float]:
    for _group, node in _assembly_nodes(molecule):
        socket = node.inputs.get(FACTOR_SOCKET)
        if socket is not None:
            return float(socket.default_value)
    return None


def get_assembly_stagger(molecule) -> Optional[float]:
    for _group, node in _assembly_nodes(molecule):
        socket = node.inputs.get(STAGGER_SOCKET)
        if socket is not None:
            return float(socket.default_value)
    return None


def keyframe_assembly(molecule, frame: Optional[int] = None) -> int:
    """Key the current factor on every assembly node.

    Keyed on the nodes themselves rather than on a scene property, so the
    animation travels with the .blend and survives the molecule being
    renamed or reselected. Returns how many sockets were keyed.
    """
    if frame is None:
        frame = bpy.context.scene.frame_current

    keyed = 0
    for group, node in _assembly_nodes(molecule):
        socket = node.inputs.get(FACTOR_SOCKET)
        if socket is None:
            continue
        try:
            index = list(node.inputs).index(socket)
            group.keyframe_insert(
                data_path=f'nodes["{node.name}"].inputs[{index}].default_value',
                frame=frame)
            keyed += 1
        except Exception:
            logger.exception("could not keyframe the assembly factor on %s",
                             group.name)
    return keyed


def _set_socket(node, name: str, value) -> None:
    socket = node.inputs.get(name)
    if socket is None:
        logger.warning("assembly node has no %r input", name)
        return
    try:
        socket.default_value = value
    except (TypeError, AttributeError):
        logger.warning("could not set %r on the assembly node", name)


# --------------------------------------------------------------------------
# Trimming an assembly down
# --------------------------------------------------------------------------

def _atom_cloud(molecule) -> Optional[np.ndarray]:
    """The molecule's atoms, in mesh units (deposited Angstrom * WORLD_SCALE).

    Read from the raw mesh, which for a MolecularNodes object is the atom point
    cloud itself. Deliberately not the evaluated mesh: an evaluated molecule
    object yields no vertices at all.
    """
    obj = _molecule_object(molecule)
    if obj is None or getattr(obj, "data", None) is None:
        return None
    count = len(obj.data.vertices)
    if not count:
        return None
    flat = np.empty(count * 3, dtype=float)
    obj.data.vertices.foreach_get("co", flat)
    return flat.reshape(count, 3)


def _is_identity_operator(rotation, offset) -> bool:
    return (bool(np.allclose(rotation, np.eye(3), atol=1e-6))
            and bool(np.allclose(offset, 0.0, atol=1e-9)))


# --------------------------------------------------------------------------
# Realizing copies into real objects
# --------------------------------------------------------------------------

#: Above this many copies, realizing comes with a warning. ChimeraX's ``sym``
#: draws its line at the same number: below it, copies are full atomic models;
#: above it they stay graphical clones by default, because a capsid's worth of
#: real models makes a scene slow to work with. Here the user decides - a long
#: filament realized subunit by subunit is a reasonable thing to want - and is
#: told what they are in for.
REALIZE_THRESHOLD = 12


def copy_count(molecule) -> int:
    """How many copies the built assembly draws, original included. 0 if none.

    Read off the point clouds the build wrote, without evaluating anything,
    so it is cheap enough for a dialog to ask while it draws. Where chains
    are placed differently, the object drawn most often is the count.
    """
    if built_assembly_id(molecule) is None:
        return 0
    counts = []
    for obj in _target_objects(molecule):
        group = _node_group_of(obj)
        if group is None:
            continue
        for node in _existing_assembly_nodes(group):
            if node.node_tree is None:
                continue
            counts.append(sum(len(points.data.vertices)
                              for points, _chain in _point_clouds(node.node_tree)
                              if points is not None and points.data is not None))
    return max(counts, default=0)


def copy_placements(molecule):
    """Where every copy of every object is drawn right now.

    One ``(object, node group, placements)`` per object the assembly reaches,
    each placement a ``(rotation, offset, chain, site)`` read back off the
    point cloud the build wrote - so it describes what is on screen, including a
    cutaway, a bend and an assembly caught part-way through assembling, rather
    than what the build was asked for. ``chain`` is set where a placement draws
    one chain of the object and not all of it; ``site`` is which copy of the
    lattice it is, as a filament's subunit colors name it.
    """
    if built_assembly_id(molecule) is None:
        return []

    bpy.context.view_layer.update()
    jobs = []
    for obj in _target_objects(molecule):
        group = _node_group_of(obj)
        nodes = _existing_assembly_nodes(group) if group else []
        if not nodes:
            continue
        placements = []
        for node in nodes:
            factor = float(node.inputs[FACTOR_SOCKET].default_value)
            stagger = float(node.inputs[STAGGER_SOCKET].default_value)
            for points, chain in _point_clouds(node.node_tree):
                operators = _operators_from_points(points, factor, stagger)
                sites = point_sites(points.data) if operators else ()
                placements.extend((rotation, offset, chain, int(site))
                                  for (rotation, offset), site in zip(operators, sites))
        jobs.append((obj, group, placements))
    return jobs


def is_identity_placement(rotation, offset) -> bool:
    """True for the placement that leaves a copy where its original is."""
    return _is_identity_operator(rotation, offset)


def placement_matrix(rotation, offset):
    """A placement as the 4x4 that goes after an object's own world matrix."""
    from mathutils import Matrix as BlenderMatrix

    placement = BlenderMatrix.Identity(4)
    for r in range(3):
        for c in range(3):
            placement[r][c] = float(rotation[r][c])
        placement[r][3] = float(offset[r])
    return placement


def realize_object_copy(obj, group, matrix_world, index, chain=None):
    """One plain object standing at ``matrix_world``, where an instance was.

    For what has no row of its own to copy: the atoms a protein draws itself
    because no chain or domain covers them.
    """
    copy = obj.copy()
    copy.name = f"{obj.name}_copy_{index}"
    copy.data = obj.data                       # atoms stay shared
    copy.animation_data_clear()                # freeze the evaluated placement
    for constraint in list(copy.constraints):
        copy.constraints.remove(constraint)

    # Its own node group, minus the assembly node: the copy is placed by its
    # object transform, so re-instancing inside it would multiply the copies.
    own_group = group.copy()
    own_group.name = f"{group.name}_copy_{index}"
    for node in [n for n in own_group.nodes
                 if n.name.startswith(ASSEMBLY_NODE_NAME)]:
        _unlink_and_remove(own_group, node)
    if chain is not None:
        output = next(n for n in own_group.nodes if n.type == 'GROUP_OUTPUT')
        source = output.inputs[0].links[0].from_socket
        own_group.links.new(_chain_selection(own_group, source, chain), output.inputs[0])

    modifier = next((m for m in copy.modifiers if m.type == "NODES"), None)
    if modifier is not None:
        modifier.node_group = own_group

    for collection in obj.users_collection:
        collection.objects.link(copy)
        break
    else:
        bpy.context.scene.collection.objects.link(copy)

    copy.matrix_world = matrix_world

    return copy


def _point_clouds(tree):
    points = tree.get('pb_assembly_points')
    if points is None:  # Assemblies saved before explicit point-cloud references.
        points = next((n.inputs['Object'].default_value for n in tree.nodes
                       if n.bl_idname == 'GeometryNodeObjectInfo' and n.inputs['Object'].default_value), None)
    if points is not None:
        yield points, tree.get('pb_assembly_chain')
    else:
        for node in tree.nodes:
            if node.type == 'GROUP' and node.node_tree:
                yield from _point_clouds(node.node_tree)


def _operators_of_built_nodes(molecule):
    """Recover one source's current placements (legacy callers)."""
    for _, node in _assembly_nodes(molecule):
        for points, _ in _point_clouds(node.node_tree):
            return _operators_from_points(points, float(node.inputs[FACTOR_SOCKET].default_value),
                                          float(node.inputs[STAGGER_SOCKET].default_value))
    return []


def _operators_from_points(points, factor=1.0, stagger=0.0):
    """(rotation, offset-in-Blender-units) for each copy currently placed.

    Read back off the point cloud a build wrote, so it describes what is
    actually on screen rather than what some panel setting says now.
    """
    from mathutils import Quaternion

    if points is None or points.data is None:
        return []

    mesh = points.data
    count = len(mesh.vertices)
    if not count:
        return []

    def read(name, width):
        attribute = mesh.attributes.get(name)
        if attribute is None:
            return None
        flat = np.empty(count * width, dtype=float)
        attribute.data.foreach_get("vector" if width == 3 else "value", flat)
        return flat.reshape(count, width) if width == 3 else flat

    axes, angles = read("axis", 3), read("angle", 1)
    translations, pivots = read("trans", 3), read("pivot", 3)
    delays = read('delay', 1)
    if axes is None or angles is None or translations is None or pivots is None:
        return []

    operators = []
    for i in range(count):
        start = min(float(delays[i]) * stagger, 0.9999) if delays is not None else 0.0
        progress = float(np.clip((factor - start) / max(1.0 - start, 1e-4), 0.0, 1.0))
        rotation = np.array(
            Quaternion(axes[i].tolist(), float(angles[i]) * progress).to_matrix())
        offset = rotation @ pivots[i] - pivots[i] + translations[i] * progress
        operators.append((rotation, offset))
    return operators


# --------------------------------------------------------------------------
# Cutaway
# --------------------------------------------------------------------------

def cutaway_operators(molecule, operators, normal=(0.0, -1.0, 0.0),
                      offset: float = 0.0):
    """Drop the copies in front of a plane, opening the shell up.

    The canonical virus figure: take the near face off a capsid so the
    interior is visible. Implemented by removing whole copies rather than
    slicing through atoms, which is both what the published figures do and
    what leaves intact subunits around the cut edge instead of a wall of
    severed side chains.

    ``normal`` points at the side to remove, and ``offset`` moves the cut plane
    along it in Angstrom - 0 cuts through the centre of the assembly, positive
    values take away less.

    The identity is *not* privileged here. Unlike the range and contact
    filters, whose job is "show me this subunit's neighbours", a cutaway is
    about the shell as a whole, and exempting the original would leave one
    subunit floating in the opening.
    """
    atoms = _atom_cloud(molecule)
    if atoms is None:
        logger.warning("no atoms to cut against; keeping every copy")
        return list(operators)

    direction = np.array(normal, dtype=float)
    length = float(np.linalg.norm(direction))
    if length < 1e-9:
        logger.warning("cutaway normal has no direction; keeping every copy")
        return list(operators)
    direction = direction / length

    centre = atoms.mean(axis=0)
    plane = offset * WORLD_SCALE

    kept = []
    for operator in operators:
        rotation, translation = operator
        placed = rotation @ centre + np.asarray(translation, dtype=float) * WORLD_SCALE
        if float(np.dot(placed - centre, direction)) > plane:
            continue          # this copy is on the side being removed
        kept.append(operator)

    return kept
