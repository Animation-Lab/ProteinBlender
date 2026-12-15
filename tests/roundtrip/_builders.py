"""Scene builders for the save/load round-trip lane - one per subsystem.

Each builder populates the scene through the add-on's *public operators* (the
same ones the panels drive) and then **asserts that it actually created the
state it claims to**. That assertion is not decoration: a builder that quietly
fails leaves an empty scene, and an empty scene round-trips perfectly. Every
vacuous pass in the old lane came from exactly that - `pose_count` and
`linker_count` were compared as `0 == 0` in all five cases because no builder
ever made a pose or a linker.

Builders run only in-process (before the save). The snapshot that follows is
generic, so a builder never has to describe what it made - it only has to make
it, and prove it.
"""

from __future__ import annotations

import json

import bpy

import helpers as H


# ---------------------------------------------------------------------------
# Shared setup
# ---------------------------------------------------------------------------

def _build_outliner():
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)


def _chain_rows(mid):
    return [it for it in bpy.context.scene.outliner_items
            if it.item_type == "CHAIN" and it.parent_id == mid]


def _select_rows(item_ids):
    wanted = set(item_ids)
    for it in bpy.context.scene.outliner_items:
        it.is_selected = it.item_id in wanted


def _make_puppet(mid, name, n_chains=2, chain_indices=None):
    """Create a puppet from *n_chains* chains (or the given indices). Returns
    (puppet_id, controller, [chain_item_ids]).

    create_puppet rebuilds scene.outliner_items, so every row captured
    beforehand is dangling afterwards - ids are collected first and the rows
    re-resolved from the rebuilt collection.
    """
    _build_outliner()
    rows = _chain_rows(mid)
    if chain_indices is None:
        chain_indices = range(n_chains)
    chain_ids = [rows[i].item_id for i in chain_indices if i < len(rows)]
    assert len(chain_ids) == len(list(chain_indices)), (
        f"need chains {list(chain_indices)} to build a puppet, found {len(rows)}")
    _select_rows(chain_ids)
    assert bpy.ops.proteinblender.create_puppet(
        'EXEC_DEFAULT', puppet_name=name) == {'FINISHED'}

    puppet = next((it for it in bpy.context.scene.outliner_items
                   if it.item_type == "PUPPET" and it.name == name
                   and it.controller_object_name), None)
    assert puppet is not None, f"puppet row {name!r} was not created"
    controller = bpy.data.objects.get(puppet.controller_object_name)
    assert controller is not None, "puppet controller Empty was not created"
    return puppet.item_id, controller, chain_ids


def _mid_residue(row):
    start = row.chain_start or 1
    end = row.chain_end or start
    return max(start, (start + end) // 2)


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------

def build_empty():
    """The degenerate case: an add-on-registered scene with no molecules.

    Worth keeping - it is the only case that proves a reopened file does not
    *invent* state (rows, linkers, orphan wrappers) out of nothing.
    """
    assert len(bpy.context.scene.molecule_list_items) == 0


def build_single_protein():
    mid = H.import_local("1ubq.pdb", "1ubq")
    assert H.list_item(mid) is not None
    assert H.sm().molecules[mid].object is not None


def build_multi_chain():
    mid = H.import_local("4hhb.pdb", "4hhb")
    assert len(H.sm().molecules[mid].domains) == 4, "4hhb should auto-domain 4 chains"


def build_domains():
    """Split a chain, rename the pieces, and give every domain a distinct
    color and style - the state a user spends real time building."""
    mid = H.import_local("4hhb.pdb", "4hhb")
    scene = bpy.context.scene
    scene.selected_molecule_id = mid
    assert H.split_domain_from_outliner(mid, "A", 1, 60) == {"FINISHED"}
    _build_outliner()

    mol = H.sm().molecules[mid]
    assert len(mol.domains) >= 5, (
        f"split should have produced an extra domain, have {len(mol.domains)}")

    styles = ["cartoon", "spheres", "surface", "ribbon"]
    renamed = 0
    for i, (_did, domain) in enumerate(sorted(mol.domains.items())):
        obj = getattr(domain, "object", None)
        if obj is None:
            continue
        obj.domain_color = (0.13 * (i + 1), 0.27 * (i + 1) % 1.0, 0.61, 1.0)
        try:
            obj.domain_style = styles[i % len(styles)]
        except (TypeError, ValueError):
            pass
        renamed += 1
    assert renamed >= 5, "expected to color at least five domain objects"

    # Rename a real DOMAIN row through the public operator.
    dom_row = next(it for it in scene.outliner_items if it.item_type == "DOMAIN")
    assert bpy.ops.proteinblender.rename_domain(
        'EXEC_DEFAULT', target_item_id=dom_row.item_id, item_type='DOMAIN',
        new_name="Catalytic Core") == {'FINISHED'}
    assert mol.domains[dom_row.item_id].name == "Catalytic Core"

    # Expansion state is its own persisted Object property, and the operator
    # that sets it once took Blender down with a stack overflow - a reload that
    # loses it is a small bug, but it is the kind this lane must not be blind to.
    assert bpy.ops.molecule.toggle_domain_expanded(
        'EXEC_DEFAULT', domain_id=dom_row.item_id,
        is_expanded=True) == {'FINISHED'}
    assert any(o.get("domain_expanded") for o in bpy.data.objects), \
        "toggle_domain_expanded left no object expanded"


def build_biological_assembly():
    """Build a deposited biological assembly and expect it to survive a reload.

    The copies live as a geometry-nodes assembly node in every domain object's
    tree, reading a shared transforms data object. Both are ordinary datablocks,
    so a reload should return the assembled structure - which is what lets
    Scene.pb_assembly_id (the transient picker) be excluded from the snapshot.
    """
    from proteinblender.core import assembly as assembly_core

    mid = H.import_local("4ins.pdb", "4ins")
    bpy.context.scene.selected_molecule_id = mid
    molecule = H.sm().molecules[mid]

    assert assembly_core.has_buildable_symmetry(molecule), \
        "4ins should offer a symmetric assembly"
    assert bpy.ops.molecule.symmetry_dialog(
        target_id=mid, source='BIOLOGICAL', assembly_id='3') == {'FINISHED'}
    child = next(r for r in bpy.context.scene.outliner_items if r.item_type == 'SYMMETRY')
    assert child.parent_id == mid and child.indent_level == 1
    assert assembly_core.built_assembly_id(molecule) == "3"



def build_scoped_symmetry():
    H.import_local("4hhb.pdb", "4hhb")
    chain = next(r.item_id for r in bpy.context.scene.outliner_items
                 if r.item_type == 'CHAIN')
    bpy.context.scene.pb_symmetry_kind = 'C'
    bpy.context.scene.pb_symmetry_order = 3
    assert bpy.ops.molecule.symmetry_dialog(target_id=chain) == {'FINISHED'}
    symmetry = next(r for r in bpy.context.scene.outliner_items if r.item_type == 'SYMMETRY')
    assert symmetry.parent_id == chain


def build_bent_filament():
    """A generated helical filament bent along a curve, expected to reload bent.

    Three separate things have to survive together: the bend rig (an ordinary
    curve object, control-node Empties and the hooks between them), the custom
    properties on the molecule naming them, and the *bent* operators - which
    live baked into the assembly point cloud rather than being recomputed on
    load. If any of the three did not persist the filament would come back
    straight, which looks like a working file rather than a broken one.
    """
    from proteinblender.core import assembly as assembly_core
    from proteinblender.core import bend_rig, symmetry_bend

    mid = H.import_local("1ubq.pdb", "filament")
    bpy.context.scene.selected_molecule_id = mid
    molecule = H.sm().molecules[mid]

    scene = bpy.context.scene
    scene.pb_symmetry_kind = "H"
    scene.pb_symmetry_count = 6
    scene.pb_symmetry_rise = 40.0
    scene.pb_symmetry_twist = 30.0
    scene.pb_symmetry_axis = (0.0, 0.0, 1.0)
    # Two strands, and nothing about them at its default, so that a reload
    # which dropped the strand settings could not pass for one that kept them.
    scene.pb_symmetry_strands = 2
    scene.pb_symmetry_stagger = 5.0
    scene.pb_symmetry_strand_twist = 170.0
    # One ring off the plus end and one off the minus end, so a reload that
    # forgot either would draw a different filament.
    scene.pb_symmetry_shrink_plus = 1
    scene.pb_symmetry_shrink_minus = 1
    # Deliberately not bend_rig.RES_DEFAULT: a builder that sets a property to
    # its default proves nothing on reload, because a value that was dropped
    # entirely comes back looking identical to one that persisted.
    scene.pb_bend_nodes = 5
    assert scene.pb_bend_nodes != bend_rig.RES_DEFAULT, \
        "pb_bend_nodes must round-trip a non-default value to be observable"

    assert bpy.ops.molecule.build_symmetry(
        'EXEC_DEFAULT', molecule_id=mid) == {'FINISHED'}
    assert str(assembly_core.built_assembly_id(molecule)).startswith("generated:H")

    assert bpy.ops.molecule.add_filament_bend(
        'EXEC_DEFAULT', molecule_id=mid) == {'FINISHED'}
    nodes = symmetry_bend.get_bend_nodes(molecule)
    assert len(nodes) == 5, f"bend rig made {len(nodes)} nodes, expected 5"

    from mathutils import Vector
    middle = nodes[len(nodes) // 2]
    middle.location = middle.location + Vector((0.4, 0.0, 0.0))
    bpy.context.view_layer.update()

    departure = symmetry_bend.bend_departure(
        molecule, 6, 40.0, 30.0, strands=2, stagger=5.0, strand_twist=170.0)
    assert departure > 10.0, (
        f"the filament is only {departure:.1f} A off straight - nothing to "
        "round-trip")

    # One subunit painted, at less than full strength, through the Subunits
    # panel's fields with the filament ticked in the PB Outliner and its row
    # selected: a reload must draw it the same color and keep the list.
    from proteinblender.core import subunit_colors
    _build_outliner()
    for item in scene.outliner_items:
        item.is_selected = item.item_id == molecule.identifier
    subunit_colors.sync_roster(molecule)
    molecule.object.pb_filament.subunits["2:A"].select = True
    scene.pb_subunit_color = (0.1, 0.7, 0.3)
    # A strength below full, as files made before its slider was taken out
    # (2026-11-03) can hold: it still has to come back.
    molecule.object.pb_filament.colors["2:A"].strength = 0.6
    assert list(molecule.object.pb_filament.colors.keys()) == ["2:A"]

    # And another hidden by the eye on its row: a reload must leave it hidden.
    # Where it was drawn is read off Blender before and after hiding it, so
    # the reopened file is judged against the scene, not the add-on's record.
    import numpy as np
    chain = next(d.object for d in molecule.domains.values() if str(d.chain_id) == "A")
    every = H.drawn_copy_centres(chain)
    target = f"{max(subunit_colors.present_sites(molecule))}:A"
    assert target != "2:A"
    molecule.object.pb_filament.subunits[target].hide = True
    shown = H.drawn_copy_centres(chain)
    assert len(shown) == len(every) - 1, (len(every), len(shown))
    gone = [c for c in every
            if min(np.linalg.norm(c - s) for s in shown) > 1e-3]
    assert len(gone) == 1
    scene["pb_rt_hidden_subunit"] = {
        "molecule": molecule.identifier, "key": target,
        "centre": [float(v) for v in gone[0]], "shown": len(shown)}

    # And a third drawn as a Cartoon by the style field, where the rest are
    # Spheres: a reload must draw it so, where it stood. Read off Blender as
    # the one copy drawn as a mesh.
    restyled = f"{min(subunit_colors.present_sites(molecule) - {2, int(target.split(':')[0])})}:A"
    for row in molecule.object.pb_filament.subunits:
        row.select = row.name == restyled
    assert scene.pb_subunit_style == "spheres", scene.pb_subunit_style
    assert not H.drawn_copy_centres(chain, kind="MESH")
    scene.pb_subunit_style = "cartoon"
    (cartoon,) = H.drawn_copy_centres(chain, kind="MESH")
    assert len(H.drawn_copy_centres(chain)) == len(shown), "restyling changed how many are drawn"
    scene["pb_rt_restyled_subunit"] = {
        "molecule": molecule.identifier, "key": restyled,
        "centre": [float(v) for v in cartoon]}


def build_chain_rename():
    """A user-renamed chain.

    Chain names have no home on the outliner row (rows are regenerated from
    ``auth_chain_id_map`` on every rebuild); they persist only in the list
    item's ``chain_custom_names`` JSON map. That makes this the narrowest
    possible probe of "is the whole persistent field set carried across a
    reload", which is the bug class this lane exists for.
    """
    mid = H.import_local("4hhb.pdb", "4hhb")
    _build_outliner()
    rows = _chain_rows(mid)
    assert len(rows) >= 2

    for row_id, new_name in ((rows[0].item_id, "Alpha Globin"),
                             (rows[1].item_id, "Beta Globin")):
        assert bpy.ops.proteinblender.rename_domain(
            'EXEC_DEFAULT', target_item_id=row_id, item_type='CHAIN',
            new_name=new_name) == {'FINISHED'}

    stored = json.loads(H.list_item(mid).chain_custom_names or "{}")
    assert sorted(stored.values()) == ["Alpha Globin", "Beta Globin"], (
        f"chain renames were not stored before saving: {stored}")


def build_chain_copy():
    """A copy of a chain that has been split into domains.

    A chain copy is not an object property: it is a set of domains tied
    together by ``copy_group_id``, and the outliner reads that to decide
    whether they are a chain of their own or ordinary domains of the chain
    they were copied from. Lose it on reload and the copy does not merely look
    wrong - it folds back into its source chain, which then reports twice the
    domains it has.
    """
    mid = H.import_local("4hhb.pdb", "4hhb")
    scene = bpy.context.scene
    scene.selected_molecule_id = mid
    assert H.split_domain_from_outliner(mid, "A", 1, 60) == {"FINISHED"}
    _build_outliner()

    from proteinblender.utils.chain_utils import chain_token_from_item

    row = next(r for r in _chain_rows(mid) if r.name == "Chain A")
    assert bpy.ops.molecule.copy_chain(
        'EXEC_DEFAULT', molecule_id=mid,
        chain_id=chain_token_from_item(row)) == {'FINISHED'}

    mol = H.sm().molecules[mid]
    copies = [d for d in mol.domains.values()
              if getattr(d, "copy_group_id", "")]
    assert len(copies) == 2, (
        f"copying a split chain should copy both domains, copied {len(copies)}")
    assert len({d.copy_group_id for d in copies}) == 1, \
        "the copied domains did not end up in one chain copy"

    _build_outliner()
    copy_rows = [r for r in _chain_rows(mid) if r.has_domains and r.name.endswith(" 1")]
    assert len(copy_rows) == 1, "the chain copy has no chain row of its own"


def build_pivots():
    """Non-default pivots on several domains.

    A pivot is not mesh data and not an object transform - it lives as a value
    on the geometry-nodes modifier, which is exactly the kind of state a naive
    round trip drops. Setting First on one domain and Last on another makes the
    two distinguishable, so a reload that resets both to the origin cannot pass
    by symmetry.
    """
    mid = H.import_local("4hhb.pdb", "4hhb")
    scene = bpy.context.scene
    scene.selected_molecule_id = mid
    _build_outliner()

    # The pivot operators target CHAIN rows whose object carries the
    # alpha-carbon attributes MolecularNodes stamps on protein meshes; a row
    # with no object (a split chain) or a non-protein chain is not a valid
    # target and the operator cancels. Pick qualifying rows the same way the
    # pivot integration tests do.
    targets = []
    for row in _chain_rows(mid):
        obj = bpy.data.objects.get(row.object_name) if row.object_name else None
        mesh = getattr(obj, "data", None)
        if mesh is not None and "is_alpha_carbon" in mesh.attributes:
            targets.append(row.item_id)
    assert len(targets) >= 2, (
        f"4hhb should offer at least two pivotable chains, found {len(targets)}")

    _select_rows([targets[0]])
    assert bpy.ops.proteinblender.set_pivot_first() == {'FINISHED'}
    _select_rows([targets[1]])
    assert bpy.ops.proteinblender.set_pivot_last() == {'FINISHED'}

    # Prove the pivots really are distinct and non-zero before saving, reading
    # the modifier directly rather than through the product's accessor.
    from _snapshot import _gn_input_value, _gn_socket_identifiers
    seen = []
    for domain in H.sm().molecules[mid].domains.values():
        obj = getattr(domain, "object", None)
        if obj is None:
            continue
        for mod in obj.modifiers:
            group = getattr(mod, "node_group", None)
            if group is None:
                continue
            for identifier in _gn_socket_identifiers(group):
                value = _gn_input_value(mod, identifier)
                if hasattr(value, "__len__") and len(value) == 3:
                    vec = [round(float(v), 5) for v in value]
                    if any(vec):
                        seen.append(tuple(vec))
    assert len(set(seen)) >= 2, (
        f"expected at least two distinct non-zero pivots before saving, got {seen}")


def build_keyframes():
    """Molecule keyframe metadata AND the real F-curves behind it.

    The two are separate stores and fail separately: the Animate panel lists
    frames from ``item.keyframes`` while the motion lives in an Action. A
    reload can keep the list and lose the curves, which reads to a user as
    "my keyframes are there but nothing moves".
    """
    from mathutils import Vector

    mid = H.import_local("1aki.pdb", "1aki")
    scene = bpy.context.scene
    scene.selected_molecule_id = mid
    mol = H.sm().molecules[mid]
    assert mol.domains, "1aki should auto-create a domain"

    _did, domain = sorted(mol.domains.items())[0]
    obj = domain.object
    assert obj is not None
    for frame, loc in [(1, (0.0, 0.0, 0.0)), (24, (3.0, 0.0, 1.5)),
                       (48, (3.0, 3.0, -2.25))]:
        obj.location = Vector(loc)
        obj.keyframe_insert(data_path="location", frame=frame)

    item = H.list_item(mid)
    for frame, name in [(1, "Start"), (24, "Middle"), (48, "End")]:
        kf = item.keyframes.add()
        kf.frame = frame
        kf.name = name

    assert obj.animation_data and obj.animation_data.action, "no action created"
    assert len(item.keyframes) == 3
    scene.frame_set(24)


def build_poses():
    """Molecule poses that capture genuinely different arrangements.

    Two poses of an unmoved molecule are identical, so a reload that collapses
    every pose to the same transform would pass. Moving a domain between
    captures makes the poses distinguishable and the comparison meaningful.
    """
    mid = H.import_local("4hhb.pdb", "4hhb")
    scene = bpy.context.scene
    scene.selected_molecule_id = mid
    mol = H.sm().molecules[mid]

    first_id = sorted(mol.domains)[0]
    obj = mol.domains[first_id].object
    assert obj is not None

    assert bpy.ops.molecule.create_pose(
        'EXEC_DEFAULT', pose_name="Open") == {'FINISHED'}
    obj.location = (2.5, -1.25, 0.75)
    obj.rotation_euler = (0.3, 0.0, 1.1)
    assert bpy.ops.molecule.create_pose(
        'EXEC_DEFAULT', pose_name="Closed") == {'FINISHED'}

    item = H.list_item(mid)
    assert [p.name for p in item.poses] == ["Open", "Closed"]
    open_tf = {t.domain_id: tuple(t.location) for t in item.poses[0].domain_transforms}
    closed_tf = {t.domain_id: tuple(t.location) for t in item.poses[1].domain_transforms}
    assert open_tf != closed_tf, (
        "the two poses captured identical transforms - the round trip would "
        "be unable to distinguish them")


def build_pose_library():
    """The puppet-based pose LIBRARY (``scene.pose_library``).

    One row is written directly, as an older file would carry it (no uid, no
    thumbnail): this lane tests whether the *data* survives a .blend round
    trip, not how it was produced. A second pose is made through Create Pose,
    as the panel makes it, so its packed thumbnail and full-size UI preview
    ride along; the verifier checks the reopened pixels against the ones
    recorded here.
    """
    import numpy as np

    mid = H.import_local("4hhb.pdb", "4hhb")
    puppet_id, controller, _chains = _make_puppet(mid, "LibPuppet")
    controller.location = (1.5, 0.5, -0.5)

    scene = bpy.context.scene
    pose = scene.pose_library.add()
    pose.name = "Docked"
    pose.puppet_names = "LibPuppet"

    entry = pose.transforms.add()
    entry.puppet_name = "LibPuppet"
    entry.object_name = controller.name
    entry.is_controller = True
    entry.location = (1.5, 0.5, -0.5)
    entry.rotation_euler = (0.0, 0.25, 0.5)
    entry.color = (0.4, 0.7, 0.2, 1.0)
    entry.has_color = True

    assert bpy.ops.proteinblender.create_pose(
        'EXEC_DEFAULT', pose_name="Thumbnailed", puppet_ids=puppet_id) == {'FINISHED'}
    made = scene.pose_library[-1]
    thumb = made.thumbnail
    assert made.uid, "Create Pose gave the pose no uid"
    assert thumb is not None, "Create Pose made no thumbnail"
    assert thumb.packed_file is not None, "the thumbnail is not packed into the file"
    assert tuple(thumb.size) == (512, 512)
    assert tuple(thumb.preview.image_size) == (512, 512)
    w, h = thumb.size
    pixels = np.empty(w * h * 4, dtype=np.float32)
    thumb.pixels.foreach_get(pixels)
    grid = pixels.reshape(h, w, 4)
    assert float(grid[..., :3].std()) > 0.02, "the thumbnail is a flat colour"
    quads = [
        float(grid[:h // 2, :w // 2, :3].mean()),
        float(grid[:h // 2, w // 2:, :3].mean()),
        float(grid[h // 2:, :w // 2, :3].mean()),
        float(grid[h // 2:, w // 2:, :3].mean()),
    ]
    scene["pb_rt_pose_thumbnail"] = {
        "uid": made.uid,
        "image": thumb.name,
        "mean": [float(v) for v in grid.reshape(-1, 4).mean(axis=0)],
        "quads": quads,
    }

    assert len(scene.pose_library) == 2
    assert len(scene.pose_library[0].transforms) == 1
    assert scene.pose_library[0].name == "Docked"


def build_puppets():
    """Two puppets with moved controllers and distinct membership."""
    mid = H.import_local("4hhb.pdb", "4hhb")
    _build_outliner()
    # Collect all four chain ids up front. Once a puppet exists its member
    # chains re-parent under the PUPPET row, so re-querying `_chain_rows`
    # (which filters on parent_id == molecule) afterwards returns a different,
    # shorter list and indexing into it selects the wrong rows.
    chain_ids = [c.item_id for c in _chain_rows(mid)]
    assert len(chain_ids) >= 4, f"4hhb should have four chains, got {len(chain_ids)}"

    def puppet_rows():
        # The outliner inserts a "--- Puppets ---" separator that also carries
        # item_type == "PUPPET"; a real puppet is the one owning a controller.
        return [it for it in bpy.context.scene.outliner_items
                if it.item_type == "PUPPET" and it.controller_object_name]

    for index, (name, members) in enumerate(
            (("Alpha_Dimer", chain_ids[:2]), ("Beta_Dimer", chain_ids[2:4])),
            start=1):
        _select_rows(members)
        assert bpy.ops.proteinblender.create_puppet(
            'EXEC_DEFAULT', puppet_name=name) == {'FINISHED'}
        # Assert after each creation so a miscount names the call that caused
        # it rather than surfacing as a total at the end.
        rows = puppet_rows()
        assert len(rows) == index, (
            f"creating {name!r} from {len(members)} chains left "
            f"{len(rows)} puppets ({[r.name for r in rows]}), expected {index}")

    puppets = puppet_rows()
    assert len(puppets) == 2, f"expected two puppets, got {len(puppets)}"

    # Move each controller somewhere distinct so the parenting relationship is
    # observable after reload rather than implied.
    for offset, puppet in enumerate(puppets, start=1):
        controller = bpy.data.objects.get(puppet.controller_object_name)
        assert controller is not None
        controller.location = (offset * 2.0, offset * -1.0, offset * 0.5)
    bpy.context.view_layer.update()


def build_linkers():
    """A linker with every appearance parameter moved off its default.

    26 persisted fields per linker had no coverage at all; defaults would let a
    reload that reset them look identical to one that preserved them.
    """
    mid = H.import_local("4hhb.pdb", "4hhb")
    puppet_id, _controller, chain_ids = _make_puppet(mid, "LinkerPuppet")
    _build_outliner()

    by_id = {it.item_id: it for it in bpy.context.scene.outliner_items}
    chain_a, chain_b = by_id[chain_ids[0]], by_id[chain_ids[1]]

    scene = bpy.context.scene
    assert bpy.ops.pb2.add_linker(
        'EXEC_DEFAULT',
        puppet_selector=puppet_id,
        endpoint_a_item=f"A_{chain_a.item_id}",
        endpoint_a_residue=_mid_residue(chain_a),
        endpoint_b_item=f"B_{chain_b.item_id}",
        endpoint_b_residue=_mid_residue(chain_b),
        linker_name="Hinge",
        length_residues=42,
        style="BEADS",
        rendering_mode="QUICK",
    ) == {'FINISHED'}
    assert len(scene.pb2_linkers) == 1, "linker definition was not added"

    linker = scene.pb2_linkers[0]
    linker.color = (0.9, 0.2, 0.35, 1.0)
    linker.tube_radius = 0.037
    linker.bead_radius = 0.028
    linker.bead_overlap = 0.42
    linker.bead_jitter = 0.13
    linker.coil_width = 0.081
    linker.binding_zone_residues = 4
    linker.is_expanded = True

    assert linker.uid, "linker has no uid to match across the round trip"
    assert linker.curve_object_name, "linker created no curve object"
    assert bpy.data.objects.get(linker.curve_object_name) is not None


def build_morph_linkers():
    """A linker between chains A and B of a keyed, two-chain Morphset.

    The scene reported 2026-11-03: a morph of two chains that both change shape,
    imported as states, made into a Morphset, puppeted whole and linked A to
    B. Saved mid-morph with the puppet moved and turned, so the linker on
    reload has to land on the morphing output again, not on the first state.
    """
    import tempfile
    from pathlib import Path

    import biotite.structure.io.pdb as pdb

    from proteinblender.core import morphsets as C, model_morphsets as M

    scene = bpy.context.scene
    path = H.chimera_like_ensemble(
        Path(tempfile.mkdtemp(prefix='pb-morph-ab-')) / 'morph_ab.pdb')
    assert bpy.ops.molecule.import_local(
        filepath=str(path), model_interpretation='CONFORMATIONS',
        identifier_override='saved_morph_ab', style_override='spheres') == {'FINISHED'}
    # Where each source chain is drawn before it joins anything: Blender's own
    # evaluated atoms. The verifier reveals the sources again after reopening
    # (by deleting the Morphset) and checks they come back exactly here,
    # carried by the puppet's move.
    from mathutils import Matrix, Vector
    bpy.context.view_layer.update()
    sources = [d.object for d in H.sm().molecules['saved_morph_ab'].domains.values()
               if d.object]
    assert len(sources) == 2, "expected chains A and B as two source objects"
    centroids = {obj.name: Vector(H.evaluated_atom_positions([obj]).mean(axis=0))
                 for obj in sources}

    # "States for Morphsets" made the Morphset of both chains on import.
    (root,) = C.sets(scene)
    morph = M.subject(root)
    for frame, index in ((1, 0), (50, 2)):
        assert bpy.ops.proteinblender.create_keyframe(frame_number=frame, morph_items=[dict(
            show_visibility=False, members=[], set_name=root.name, name=morph.name,
            morph_id=morph[C.MORPH], use_morph=True,
            state=C.states(morph)[index]['uid'], visible=True)]) == {'FINISHED'}
    members = [r.item_id for r in scene.outliner_items
               if r.item_type == 'MORPH_MEMBER' and r.parent_id == root[C.TAG]]
    assert len(members) == 2, "the morph should have chains A and B"
    # Spheres: the verifier reads the visible alpha carbons off the output.
    for member in members:
        assert bpy.ops.proteinblender.edit_morph_member(
            item_id=member, vs_style='spheres') == {'FINISHED'}

    _select_rows([root[C.TAG]])
    assert bpy.ops.proteinblender.create_puppet(
        'EXEC_DEFAULT', puppet_name='Morph AB puppet') == {'FINISHED'}
    puppet = next(r for r in scene.outliner_items if r.name == 'Morph AB puppet')

    stack = pdb.PDBFile.read(str(path)).get_structure(model=1)
    middle = {}
    for chain in ('A', 'B'):
        residues = sorted(set(stack.res_id[(stack.chain_id == chain)
                                           & (stack.atom_name == 'CA')]))
        middle[chain] = int(residues[len(residues) // 2])
    names = {r.item_id: r.name for r in scene.outliner_items}
    chain_a, chain_b = (names[m].split()[-1] for m in members)
    assert bpy.ops.pb2.add_linker(
        'EXEC_DEFAULT', puppet_selector=puppet.item_id,
        endpoint_a_item=f"A_{members[0]}", endpoint_a_residue=middle[chain_a],
        endpoint_b_item=f"B_{members[1]}", endpoint_b_residue=middle[chain_b],
        length_residues=100, linker_name='A to B') == {'FINISHED'}
    assert len(scene.pb2_linkers) == 1, "the morph linker was not added"

    controller = bpy.data.objects[puppet.controller_object_name]
    before = Matrix(controller.matrix_world)
    controller.location = (0.6, -0.3, 0.2)
    controller.rotation_euler = (0.4, -0.2, 0.9)
    bpy.context.view_layer.update()
    moved = Matrix(controller.matrix_world) @ before.inverted()
    scene['pb_rt_source_centroids'] = {
        name: list(moved @ centroid) for name, centroid in centroids.items()}
    scene.frame_set(25)
    linker = scene.pb2_linkers[0]
    assert bpy.data.objects.get(linker.curve_object_name) is not None


def build_dna():
    """A DNA strand plus its bend rig (curve + control Empties + F-curves)."""
    obj = H.build_dna(seq="ATCGATCGATCGATCG", name_prefix="RoundTripDNA",
                      ds=True, style="cartoon")
    H.select_only(obj)
    assert bpy.ops.proteinblender.dna_add_bend() == {'FINISHED'}

    from proteinblender.dna_builder import bender
    curve_name = obj.get(bender.BEND_CURVE_PROP)
    assert curve_name, "bend curve property was not set"
    curve = bpy.data.objects.get(curve_name)
    assert curve is not None and curve.type == "CURVE"

    nodes = bender.get_bend_nodes(obj)
    assert nodes, "bend rig created no control nodes"
    # Drag a node and key it, so the rig carries animation across the reload.
    node = nodes[len(nodes) // 2]
    node.location = (0.15, 0.0, node.location.z)
    node.keyframe_insert(data_path="location", frame=1)
    node.location = (0.35, 0.1, node.location.z)
    node.keyframe_insert(data_path="location", frame=30)
    assert node.animation_data and node.animation_data.action

    props = bpy.context.scene.dna_builder_props
    assert props.sequence, "DNA builder props lost the sequence"


def build_membrane():
    """A membrane with a stuck hole, a free one and a resized footprint."""
    created = H.build_membrane(shape="FLAT", width=8.0, height=8.0)
    root = next((bpy.data.objects[n] for n in created
                 if bpy.data.objects.get(n) is not None
                 and bpy.data.objects[n].get("pb_is_membrane", False)), None)
    assert root is not None, f"no pb_is_membrane root among {created}"

    H.select_only(root)
    assert bpy.ops.proteinblender.membrane_add_hole() == {'FINISHED'}
    assert bpy.ops.proteinblender.membrane_add_hole() == {'FINISHED'}
    stuck, free = [c for c in root.children if c.get("pb_is_membrane_hole", False)]
    assert stuck.pb_hole_stick
    stuck.location = (0.2, -0.1, 0.0)
    free.pb_hole_stick = False
    free.location = (1.2, -0.8, 0.0)

    assert root.data.vertices, "membrane base mesh has no vertices"


def build_force_fields():
    """A protein force field acting on a membrane.

    Force-field state spans two stores that must both survive: the per-object
    ``pb_force_field_*`` RNA properties, and the membrane modifier's geometry-
    nodes inputs that the deferred re-apply pass rebuilds from them.
    """
    created = H.build_membrane(shape="FLAT", width=10.0, height=10.0)
    root = next((bpy.data.objects[n] for n in created
                 if bpy.data.objects.get(n) is not None
                 and bpy.data.objects[n].get("pb_is_membrane", False)), None)
    assert root is not None

    mid = H.import_local("1ubq.pdb", "1ubq")
    _build_outliner()
    mol = H.sm().molecules[mid]
    obj = mol.object
    assert obj is not None

    assert bpy.ops.proteinblender.membrane_force_fields(
        membrane_name=root.name, targets_json=json.dumps([mid]),
        spacing=1.75) == {'FINISHED'}
    second = bpy.data.objects[H.build_membrane(shape="FLAT", width=10, height=10)[0]]
    chain_id = next(r.item_id for r in bpy.context.scene.outliner_items
                    if r.item_type == 'CHAIN')
    assert bpy.ops.proteinblender.membrane_force_fields(
        membrane_name=second.name, targets_json=json.dumps([chain_id]),
        spacing=0.5) == {'FINISHED'}
    assert json.loads(root['pb_membrane_force_field_targets']) == [mid]
    assert json.loads(second['pb_membrane_force_field_targets']) == [chain_id]


def build_brownian():
    """Baked Brownian motion: JITTER keyframes plus the metadata that rebuilds
    them. Seeded so the bake is deterministic."""
    mid = H.import_local("4hhb.pdb", "4hhb")
    puppet_id, controller, _chains = _make_puppet(mid, "BrownianPuppet")

    from proteinblender.utils.animation import ensure_quaternion_mode
    ensure_quaternion_mode(controller)
    controller.keyframe_insert(data_path="location", frame=1)
    controller.keyframe_insert(data_path="rotation_quaternion", frame=1)

    assert bpy.ops.proteinblender.brownian_settings(
        "EXEC_DEFAULT",
        controller_object_name=controller.name,
        puppet_id=puppet_id,
        puppet_name="BrownianPuppet",
        frame_number=12,
        jitter_interval=3,
        jitter_max_distance=1.0,
        jitter_max_rotation=30.0,
        use_random_seed=False,
        seed=42,
    ) == {'FINISHED'}

    assert "pb_brownian_metadata" in controller, "Brownian metadata not written"
    metadata = json.loads(controller["pb_brownian_metadata"])
    assert metadata, "Brownian metadata is empty"

    action = controller.animation_data.action
    jitter = 0
    from _snapshot import _action_fcurves
    for fcurve in _action_fcurves(action, controller.animation_data).values():
        jitter += sum(1 for kp in fcurve.keyframe_points if kp.type == "JITTER")
    assert jitter > 0, "no JITTER keyframes were baked"


def build_visual_style():
    """Molecule-level style and color, which write through to node trees and
    materials rather than to a property the outliner shows."""
    mid = H.import_local("1ubq.pdb", "1ubq")
    scene = bpy.context.scene
    scene.selected_molecule_id = mid

    # Both are FloatVector/Enum properties whose ``update=`` callback does the
    # work, which is the path a user's click takes. Blender fires the callback
    # only on an actual value change, so step through a sentinel first.
    scene.visual_setup_color = (0.85, 0.15, 0.45, 1.0)
    scene.molecule_style = "cartoon"
    scene.molecule_style = "spheres"

    item = H.list_item(mid)
    assert item.style == "spheres", f"style did not stick: {item.style}"
    assert [round(c, 3) for c in scene.visual_setup_color] == [0.85, 0.15, 0.45, 1.0]


def build_kitchen_sink():
    """Everything at once, in one file.

    Subsystems are not independent on reload - they share the outliner, the
    molecule registry, the object graph and the deferred rebuild passes. A file
    holding one of each is the only case that can catch a reload where two
    subsystems individually survive but interfere (a linker rebuilt against a
    membrane-shifted depsgraph, a puppet whose members a DNA cleanup unparented).
    """
    mid = H.import_local("4hhb.pdb", "4hhb")
    scene = bpy.context.scene
    scene.selected_molecule_id = mid

    assert H.split_domain_from_outliner(mid, "A", 1, 60) == {"FINISHED"}
    _build_outliner()

    rows = _chain_rows(mid)
    assert bpy.ops.proteinblender.rename_domain(
        'EXEC_DEFAULT', target_item_id=rows[-1].item_id, item_type='CHAIN',
        new_name="Renamed Chain") == {'FINISHED'}

    for i, domain in enumerate(sorted(H.sm().molecules[mid].domains.values(),
                                      key=lambda d: getattr(d, "name", ""))):
        obj = getattr(domain, "object", None)
        if obj is not None:
            obj.domain_color = (0.2, 0.11 * (i + 1) % 1.0, 0.7, 1.0)

    # Puppet chains B and C, leaving the split chain A alone: once a chain is
    # split, the linker endpoint list offers its DOMAIN rows rather than the
    # chain itself (guarded by test_linker_split_domains.py). Keeping the two
    # features side by side rather than nested is what this case is for.
    puppet_id, controller, chain_ids = _make_puppet(
        mid, "SinkPuppet", chain_indices=(1, 2))
    controller.location = (1.0, 2.0, 3.0)
    controller.keyframe_insert(data_path="location", frame=1)
    controller.location = (4.0, 2.0, 3.0)
    controller.keyframe_insert(data_path="location", frame=40)

    _build_outliner()
    by_id = {it.item_id: it for it in scene.outliner_items}
    chain_a, chain_b = by_id[chain_ids[0]], by_id[chain_ids[1]]
    assert bpy.ops.pb2.add_linker(
        'EXEC_DEFAULT',
        puppet_selector=puppet_id,
        endpoint_a_item=f"A_{chain_a.item_id}",
        endpoint_a_residue=_mid_residue(chain_a),
        endpoint_b_item=f"B_{chain_b.item_id}",
        endpoint_b_residue=_mid_residue(chain_b),
        linker_name="SinkLinker",
        length_residues=25,
        style="TUBE",
        rendering_mode="QUICK",
    ) == {'FINISHED'}

    assert bpy.ops.molecule.create_pose(
        'EXEC_DEFAULT', pose_name="SinkPose") == {'FINISHED'}

    dna = H.build_dna(seq="ATCGATCGATCG", name_prefix="SinkDNA", ds=True,
                      style="ball_and_stick")
    H.select_only(dna)

    created = H.build_membrane(shape="FLAT", width=12.0, height=12.0)
    root = next((bpy.data.objects[n] for n in created
                 if bpy.data.objects.get(n) is not None
                 and bpy.data.objects[n].get("pb_is_membrane", False)), None)
    assert root is not None, "kitchen sink built no membrane"

    # Non-vacuity: every subsystem must actually be present in the file. The
    # DNA strand is itself a MolecularNodes molecule and gets its own list
    # row, so the protein is asserted by identity rather than by count.
    assert H.list_item(mid) is not None
    assert len(scene.pb2_linkers) == 1
    assert len(H.list_item(mid).poses) == 1
    assert any(it.item_type == "PUPPET" and it.controller_object_name
               for it in scene.outliner_items)
    assert any(o.get("pb_is_nucleic_acid") for o in bpy.data.objects)
    assert any(o.get("pb_is_membrane") for o in bpy.data.objects)


# ---------------------------------------------------------------------------
# Registry
#
# Order is the order they run in. Keep the cheap structural cases first so a
# systemic breakage reports against the simplest file that shows it.
# ---------------------------------------------------------------------------

def build_lighting():
    H.import_local('4hhb.pdb')
    scene = bpy.context.scene
    light = bpy.data.objects.new('Original light', bpy.data.lights.new('Original light', 'POINT'))
    scene.collection.objects.link(light)
    assert bpy.ops.proteinblender.setup_lighting(preview=False) == {'FINISHED'}
    assert len(scene['pb_scene_lighting'].objects) == 4
    assert all(o.data.energy > 0 for o in scene['pb_scene_lighting'].objects)
    assert light.hide_render
    assert scene.world == scene['pb_lighting_world']
    assert scene['pb_lighting_muted'][0]['object'] == light


def build_morphsets():
    from proteinblender.core import morphsets
    mid = H.import_local('1d3z.pdb.gz', 'saved_ensemble')
    other = H.import_local('1d3z.pdb.gz', 'saved_partner')
    root = morphsets.create(bpy.context, 'Activation')  # legacy project coverage
    for source, label, start, end in [(mid, 'Closing', 0, 6), (other, 'Bending', 1, 8)]:
        library = H.sm().molecules[source].object.pb_conformations
        assert bpy.ops.proteinblender.add_morph(morphset_id=root[morphsets.TAG], name=label,
            source=source, model=library.states[start].uid, end_model=library.states[end].uid,
            start_name='Open', end_name='Closed') == {'FINISHED'}
    a, b = morphsets.morphs(bpy.context.scene)
    library = H.sm().molecules[mid].object.pb_conformations
    assert bpy.ops.proteinblender.add_morph_state(morph_id=a[morphsets.MORPH], source=mid,
        model=library.states[3].uid, name='Intermediate') == {'FINISHED'}
    for morph, frame, index in [(a, 1, 0), (b, 1, 0), (a, 21, 1), (a, 41, -1), (b, 61, -1)]:
        assert bpy.ops.proteinblender.create_keyframe(frame_number=frame, morph_items=[dict(
            show_visibility=False, members=[], set_name=morph.parent.name, name=morph.name, morph_id=morph[morphsets.MORPH], use_morph=True, state=morphsets.states(morph)[index]['uid'],
            visible=frame != 61)]) == {'FINISHED'}
    end_uid = morphsets.states(a)[-1]['uid']
    before = morphsets.keyframes(bpy.context.scene)
    assert bpy.ops.proteinblender.edit_morph_state(morph_id=a[morphsets.MORPH],
        state_id=end_uid, model=library.states[7].uid, name='Final') == {'FINISHED'}
    assert morphsets.keyframes(bpy.context.scene) == before
    assert morphsets.state(a, end_uid)['model_name'] == 'Model 8'
    assert bpy.ops.proteinblender.add_morph(morphset_id=root[morphsets.TAG], source=mid,
        name='Later transition', model=library.states[7].uid, end_model=library.states[9].uid) == {'FINISHED'}
    shared = next(m for m in morphsets.morphs(bpy.context.scene) if m.name == 'Later transition')
    for frame, index in [(41, 0), (81, -1)]:
        assert bpy.ops.proteinblender.create_keyframe(frame_number=frame, morph_items=[dict(
            name=shared.name, set_name=root.name, show_visibility=False,
            morph_id=shared[morphsets.MORPH], use_morph=True, visible=True,
            state=morphsets.states(shared)[index]['uid'], members=[])]) == {'FINISHED'}
    assert morphsets.records(a)[0]['object'] == morphsets.records(shared)[0]['object']
    assert len(morphsets.keyframes(bpy.context.scene)) == 5
    assert len(morphsets.outputs(bpy.context.scene)) == 2
    bpy.context.scene.frame_set(11)


def build_model_morphsets():
    from proteinblender.core import morphsets as C, model_morphsets as M
    mid = H.import_local('1d3z.pdb.gz', 'saved_models')
    assert bpy.ops.proteinblender.create_morphset(source=mid, name='Ubiquitin models') == {'FINISHED'}
    root = C.sets(bpy.context.scene)[0]
    morph = M.subject(root)
    for frame, index in [(1, 0), (50, 2), (75, 7), (100, 8)]:
        assert bpy.ops.proteinblender.create_keyframe(frame_number=frame, morph_items=[dict(
            show_visibility=False, members=[], set_name=root.name, name=morph.name,
            morph_id=morph[C.MORPH], use_morph=True, state=C.states(morph)[index]['uid'], visible=True)]) == {'FINISHED'}
    assert len(C.states(morph)) == 10 and len(C.outputs(bpy.context.scene)) == 1
    assert root.parent == H.sm().molecules[mid].object
    row_id = morph[C.MORPH] + ':0'
    assert bpy.ops.proteinblender.edit_morph_member(item_id=row_id, new_name='Saved chain',
        vs_style='cartoon', vs_color=(.2, .6, .1, 1)) == {'FINISHED'}
    from proteinblender.operators.pivot_operators import PIVOT_HELPER
    assert bpy.ops.proteinblender.set_pivot_custom(item_id=row_id) == {'FINISHED'}
    bpy.data.objects[PIVOT_HELPER].location = (.12, .24, .36)
    bpy.context.view_layer.update()
    assert bpy.ops.proteinblender.set_pivot_custom(item_id=row_id) == {'FINISHED'}
    assert bpy.ops.proteinblender.toggle_visibility(item_id=row_id) == {'FINISHED'}
    bpy.context.scene.frame_set(60)


def build_puppet_morphsets():
    """Keyed Morphset + ordinary chain, including a transformed puppet parent."""
    from proteinblender.core import morphsets as C, model_morphsets as M
    build_model_morphsets()
    scene = bpy.context.scene
    root = C.sets(scene)[0]
    companion = H.import_local('1ubq.pdb', 'Companion')
    chain = next(r.item_id for r in _chain_rows(companion))
    _select_rows([root[C.TAG], chain])
    assert bpy.ops.proteinblender.create_puppet(puppet_name='Saved model puppet') == {'FINISHED'}
    puppet = next(r for r in scene.outliner_items if r.name == 'Saved model puppet')
    controller = bpy.data.objects[puppet.controller_object_name]
    assert root.parent == controller
    settings = dict(name='', item_kind='PUPPET', brownian_enabled=False,
                    puppet_id=puppet.item_id, puppet_name=puppet.name,
                    controller_object_name=controller.name, use_puppet=True,
                    keyframe_location=True, keyframe_rotation=True,
                    keyframe_scale=True, keyframe_pose=True, keyframe_color=False)
    for frame, location, angle in ((1, (1, 2, 3), .2), (100, (4, 3, 2), .8)):
        scene.frame_set(frame)
        controller.location, controller.rotation_euler.z = location, angle
        bpy.context.view_layer.update()
        assert bpy.ops.proteinblender.create_keyframe(frame_number=frame,
            puppet_items=[settings]) == {'FINISHED'}
    scene.frame_set(60)
    assert len(C.keyframes(scene)) == 4 and len(C.states(M.subject(root))) == 10


def build_thermal_morphsets():
    build_morphsets()
    assert bpy.ops.proteinblender.edit_protein_visuals(
        item_id='saved_ensemble', bfactor_motion=True, bfactor_intensity=.35) == {'FINISHED'}
    # Editing after keyframing must persist both the display and playback style.
    assert bpy.ops.proteinblender.edit_protein_visuals(
        item_id='saved_ensemble', vs_style='cartoon') == {'FINISHED'}
    assert bpy.ops.proteinblender.setup_lighting(preset='ILLUSTRATION',
        background_color=(.12, .24, .48), preview=False) == {'FINISHED'}


def build_ligand_groups():
    """4BV3: each ligand and the ions on objects of their own, a split chain, and
    the ligands hidden from the outliner eye but for one, which is renamed, moved
    and colored; another is deleted. A copy of it shows its water and nothing
    else, so ticked, unticked and water are all saved."""
    mid = H.import_local("4bv3.cif.gz", "4bv3")
    H.show_groups(mid, "ligands", "ions")
    _build_outliner()
    rows = [it for it in bpy.context.scene.outliner_items
            if it.item_type == "HETERO" and it.parent_id == mid]
    assert [r.name.split(" (")[0] for r in rows] == ["Ions"], rows
    # Each ligand's row id is the protein's id, "_hetero_ligand_" and its number.
    ligand_row_id = f"{mid}_hetero_ligand"
    assert H.split_domain_from_outliner(mid, "A", 122, 250) == {"FINISHED"}
    assert sorted((d.start, d.end) for d in H.sm().molecules[mid].domains.values()) == \
        [(122, 250), (251, 391)]
    _build_outliner()
    # Ions restyled: bigger, solid color, with visibility / color / size keys.
    ion_row = next(it for it in bpy.context.scene.outliner_items
                   if it.item_type == "HETERO" and it.name.startswith("Ions"))
    ion_row_id, ions = ion_row.item_id, ion_row.object_name
    assert bpy.ops.proteinblender.edit_hetero_group(
        'EXEC_DEFAULT', item_id=ion_row_id, vs_size=1.6,
        vs_color=(0.9, 0.6, 0.1, 1.0), vs_by_element=False) == {"FINISHED"}
    for frame in (1, 30):
        bpy.context.scene.frame_set(frame)
        if frame == 30:
            assert bpy.ops.proteinblender.edit_hetero_group(
                'EXEC_DEFAULT', item_id=ion_row_id, vs_size=0.8) == {"FINISHED"}
        assert bpy.ops.proteinblender.create_keyframe(
            'EXEC_DEFAULT', frame_number=frame, hetero_items=[{
                "item_id": ion_row_id, "name": "Ions", "object_name": ions,
                "use_group": True, "keyframe_visibility": True,
                "keyframe_color": True, "keyframe_size": True}]) == {"FINISHED"}
    bpy.context.scene.frame_set(15)
    # Ligands drawn as sticks, then hidden from the outliner eye, one by one.
    _build_outliner()
    for row_id in [it.item_id for it in bpy.context.scene.outliner_items
                   if it.item_id.startswith(f"{ligand_row_id}_") and not it.reference_target_id]:
        assert bpy.ops.proteinblender.edit_hetero_group(
            'EXEC_DEFAULT', item_id=row_id, vs_style='sticks') == {"FINISHED"}
        assert bpy.ops.proteinblender.toggle_visibility(item_id=row_id) == {"FINISHED"}

    def ligand(name):
        # Listed under the chain it follows; its id is the Ligands row's and
        # its number.
        return next(r for r in bpy.context.scene.outliner_items
                    if r.item_id.startswith(f"{ligand_row_id}_") and r.name == name
                    and not r.reference_target_id)
    assert bpy.ops.proteinblender.delete_ligand(
        'EXEC_DEFAULT', item_id=ligand("ligand: APR").item_id) == {"FINISHED"}
    assert bpy.ops.proteinblender.edit_hetero_group(
        'EXEC_DEFAULT', item_id=ligand("ligand: OCZ").item_id, new_name="EX-527",
        vs_color=(0.1, 0.2, 0.9, 1.0), vs_by_element=False) == {"FINISHED"}
    kept = ligand("EX-527")
    assert bpy.ops.proteinblender.toggle_visibility(item_id=kept.item_id) == {"FINISHED"}
    bpy.data.objects[kept.object_name].location.x += 0.4
    # Every ligand follows the piece of the chain it is parented to.
    pieces = [d.object for d in H.sm().molecules[mid].domains.values()]
    assert len(pieces) == 2
    assert sum(len([c for c in p.children if "pb_ligand" in c]) for p in pieces) == 4
    for index, piece in enumerate(pieces):
        piece.location.y += 0.3 + index
    other = H.import_local("4bv3.cif.gz", "4bv3_water")
    H.show_groups(other, "water")
    assert bpy.ops.proteinblender.edit_protein_visuals(
        'EXEC_DEFAULT', item_id=other, show_ligands=False) == {"FINISHED"}
    _build_outliner()
    assert [r.name for r in bpy.context.scene.outliner_items
            if r.item_type == "HETERO" and r.parent_id == other] == ["Water (123)"]


def build_agent_simulation():
    """Create an Agent Simulation from 4AKE with a 2-pose PBBrainTree and bake it."""
    mid = H.import_local("4ake.pdb", "4ake")
    _build_outliner()
    rows = _chain_rows(mid)
    assert rows, "4ake should have at least one chain"
    pid, ctrl, _cids = _make_puppet(mid, "ADK", chain_indices=[0])

    scene = bpy.context.scene
    assert bpy.ops.proteinblender.create_pose(
        "EXEC_DEFAULT", pose_name="Open", puppet_ids=pid
    ) == {"FINISHED"}
    ctrl.rotation_euler.z += 0.35
    bpy.context.view_layer.update()
    assert bpy.ops.proteinblender.create_pose(
        "EXEC_DEFAULT", pose_name="Closed", puppet_ids=pid
    ) == {"FINISHED"}

    _select_rows([pid])
    assert bpy.ops.pb_sim.create_simulation("EXEC_DEFAULT") == {"FINISHED"}
    s = scene.pb_agent_sim
    assert s.created and len(s.cast) >= 1, "agent simulation cast was not created"
    s.cast[0].count = 2
    s.frames = 12
    s.ns_per_frame = 0.5
    s.seed = 7
    assert bpy.ops.pb_sim.edit_brain("EXEC_DEFAULT", cast_uid=s.cast[0].uid) == {"FINISHED"}
    assert s.cast[0].brain is not None, "PBBrainTree was not created on cast item"
    s.frame_start = 1
    s.skip_idle_wait = False
    for i, (label, rgba) in enumerate((("Inactive", (0, 0, 1, 1)), ("Active", (1, 0, 0, 1)))):
        _chain_rows(mid)[0].row_color = rgba
        assert bpy.ops.proteinblender.save_pose_color(pose_index=i, label=label) == {"FINISHED"}
        scene.frame_set(1 if i == 0 else 4)
        assert bpy.ops.proteinblender.keyframe_pose_color(
            pose_index=i, color_transition="GRADUAL" if i else "INSTANT", color_frames=6) == {"FINISHED"}
    scene.frame_set(1)
    for node in s.cast[0].brain.nodes:
        if node.bl_idname == "PBNodePose":
            pose = next(p for p in scene.pose_library if p.uid == node.pose_uid)
            node.color_choice = pose.color_uid
            node.color_transition = "INSTANT" if node.start_here else "GRADUAL"
            node.color_frames = 6
        elif node.bl_idname == "PBNodeWait":
            if node.inputs[0].links[0].from_node.start_here:
                node.wait_mode = "FIXED"
                node.wait_frames = 3
            else:
                # A fresh Wait should reopen with its new default mode, even
                # when the artist only edited the bounds.
                node.wait_min_frames, node.wait_max_frames = 20, 30
    assert bpy.ops.pb_sim.simulate("EXEC_DEFAULT") == {"FINISHED"}
    assert s.output_collection is not None, "baked output collection missing"
    assert len(s.output_collection.children) > 0, "per-cast child collections missing"
    assert len(s.output_collection.all_objects) > 0, "baked copies missing"
    copies = [o for o in s.output_collection.all_objects if o.type == 'POINTCLOUD']
    assert len(copies) == 2
    assert all(o.color[2] > 0.99 for o in copies)
    scene["pb_rt_pose_colors"] = _chain_rows(mid)[0].object_name


def build_ecorv_cleavage():
    """EcoRV + duplex DNA (1RVA/1RVC) complex with React (Split) derived products."""
    scene = bpy.context.scene
    assert bpy.ops.pb_sim.load_example("EXEC_DEFAULT", example="ECORV") == {"FINISHED"}

    s = scene.pb_agent_sim
    assert s.created, "EcoRV example did not initialize agent simulation"
    cast_by_name = {c.name: c for c in s.cast}
    assert {"EcoRV", "DNA", "DNA_P1", "DNA_P2"} <= set(cast_by_name), (
        f"expected EcoRV, DNA, DNA_P1, DNA_P2 in cast, got {sorted(cast_by_name)}"
    )
    assert cast_by_name["DNA_P1"].is_derived_product
    assert cast_by_name["DNA_P2"].is_derived_product

    # Compact fast bake exercising multi-puppet complex poses + derived product child collections.
    cast_by_name["EcoRV"].count = 1
    cast_by_name["DNA"].count = 1
    s.frames = 18
    s.ns_per_frame = 0.5
    s.seed = 11
    s.skip_idle_wait = False

    assert bpy.ops.pb_sim.simulate("EXEC_DEFAULT") == {"FINISHED"}
    assert s.output_collection is not None, "baked output collection missing"
    child_names = {c.name for c in s.output_collection.children}
    assert {"EcoRV", "DNA", "DNA_P1", "DNA_P2"} <= child_names, (
        f"missing per-cast child collections: {sorted(child_names)}"
    )
    assert len(s.output_collection.all_objects) > 0, "baked EcoRV objects missing"
    assert any(
        getattr(t, "has_anchor_relative", False)
        for p in scene.pose_library
        for t in p.transforms
    ), "expected at least one multi-puppet complex pose with anchor-relative transform"
    # Scrub to mid-timeline so frame-dependent visibility and F-curves are settled.
    scene.frame_set(9)


BUILDERS = {
    "puppet_morphsets": build_puppet_morphsets,
    "model_morphsets": build_model_morphsets,
    "morphsets": build_morphsets,
    "thermal_morphsets": build_thermal_morphsets,
    "empty": build_empty,
    "single_protein": build_single_protein,
    "multi_chain": build_multi_chain,
    "biological_assembly": build_biological_assembly,
    "scoped_symmetry": build_scoped_symmetry,
    "bent_filament": build_bent_filament,
    "domains": build_domains,
    "chain_rename": build_chain_rename,
    "chain_copy": build_chain_copy,
    "pivots": build_pivots,
    "keyframes": build_keyframes,
    "poses": build_poses,
    "pose_library": build_pose_library,
    "puppets": build_puppets,
    "linkers": build_linkers,
    "morph_linkers": build_morph_linkers,
    "dna": build_dna,
    "membrane": build_membrane,
    "force_fields": build_force_fields,
    "brownian": build_brownian,
    "visual_style": build_visual_style,
    "lighting": build_lighting,
    "kitchen_sink": build_kitchen_sink,
    "ligand_groups": build_ligand_groups,
    "agent_sim": build_agent_simulation,
    "ecorv_cleavage": build_ecorv_cleavage,
}

# Subsystems each builder is the round-trip guard for. Asserted by
# test_persistence_contract.py against the add-on's registered feature
# packages, so adding a subsystem without adding a builder fails the suite.
BUILDER_SUBSYSTEMS = {
    "puppet_morphsets": ("core", "operators", "panels"),
    "model_morphsets": ("core", "operators", "panels"),
    "morphsets": ("core", "operators", "panels"),
    "thermal_morphsets": ("core", "operators", "panels"),
    "empty": (),
    "single_protein": ("core",),
    "multi_chain": ("core",),
    "biological_assembly": ("core", "operators", "panels"),
    "scoped_symmetry": ("core", "operators", "panels"),
    "bent_filament": ("core", "operators", "panels"),
    "domains": ("core", "operators", "panels", "addon"),
    "chain_rename": ("core", "panels"),
    "chain_copy": ("core", "operators", "utils"),
    "pivots": ("core",),
    "keyframes": ("operators", "utils"),
    "poses": ("properties", "operators"),
    "pose_library": ("properties",),
    "puppets": ("operators", "layout"),
    "linkers": ("linkers",),
    "morph_linkers": ("linkers", "core"),
    "dna": ("dna_builder",),
    "membrane": ("membrane_builder",),
    "force_fields": ("membrane_builder",),
    "brownian": ("utils", "operators"),
    "visual_style": ("panels",),
    "lighting": ("core", "operators", "panels"),
    "kitchen_sink": ("core", "linkers", "dna_builder", "membrane_builder",
                     "operators", "properties", "panels"),
    "ligand_groups": ("core", "panels", "handlers"),
    "agent_sim": ("agent_sim",),
    "ecorv_cleavage": ("agent_sim",),
}
