"""Turning an assembly's instanced copies into things the PB Outliner lists.

An instance is one set of atoms drawn many times: nothing to click, nothing to
color differently. Realizing trades that for per-copy identity - and identity
in ProteinBlender means a row in the PB Outliner, because that is where a copy
is selected, colored, hidden and deleted. So a realized copy is never a bare
Blender object if it can be helped:

* an assembly that repeats the whole protein becomes that many proteins;
* one that repeats some of its chains or domains becomes chain and domain
  copies inside the protein, as the chain row's Copy button makes them;
* only atoms that no chain or domain row stands for - a protein whose domains
  have been deleted - still come out as plain objects.
"""

import logging
from dataclasses import dataclass, field

import numpy as np

from ..core import assembly as assembly_core

logger = logging.getLogger(__name__)


@dataclass
class Realized:
    """What a realization made."""

    proteins: list = field(default_factory=list)   # molecule ids
    domains: list = field(default_factory=list)    # domain ids
    objects: list = field(default_factory=list)    # plain objects
    copies: int = 0                                # rows, however many pieces each
    #: Set once the assembly has been taken down. A realization can make
    #: nothing new and still have happened: one copy, drawn away from its
    #: original, is realized by moving the original there.
    done: bool = False

    def __bool__(self):
        return self.done


def realize_warning(copies: int):
    """What to tell someone realizing ``copies`` copies, or None if nothing.

    Above :data:`assembly_core.REALIZE_THRESHOLD` every copy still becomes
    real - this only says what that costs.
    """
    if copies <= assembly_core.REALIZE_THRESHOLD:
        return None
    return (f"{copies} copies is more than {assembly_core.REALIZE_THRESHOLD}: "
            "each is a full copy of the atoms, which can make the scene slow")


def realize_assembly(context, molecule):
    """Replace the built assembly with real copies of what it drew.

    Returns a :class:`Realized` - false, with the assembly left alone, when
    there is nothing but the original to realize. Any number of copies is
    realized; :func:`realize_warning` is what a caller tells the user.
    """
    jobs = assembly_core.copy_placements(molecule)
    result = Realized()
    if not jobs:
        return result

    # Everything read off the assembly is read before it is taken down.
    context.view_layer.update()
    depsgraph = context.evaluated_depsgraph_get()
    world = {obj.name: obj.evaluated_get(depsgraph).matrix_world.copy()
             for obj in _objects_of(molecule)}
    drawn = {obj.name: _moves(placements, world[obj.name])
             for obj, _, placements in jobs}
    groups = {obj.name: group for obj, group, _ in jobs}

    if not any(_split(moves)[0] for moves in drawn.values()):
        return result

    own_atoms = _draws_atoms(depsgraph, molecule.object)
    whole = _moves_of_the_whole_protein(molecule, drawn, own_atoms)
    # A filament's painted subunits, as they look on this frame: each copy
    # keeps its color once it is a protein of its own.
    from ..core import subunit_colors
    painted = subunit_colors.color_values(molecule, context.scene.frame_current)
    # And its hidden ones: realized, each is still made, and hidden as the PB
    # Outliner's eye hides a row, so it can be shown again.
    hidden = subunit_colors.hidden_keys(molecule)
    # And the subunits drawn in a style of their own: realized, each protein
    # is drawn in it.
    styles = subunit_colors.style_overrides(molecule)

    # First, so that a copied protein does not inherit the assembly and draw
    # every copy over again.
    assembly_core.clear_assembly(molecule)
    result.done = True

    if whole is not None:
        _realize_as_proteins(context, molecule, whole, world, result, painted, hidden,
                             styles, _ligand_places(molecule, drawn, whole, world))
    else:
        _realize_within_the_protein(context, molecule, drawn, groups, world,
                                    own_atoms, result, hidden, styles)

    _retire_what_followed_the_assembly(context, molecule, result)
    return result


# ---------------------------------------------------------------------------
# What the assembly drew
# ---------------------------------------------------------------------------

@dataclass
class Move:
    """One copy of one object, as the move that copy makes in the scene.

    A placement is stored in its object's own frame, about that object's own
    pivot, so the same copy reads differently on every chain it draws. In the
    scene it is one move - the form two objects can be compared in, and the
    one that carries any of them to where the copy stood.
    """

    matrix: object                 # mathutils.Matrix, applied before the world matrix
    chain: object = None           # set where only one chain of the object is drawn
    original: bool = False         # the copy that is the original, where it already is
    site: int = 0                  # which copy of the lattice, as subunit colors name it


def _moves(placements, world):
    inverse = world.inverted()
    return [Move(world @ assembly_core.placement_matrix(rotation, offset) @ inverse,
                 chain,
                 chain is None and assembly_core.is_identity_placement(rotation, offset),
                 site)
            for rotation, offset, chain, site in placements]


def _same_moves(first, second) -> bool:
    return (len(first) == len(second)
            and all(np.allclose(np.array(a.matrix), np.array(b.matrix), atol=1e-4)
                    for a, b in zip(first, second)))


def _split(moves):
    """(the moves that need a copy made, whether the original is drawn in place)."""
    extras, kept = _split_kept(moves)
    return extras, kept is not None


def _split_kept(moves):
    """(the moves that need a copy made, the original's own move or None)."""
    extras, kept = [], None
    for move in moves:
        if move.original and kept is None:
            kept = move
        else:
            extras.append(move)
    return extras, kept


def _objects_of(molecule):
    objects = [molecule.object] if molecule.object is not None else []
    objects.extend(d.object for d in molecule.domains.values() if d.object is not None)
    objects.extend(_hetero_objects(molecule))
    return objects


def _hetero_objects(molecule):
    """The protein's ligand, ion and water objects (core/hetero_groups.py)."""
    from ..core.hetero_groups import all_objects
    try:
        return all_objects(molecule)
    except (AttributeError, ReferenceError):
        return []


def _draws_atoms(depsgraph, obj) -> bool:
    """Whether anything is drawn through this object at all.

    A protein object draws only the atoms no chain or domain covers, which in
    a normal import is none of them.
    """
    if obj is None:
        return False
    for instance in depsgraph.object_instances:
        owner = instance.parent if instance.parent is not None else instance.object
        if owner.original.name != obj.name:
            continue
        # A point cloud or a mesh, depending on the style it is drawn in.
        data = instance.object.data
        if len(getattr(data, "points", ())) or len(getattr(data, "vertices", ())):
            return True
    return False


def _moves_of_the_whole_protein(molecule, drawn, own_atoms):
    """The moves, if every one of them draws the whole protein. Otherwise None."""
    if any(move.chain is not None for moves in drawn.values() for move in moves):
        return None

    names = [d.object.name for d in molecule.domains.values() if d.object is not None]
    protein = molecule.object.name if molecule.object is not None else None
    if protein is not None and (protein in drawn or own_atoms):
        names.append(protein)
    if not names or any(name not in drawn for name in names):
        return None

    moves = drawn[names[0]]
    if any(not _same_moves(moves, drawn[name]) for name in names[1:]):
        return None
    return moves


def _ligand_places(molecule, drawn, moves, world):
    """``{id of a move: {ligand's name: where that copy drew it}}``.

    A ligand is against its chain in a copy as it is in the original, unless it
    was moved after the assembly was built: a copy is placed in its object's own
    frame. One that is hidden is drawn nowhere, and goes with its chain.
    """
    from ..core.hetero_groups import is_ligand, is_visible
    ligands = {obj.name: drawn[obj.name] for obj in _hetero_objects(molecule)
               if is_ligand(obj) and is_visible(obj)
               and [m.site for m in drawn.get(obj.name, ())] == [m.site for m in moves]}
    return {id(move): {name: mine[index].matrix @ world[name] for name, mine in ligands.items()}
            for index, move in enumerate(moves)}


# ---------------------------------------------------------------------------
# Whole proteins
# ---------------------------------------------------------------------------

def _stand(context, source, target, mapping, world, move) -> None:
    """Put ``target`` where ``source`` was drawn under ``move``."""
    target.object.matrix_world = move.matrix @ world[source.object.name]
    # Children are placed against their parent's matrix, which has just moved.
    context.view_layer.update()
    for source_id, target_id in mapping.items():
        before = source.domains[source_id].object
        after = target.domains[target_id].object
        if before is None or after is None:
            continue
        after.matrix_world = move.matrix @ world[before.name]
    context.view_layer.update()


def _paint(target, mapping, source, site, painted) -> None:
    """Give ``target``'s domains the subunit colors of copy ``site``.

    A painted subunit's color is mixed into its chain's own color by its
    strength, as the filament drew it.
    """
    from ..core import subunit_colors

    for source_id, target_id in mapping.items():
        domain = source.domains.get(source_id)
        if domain is None or target_id not in target.domains:
            continue
        paint = painted.get(subunit_colors.key(site, str(domain.chain_id)))
        if paint is None or paint[3] <= 0.0:
            continue
        base = tuple(domain.color)
        alpha = base[3] if len(base) > 3 else 1.0
        strength = paint[3]
        mixed = tuple(base[i] * (1.0 - strength) + paint[i] * strength for i in range(3))
        target.update_domain_color(target_id, (*mixed, alpha))


def _draw_in(obj, style) -> None:
    """Draw ``obj`` in ``style``, leaving it selected or not as it was."""
    from ..core import visual_style
    selected = obj.select_get()
    visual_style.apply_style_to_object(obj, style)
    obj.select_set(selected)


def _restyle(target, mapping, source, site, styles) -> None:
    """Draw ``target``'s domains in the styles copy ``site``'s subunits had,
    and the protein too when every one of them had the same."""
    if not styles:
        return
    from ..core import subunit_colors

    given, plain = set(), 0
    for source_id, target_id in mapping.items():
        domain = source.domains.get(source_id)
        if domain is None or target_id not in target.domains:
            continue
        style = styles.get(subunit_colors.key(site, str(domain.chain_id)))
        mine = target.domains[target_id]
        if style is None or mine.object is None:
            plain += 1
            continue
        _draw_in(mine.object, style)
        mine.style = style
        given.add(style)
    if len(given) == 1 and not plain and target.object is not None:
        style = given.pop()
        _draw_in(target.object, style)
        target.style = style


def _conceal(target, mapping, source, site, hidden) -> None:
    """Hide ``target``'s domains that copy ``site`` drew hidden, and the
    protein too once nothing of it is left showing."""
    if not hidden:
        return
    from ..core import subunit_colors

    concealed = shown = 0
    for source_id, target_id in mapping.items():
        domain = source.domains.get(source_id)
        if domain is None or target_id not in target.domains:
            continue
        obj = target.domains[target_id].object
        if obj is None:
            continue
        if subunit_colors.key(site, str(domain.chain_id)) in hidden:
            _hide(obj)
            concealed += 1
        else:
            shown += 1
    if concealed and not shown and target.object is not None:
        _hide(target.object)


def _realize_as_proteins(context, molecule, moves, world, result, painted=None,
                         hidden=(), styles=None, ligands=None) -> None:
    from ..core.hetero_groups import counterparts, stand
    from .molecule_operators import duplicate_molecule

    painted, ligands = painted or {}, ligands or {}
    extras, kept = _split_kept(moves)
    # With the original cut away there is no copy for it to stay as, so it
    # becomes the first of the ones that are left rather than a hidden extra.
    first = None if kept is not None else extras.pop(0)
    own = {i: i for i in molecule.domains}
    # Read before any copy is colored: each copy is colored from the
    # original's own colors, and the original is colored last.
    original_site = (kept or first).site

    # A filament's copies are named for what each one is: tubulin_dimer_3,
    # not Microtubule_copy_3.
    from ..core import filament_presets
    preset = filament_presets.of_molecule(molecule)
    base_name = preset.copy_name if preset is not None else None

    for move in extras:
        copy, mapping = duplicate_molecule(context, molecule, base_name)
        # A copy stays where its instance was drawn. Left with its source's
        # animation it would be carried back onto the source at the next frame.
        copy.object.animation_data_clear()
        _stand(context, molecule, copy, mapping, world, move)
        stand(counterparts(molecule, copy), ligands.get(id(move), {}))
        _paint(copy, mapping, molecule, move.site, painted)
        _restyle(copy, mapping, molecule, move.site, styles)
        _conceal(copy, mapping, molecule, move.site, hidden)
        result.proteins.append(copy.identifier)
        result.copies += 1

    if first is not None:
        _stand(context, molecule, molecule, own, world, first)
        stand(counterparts(molecule, molecule), ligands.get(id(first), {}))
    _paint(molecule, own, molecule, original_site, painted)
    _restyle(molecule, own, molecule, original_site, styles)
    # Last, so no copy was made from an original already hidden.
    _conceal(molecule, own, molecule, original_site, hidden)


# ---------------------------------------------------------------------------
# Some of a protein
# ---------------------------------------------------------------------------

def _hide(obj) -> None:
    """Hide an object as its eye does: a chain's ligands with it."""
    from ..core.hetero_groups import ligands_on, set_visible
    obj.hide_render = True
    obj.hide_set(True)
    for ligand in ligands_on(obj):
        set_visible(ligand, False)


def _settle_originals(objects, moves, world, ligands):
    """Deal with originals the assembly did not draw in place.

    Drawn only elsewhere, an original moves to the first of those places;
    not drawn at all, it is hidden, as the assembly had it. Returns the moves
    that still need a copy made.
    """
    extras, kept = _split(moves)
    if kept:
        return extras
    if not extras:
        for obj in objects:
            _hide(obj)
        return extras
    for obj in objects:
        _stand_at(obj, obj, extras[0], world, ligands)
    return extras[1:]


def _stand_at(original, obj, move, world, ligands) -> None:
    """Put ``obj`` where ``original`` was drawn under ``move``, its ligands too."""
    from ..core.hetero_groups import counterparts, stand
    obj.matrix_world = move.matrix @ world[original.name]
    stand(counterparts(original, obj), ligands[id(move)])


def _original_site(moves):
    """Which copy an original stands as once settled (see :func:`_settle_originals`)."""
    extras, kept = _split_kept(moves)
    if kept is not None:
        return kept.site
    return extras[0].site if extras else None


def _restyle_domains(molecule, domain_ids, site, styles) -> None:
    """Draw those of these domains whose subunit at ``site`` had a style of
    its own in it."""
    if not styles or site is None:
        return
    from ..core import subunit_colors

    for domain_id in domain_ids:
        domain = molecule.domains.get(domain_id)
        if domain is None or domain.object is None:
            continue
        style = styles.get(subunit_colors.key(site, str(domain.chain_id)))
        if style is not None:
            _draw_in(domain.object, style)
            domain.style = style


def _conceal_hidden(molecule, domain_ids, site, hidden) -> None:
    """Hide those of these domains that copy ``site`` drew hidden."""
    if not hidden or site is None:
        return
    from ..core import subunit_colors

    for domain_id in domain_ids:
        domain = molecule.domains.get(domain_id)
        if (domain is not None and domain.object is not None
                and subunit_colors.key(site, str(domain.chain_id)) in hidden):
            _hide(domain.object)


def _realize_within_the_protein(context, molecule, drawn, groups, world,
                                own_atoms, result, hidden=(), styles=None) -> None:
    reached = {domain_id: drawn[domain.object.name]
               for domain_id, domain in molecule.domains.items()
               if domain.object is not None and domain.object.name in drawn}

    # A chain whose every piece was drawn alike is copied as a chain, so each
    # copy is one chain row however many domains the chain is split into.
    done = set()
    for domain_id in list(reached):
        domain = molecule.domains[domain_id]
        if domain_id in done or getattr(domain, "is_copy", False):
            continue
        pieces = molecule.chain_copy_sources(str(domain.chain_id))
        piece_ids = [piece_id for piece_id, _ in pieces]
        if (domain_id not in piece_ids
                or any(piece_id not in reached for piece_id in piece_ids)
                or any(not _same_moves(reached[domain_id], reached[piece_id])
                       for piece_id in piece_ids)):
            continue
        done.update(piece_ids)
        originals = [piece.object for _, piece in pieces]
        original_site = _original_site(reached[domain_id])
        ligands = _ligand_places(molecule, drawn, reached[domain_id], world)
        for move in _settle_originals(originals, reached[domain_id], world, ligands):
            new_ids = molecule.copy_chain(str(domain.chain_id))
            if len(new_ids) != len(originals):
                logger.warning("could not copy chain %s for a realized copy",
                               domain.chain_id)
                continue
            for original, new_id in zip(originals, new_ids):
                _stand_at(original, molecule.domains[new_id].object, move, world, ligands)
            _restyle_domains(molecule, new_ids, move.site, styles)
            _conceal_hidden(molecule, new_ids, move.site, hidden)
            result.domains.extend(new_ids)
            result.copies += 1
        _restyle_domains(molecule, piece_ids, original_site, styles)
        # Last, so no copy was made from an original already hidden.
        _conceal_hidden(molecule, piece_ids, original_site, hidden)

    for domain_id, moves in reached.items():
        if domain_id in done:
            continue
        original = molecule.domains[domain_id].object
        original_site = _original_site(moves)
        ligands = _ligand_places(molecule, drawn, moves, world)
        for move in _settle_originals([original], moves, world, ligands):
            new_id = molecule.copy_domain(domain_id)
            if not new_id:
                logger.warning("could not copy domain %s for a realized copy",
                               domain_id)
                continue
            _stand_at(original, molecule.domains[new_id].object, move, world, ligands)
            _restyle_domains(molecule, [new_id], move.site, styles)
            _conceal_hidden(molecule, [new_id], move.site, hidden)
            result.domains.append(new_id)
            result.copies += 1
        _restyle_domains(molecule, [domain_id], original_site, styles)
        _conceal_hidden(molecule, [domain_id], original_site, hidden)

    # Atoms the protein draws itself have no row to copy.
    protein = molecule.object
    if own_atoms and protein is not None and protein.name in drawn:
        extras, kept = _split(drawn[protein.name])
        for index, move in enumerate(extras):
            result.objects.append(assembly_core.realize_object_copy(
                protein, groups[protein.name], move.matrix @ world[protein.name],
                index, move.chain))
            result.copies += 1
        if not kept:
            _hide(protein)

    from ..core.hetero_groups import home_domain, realize_copies

    # Ions and water have no row to copy either: each copy of them becomes a
    # plain object where it was drawn, like the protein's own atoms. It follows
    # the group's checkbox in the protein's pencil. A ligand was moved, hidden
    # and copied with its chain.
    for obj in _hetero_objects(molecule):
        if obj.name not in drawn or home_domain(molecule, obj) is not None:
            continue
        extras, kept = _split(drawn[obj.name])
        home = world[obj.name].inverted()
        copies = realize_copies(
            obj, [(home @ move.matrix @ world[obj.name], move.chain) for move in extras],
            replaced=not kept)
        result.objects.extend(copies)
        result.copies += len(copies)

    context.view_layer.update()


# ---------------------------------------------------------------------------
# Afterwards
# ---------------------------------------------------------------------------

def _retire_what_followed_the_assembly(context, molecule, result) -> None:
    """A bend rig, symmetry axes and subunit colors and hiding belong to an
    assembly that is now gone. The colors and hiding live on in the realized
    copies; the realized proteins were copied from this one, so they are
    cleared too."""
    from ..core import subunit_colors, symmetry_axes, symmetry_axis_handle, symmetry_bend
    from ..utils.scene_manager import ProteinBlenderScene, build_outliner_hierarchy

    if symmetry_bend.has_bend(molecule):
        symmetry_bend.remove_bend(molecule)
    symmetry_axes.clear_symmetry_axes(molecule)
    symmetry_axis_handle.remove_axis_handle(molecule)
    molecules = ProteinBlenderScene.get_instance().molecules
    for done in [molecule, *(molecules.get(uid) for uid in result.proteins)]:
        if done is not None:
            subunit_colors.forget(done)
    build_outliner_hierarchy(context)
