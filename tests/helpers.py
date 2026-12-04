"""Shared test helpers for the ProteinBlender suite.

These are plain functions (no pytest, no fixtures) so they can be called from
any test module, from conftest fixtures, or from a bare `blender --python`
session. Everything here runs *inside* Blender's Python — `bpy` is imported
lazily at call time so the module can also be imported by tooling that only
wants the constants.

Import style: the top-level ``conftest.py`` puts the ``tests/`` directory on
``sys.path``, so any test module can simply ``import helpers as H``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Repo layout ---------------------------------------------------------------
TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
DATA_DIR = TESTS_DIR / "data"

# The addon is imported as a top-level package (see conftest bootstrap), so the
# module path is plain ``proteinblender.*`` rather than the installed
# ``bl_ext.*`` extension path.
PKG = "proteinblender"


# --------------------------------------------------------------------------
# Addon / scene-manager access
# --------------------------------------------------------------------------

def scene_manager_module():
    return sys.modules[f"{PKG}.utils.scene_manager"]


def sm():
    """Return the live ProteinBlenderScene singleton."""
    return scene_manager_module().ProteinBlenderScene.get_instance()


def data_path(name: str) -> str:
    """Absolute path to a bundled structure fixture under tests/data."""
    return str(DATA_DIR / name)


def drawn_copy_centres(obj, kind=None):
    """World centre of every piece of geometry Blender draws through ``obj``.

    One entry per instance (an assembly's copy) and one for what ``obj``
    draws itself (a filament's realized painted copies), read off the
    evaluated depsgraph with each entry's own matrix. ``kind`` keeps only
    the pieces drawn as one kind of geometry: 'MESH' (a surface or a
    cartoon) or 'POINTCLOUD' (spheres).
    """
    import bpy
    import numpy as np

    bpy.context.view_layer.update()
    centres = []
    for entry in bpy.context.evaluated_depsgraph_get().object_instances:
        owner = entry.parent.original if entry.is_instance else entry.object.original
        data = entry.object.data
        count = len(getattr(data, 'points', ()) or getattr(data, 'vertices', ()))
        if owner.name != obj.name or not count or 'position' not in data.attributes:
            continue
        if kind is not None and entry.object.type != kind:
            continue
        position = np.empty(count * 3)
        data.attributes['position'].data.foreach_get('vector', position)
        matrix = np.array(entry.matrix_world)
        world = position.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]
        centres.append(world.mean(axis=0))
    return centres


def visible_alpha_carbon(owner_names, residue):
    """World position of a residue's alpha carbon as Blender draws it.

    Read from the evaluated depsgraph: the point cloud geometry nodes emit for
    ``owner_names`` (Spheres style, one point per atom), mapped by each
    instance's own matrix. Nothing here goes through add-on helpers. Exactly
    one visible alpha carbon must match.
    """
    import bpy
    import numpy as np

    owners = set(owner_names)
    bpy.context.view_layer.update()
    found = []
    for instance in bpy.context.evaluated_depsgraph_get().object_instances:
        owner = (instance.parent.original if instance.is_instance
                 else instance.object.original)
        if owner.name not in owners or instance.object.type != 'POINTCLOUD':
            continue
        data = instance.object.data
        attrs = data.attributes
        if 'res_id' not in attrs or 'is_alpha_carbon' not in attrs:
            continue
        count = len(data.points)
        res = np.empty(count, dtype=np.int32)
        alpha = np.empty(count, dtype=bool)
        pos = np.empty(count * 3)
        attrs['res_id'].data.foreach_get('value', res)
        attrs['is_alpha_carbon'].data.foreach_get('value', alpha)
        attrs['position'].data.foreach_get('vector', pos)
        matrix = np.array(instance.matrix_world)
        for index in np.flatnonzero((res == residue) & alpha):
            found.append(matrix[:3, :3] @ pos.reshape(-1, 3)[index] + matrix[:3, 3])
    assert len(found) == 1, f"{sorted(owners)} residue {residue}: {len(found)} visible CAs"
    return found[0]


def morph_output_named(member_name):
    """The one Morphset output object drawing the member called ``member_name``."""
    import bpy
    owners = [o.name for o in bpy.context.scene.objects
              if o.get('pb_morphset_output') and o.name.endswith(member_name)]
    assert len(owners) == 1, f"expected one output drawing {member_name}: {owners}"
    return owners[0]


def chimera_like_ensemble(target, source='2bbn.pdb.gz', models=3):
    """Write ``source``'s first models with only MODEL/ATOM records.

    That is what a ChimeraX morph looks like to the importer: several models
    of the same atoms and no experiment record, so "Detect from file" refuses
    it and the user has to choose "States for Morphsets". Bundled 2BBN gives
    two chains, A and B, that both change shape between models.
    """
    import gzip
    from pathlib import Path

    keep = ('MODEL ', 'ATOM  ', 'TER', 'ENDMDL')
    lines, model = [], 0
    with gzip.open(data_path(source), 'rt') as handle:
        for line in handle:
            if line.startswith('MODEL '):
                model += 1
            if model > models:
                break
            if line.startswith(keep):
                lines.append(line)
    target = Path(target)
    target.write_text(''.join(lines) + 'END\n')
    return target


# --------------------------------------------------------------------------
# Scene reset  (headless Blender is one long-lived process — every test must
# tear the scene + addon registry down or state bleeds between tests)
# --------------------------------------------------------------------------

# A new scene's timeline. A test that sets its own frame range or step leaves
# it on the one scene every test shares: a step of 24, left by a render of
# frames 1, 25 and 49, made the next render of frames 1-3 write frame 1 alone.
# test_harness_smoke holds these to a scene Blender has just made.
TIMELINE = {"frame_start": 1, "frame_end": 250, "frame_step": 1, "frame_current": 1}


def reset_scene():
    """Delete everything the addon manages, then flush orphan datablocks.

    Individual removals remain best-effort because Blender can invalidate an
    RNA wrapper while a deletion cascade is running.  The autouse fixture calls
    ``harness_contract.assert_clean_scene`` afterwards, so an ignored exception
    can no longer silently contaminate the next test.
    """
    import bpy

    mgr = sm()
    for ident in list(getattr(mgr, "molecules", {}).keys()):
        try:
            mgr.delete_molecule(ident)
        except Exception:
            try:
                del mgr.molecules[ident]
            except Exception:
                pass

    scene = bpy.context.scene
    # Lighting uses persistent ID references so renamed lights/worlds remain
    # recoverable. Restore its world before scrubbing those references.
    if scene.world == scene.get('pb_lighting_world'):
        scene.world = scene.get('pb_lighting_previous_world')
    import importlib
    importlib.import_module(PKG + '.core.illustration_outline').restore(scene)
    importlib.import_module(PKG + '.core.lighting')._illustration_display(
        bpy.context, False, False, False)
    effects = getattr(scene, 'compositor_effects', None)
    if effects is not None:
        effects.clear()
    else:
        scene.compositing_node_group = None
    for key in list(scene.keys()):
        # pb_rt_*: what a save/load builder records for its own verifier.
        # Left behind, the next builder's file carries it and its verifier
        # looks for a scene that is not there.
        if (key.startswith('pb_lighting_') or key == 'pb_scene_lighting'
                or key.startswith('pb_rt_')):
            del scene[key]
    # Transient pickers whose enum items are computed from the active molecule.
    # A value left behind by the previous test is meaningless against the next
    # one's structure, and now that pb_assembly_id names the *state* on screen
    # rather than only the next build, a stale one is order-dependent noise.
    # The assembly builder's controls live on the scene as well. A test that
    # builds a filament down -Y must not leave the next one's ring lying on
    # its side, where a cutaway along Y has nothing to take away.
    # Read from the builder's own list of them, so a control added later is
    # reset too rather than leaking into whichever test runs next.
    from proteinblender.operators.assembly_operators import SYMMETRY_SETTINGS
    for prop_name in ("pb_assembly_id",
                      *(prop for _key, prop, _default in SYMMETRY_SETTINGS),
                      "pb_cutaway_normal", "pb_cutaway_offset", "pb_bend_nodes"):
        try:
            scene.property_unset(prop_name)
        except Exception:
            pass

    # Import settings (pdb_id, remote_format, ...) and membrane settings
    # (shape, size, ...) live on the scene and the helpers set them. Restoring
    # the defaults keeps one test's choices from deciding what a later test
    # sees, whatever order they run in: a sphere left by one membrane test
    # once made the next test's 40 x 40 sheet a 15 A sphere.
    for group_name in ("protein_props", "membrane_builder_props",
                       "pb_agent_sim", "pb_dock_edit"):
        group = getattr(scene, group_name, None)
        if group is None:
            continue
        for prop in group.bl_rna.properties:
            if prop.identifier == "rna_type":
                continue
            try:
                if prop.type == "COLLECTION":
                    coll = getattr(group, prop.identifier)
                    while len(coll) > 0:
                        coll.remove(0)
                elif not prop.is_readonly:
                    group.property_unset(prop.identifier)
            except Exception:
                pass

    for coll_name in ("molecule_list_items", "outliner_items", "pb2_linkers",
                      "pose_library", "chain_selections"):
        coll = getattr(scene, coll_name, None)
        if coll is not None:
            try:
                while len(coll) > 0:
                    coll.remove(0)
            except Exception:
                pass

    # Remove all objects, then orphaned data of every relevant type.
    for obj in list(bpy.data.objects):
        try:
            bpy.data.objects.remove(obj, do_unlink=True)
        except Exception:
            pass
    for blockset in (bpy.data.meshes, bpy.data.curves, bpy.data.lattices,
                     bpy.data.pointclouds, bpy.data.actions,
                     bpy.data.materials, bpy.data.node_groups,
                     bpy.data.collections, bpy.data.armatures):
        for blk in list(blockset):
            try:
                blockset.remove(blk)
            except Exception:
                pass

    for blockset in (bpy.data.lights, bpy.data.worlds):
        for block in list(blockset):
            if block.users == 0 and (blockset == bpy.data.lights or block.get('pb_scene_lighting')):
                blockset.remove(block)

    # The start first, as an end set below a leaked start drags the start down.
    scene.frame_start = TIMELINE["frame_start"]
    scene.frame_end = TIMELINE["frame_end"]
    scene.frame_step = TIMELINE["frame_step"]
    scene.frame_set(TIMELINE["frame_current"])

    try:
        bpy.context.view_layer.update()
    except Exception:
        pass


# --------------------------------------------------------------------------
# Import helpers
# --------------------------------------------------------------------------

def hetero_object_names(molecule_id: str, label: str) -> list[str]:
    """The objects of a protein's ligands, its ions or its water, by label
    ("Ligands", "Ions", "Water"): one for the ions or the water, and one for
    each ligand, under whichever chain it is listed (each ligand's row id is
    the protein's id, "_hetero_ligand_" and its number; a file saved while the
    ligands were one object has one row, "_hetero_ligand")."""
    import bpy

    rows = [r for r in bpy.context.scene.outliner_items
            if r.item_type == "HETERO" and r.object_name and not r.reference_target_id]
    if label.startswith("Ligands"):
        key = f"{molecule_id}_hetero_ligand"
        return [r.object_name for r in rows
                if r.item_id == key or r.item_id.startswith(f"{key}_")]
    row = next(r for r in rows if r.parent_id == molecule_id and r.name.startswith(label))
    return [row.object_name]


def show_groups(molecule_id: str, *kinds: str) -> None:
    """Tick ``ligands`` / ``ions`` / ``water`` in a protein's pencil, as a user
    does before ions or water are drawn or listed."""
    import bpy

    result = bpy.ops.proteinblender.edit_protein_visuals(
        "EXEC_DEFAULT", item_id=molecule_id, **{f"show_{kind}": True for kind in kinds})
    if result != {"FINISHED"}:
        raise RuntimeError(f"could not show {kinds} of {molecule_id}: {result}")


def import_local(filename: str, identifier: str | None = None,
                 style: str | None = "spheres") -> str:
    """Import a bundled local structure (offline). Returns the molecule id.

    Executes the public local-import operator used by the file browser. When a
    test needs a stable custom identifier, it then uses the public rename
    operator instead of calling the scene manager directly.

    Drawn as Spheres by default: most tests measure the atoms Blender draws,
    and only Spheres draws one point per atom. A local file's own first style
    is Cartoon (``test_local_file_import.py`` pins that); pass ``style=None``
    to keep it, or name another style.
    """
    import bpy

    path = data_path(filename)
    if not os.path.exists(path):
        raise FileNotFoundError(f"test fixture missing: {path}")
    mgr = sm()
    before = set(mgr.molecules.keys())
    requested_id = identifier or os.path.splitext(os.path.basename(filename))[0]
    result = bpy.ops.molecule.import_local(
        "EXEC_DEFAULT", filepath=path, identifier_override=requested_id,
        style_override=style or "")
    if result != {"FINISHED"}:
        raise RuntimeError(f"molecule.import_local failed for {path}")
    new = sorted(set(mgr.molecules.keys()) - before)
    if not new:
        raise RuntimeError(f"no new molecule registered for {path}")
    imported_id = new[-1]
    if imported_id != requested_id:
        raise RuntimeError(
            f"public import returned {imported_id!r}, expected {requested_id!r}")
    return imported_id


def import_pdb(pdb_id: str, fmt: str = "pdb") -> str:
    """Import a protein via the public operator (network fetch from RCSB).

    Mark tests that call this with ``@pytest.mark.network``.
    """
    import bpy
    scene = bpy.context.scene
    scene.protein_props.import_method = "PDB"
    scene.protein_props.pdb_id = pdb_id
    scene.protein_props.remote_format = fmt
    mgr = sm()
    before = set(mgr.molecules.keys())
    bpy.ops.molecule.import_protein()
    new = sorted(set(mgr.molecules.keys()) - before)
    if not new:
        raise RuntimeError(f"import_protein produced no molecule for {pdb_id}")
    return new[-1]


def build_dna(seq="ATCGATCGATCG", name_prefix="DNA", nt="DNA", ds=True,
              style="ball_and_stick"):
    """Build a nucleic-acid structure through the DNA builder operator.

    Returns the created object (first pb_is_nucleic_acid object with the prefix).
    """
    import bpy
    props = bpy.context.scene.dna_builder_props
    props.nucleic_type = nt
    props.sequence = seq
    props.double_stranded = ds
    props.style = style
    props.name_prefix = name_prefix
    bpy.ops.proteinblender.build_dna()
    for o in bpy.data.objects:
        if o.get("pb_is_nucleic_acid") and o.name.startswith(name_prefix):
            return o
    raise RuntimeError(f"build_dna({name_prefix}) produced no nucleic object")


def build_membrane(**overrides):
    """Build a membrane through the operator. `overrides` set membrane props.

    Returns the set of object names created by the build (so callers can find
    the membrane surface / lipid objects regardless of naming).
    """
    import bpy
    from proteinblender.membrane_builder.membrane_props import (
        begin_new_membrane_draft,
    )
    props = bpy.context.scene.membrane_builder_props
    # As the Create New Membrane dialog does on opening. Without it the
    # overrides below are edits to whichever membrane is active, so a second
    # build would quietly reshape the first.
    begin_new_membrane_draft(props)
    for key, val in overrides.items():
        setattr(props, key, val)
    before = set(o.name for o in bpy.data.objects)
    bpy.ops.proteinblender.build_membrane()
    after = set(o.name for o in bpy.data.objects)
    return sorted(after - before)


# --------------------------------------------------------------------------
# Lookups / assertions support
# --------------------------------------------------------------------------

def list_item(mol_id):
    """Return the MoleculeListItem PropertyGroup for a molecule id, or None."""
    import bpy
    for it in bpy.context.scene.molecule_list_items:
        if it.identifier == mol_id:
            return it
    return None


def outliner_items_of_type(item_type):
    import bpy
    return [it for it in bpy.context.scene.outliner_items
            if it.item_type == item_type]


def select_only(obj):
    import bpy
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def split_domain_from_outliner(molecule_id, chain_id, start, end,
                               domain_id=None):
    """Split through the operator exposed by the Protein Outliner panel."""
    import bpy

    scene_manager_module().build_outliner_hierarchy(bpy.context)
    scene = bpy.context.scene
    scene.selected_molecule_id = molecule_id
    target = None
    if domain_id:
        target = next((item for item in scene.outliner_items
                       if item.item_type == "DOMAIN"
                       and item.item_id == domain_id), None)
    if target is None:
        molecule = sm().molecules[molecule_id]
        accepted_ids = {str(chain_id)}
        for index, author_id in molecule.chain_mapping.items():
            if str(author_id) == str(chain_id):
                accepted_ids.add(str(index))
        target = next(item for item in scene.outliner_items
                      if item.item_type == "CHAIN"
                      and item.parent_id == molecule_id
                      and (item.chain_id in accepted_ids
                           or item.name == f"Chain {chain_id}"))
    for item in scene.outliner_items:
        item.is_selected = item.item_id == target.item_id
    return bpy.ops.proteinblender.split_domain_popup(
        "EXEC_DEFAULT", item_id=target.item_id, item_type=target.item_type,
        split_start=start, split_end=end)


# --------------------------------------------------------------------------
# Geometry snapshot support (for syrupy regression of GN / mesh output)
# --------------------------------------------------------------------------

def evaluated_atom_positions(objects):
    """World-space positions of the atoms Blender actually evaluated and drew.

    ``eval_positions`` is useless for anything molecular: MolecularNodes emits a
    **point cloud**, so ``to_mesh()`` hands back zero vertices for a molecule or
    a domain, and a molecule *object* evaluates to an empty point cloud of its
    own - the atoms are drawn by its chain domains, not by the parent. A caller
    that measured the parent alone measured nothing at all, and reductions over
    the empty array raise rather than fail an assertion.

    Pass every object the item draws through (a molecule object *and* its
    domains) and get back an ``(N, 3)`` array. This reads Blender's own
    evaluated output, mapped by each instance's own ``matrix_world``, so it goes
    nowhere near the add-on's coordinate helpers - which is what makes it usable
    as ground truth for pivot placement.
    """
    import bpy
    import numpy as np

    wanted = {getattr(o, "name", o) for o in objects}
    depsgraph = bpy.context.evaluated_depsgraph_get()
    chunks = []
    for instance in depsgraph.object_instances:
        parent = instance.parent
        if parent is None or parent.original.name not in wanted:
            continue
        data = instance.object.data
        count = len(getattr(data, "points", ()))
        if not count:
            continue
        local = np.zeros(count * 3)
        data.attributes["position"].data.foreach_get("vector", local)
        matrix = np.array(instance.matrix_world)
        chunks.append(local.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3])
    if not chunks:
        return np.zeros((0, 3))
    return np.concatenate(chunks)


def drawn_geometry(objects):
    """``(atom points, mesh faces)`` Blender draws for ``objects`` (objects or names).

    Read off the evaluated depsgraph, not the node tree: Spheres puts a point
    per atom in a point cloud; Cartoon and Surface draw a mesh and no atom
    points. Pass a molecule object *and* its domains, as for
    :func:`evaluated_atom_positions`.
    """
    import bpy

    names = {getattr(o, "name", o) for o in objects}
    bpy.context.view_layer.update()
    points = faces = 0
    for instance in bpy.context.evaluated_depsgraph_get().object_instances:
        owner = (instance.parent.original if instance.is_instance
                 else instance.object.original)
        if owner.name not in names:
            continue
        data = instance.object.data
        if instance.object.type == "POINTCLOUD" and "res_id" in data.attributes:
            points += len(data.points)
        elif instance.object.type == "MESH":
            faces += len(data.polygons)
    return points, faces


def eval_positions(obj):
    """Evaluated vertex positions of an object (after modifiers/GN), as a
    numpy (N, 3) float array. The single most useful geometry regression
    signal — feed it to the ``geo_snapshot`` fixture.

    Molecules and domains are the exception: they evaluate to a point cloud,
    not a mesh, so this returns an empty array for them. Use
    :func:`evaluated_atom_positions` there."""
    import bpy
    import numpy as np
    deps = bpy.context.evaluated_depsgraph_get()
    ev = obj.evaluated_get(deps)
    mesh = ev.to_mesh()
    n = len(mesh.vertices)
    arr = np.empty(n * 3, dtype=np.float64)
    if n:
        mesh.vertices.foreach_get("co", arr)
    ev.to_mesh_clear()
    return arr.reshape(-1, 3)


def geometry_summary(obj):
    """A compact, deterministic dict summarising an object's evaluated
    geometry — vertex count, bounding box, centroid. Stable enough to snapshot
    without tripping on floating-point noise (values rounded)."""
    pos = eval_positions(obj)
    if len(pos) == 0:
        return {"verts": 0}
    return {
        "verts": int(len(pos)),
        "bbox_min": [round(float(x), 3) for x in pos.min(axis=0)],
        "bbox_max": [round(float(x), 3) for x in pos.max(axis=0)],
        "centroid": [round(float(x), 3) for x in pos.mean(axis=0)],
    }


# --------------------------------------------------------------------------
# Independent ground truth (no addon code) for pivot / residue-position tests
# --------------------------------------------------------------------------
#
# The rule (see CLAUDE.md "Ground truth must be independent of the code under
# test"): a pivot/position test must not compute its expected value with the
# same helper the operator calls. These parse the source PDB with biotite and
# render pixels with Blender - neither touches proteinblender code - so they can
# falsify a bug instead of moving with it.

# MolecularNodes scales Angstrom -> Blender units by this factor at import
# (utils/molecularnodes/entities/molecule/molecule.py). Distances in the mesh's
# world space are PDB Angstrom distances times this.
WORLD_SCALE = 0.01


def pdb_amino_acid_cas(filename: str, chain_letter: str):
    """{res_id: (x, y, z)} for the amino-acid alpha carbons of one chain, read
    straight from the PDB fixture with biotite.

    Independent of the addon: it re-parses the source file and uses biotite's
    filter_amino_acids, so it excludes bound ions/ligands (e.g. 1ATN's Ca2+,
    atom name 'CA') and keeps modified residues. Coordinates are in Angstrom, in
    the PDB frame - compare via transform-invariant pairwise distances, not
    absolute positions (the mesh is scaled and re-centred).
    """
    import numpy as np
    import biotite.structure as struc
    import biotite.structure.io.pdb as pdb

    arr = pdb.PDBFile.read(data_path(filename)).get_structure(model=1)
    chain = arr[arr.chain_id == chain_letter]
    names = np.char.strip(chain.atom_name.astype(str))
    mask = (np.char.upper(names) == "CA") & struc.filter_amino_acids(chain)
    return {int(r): tuple(float(c) for c in xyz)
            for r, xyz in zip(chain.res_id[mask], chain.coord[mask])}


def assert_world_points_match_residues(points_by_label, cas, scale=WORLD_SCALE,
                                       atol=2e-3):
    """Verify a set of world-space points landed on the intended PDB residues,
    using only pairwise distances (invariant under the unknown rigid+scale
    transform between PDB Angstrom space and the mesh's world space).

    ``points_by_label``: {label: mathutils.Vector | (x,y,z)} - the operator
    results. ``cas``: {label: (x,y,z)} - the PDB Angstrom ground truth for the
    residue each label should have landed on. For every pair of labels, the
    world distance must equal the PDB distance times ``scale``. A pivot that
    landed on the wrong atom (say a central ion instead of the terminus) breaks
    at least one pair, so this cannot pass with the bug present.
    """
    import numpy as np

    labels = list(points_by_label)
    assert set(labels) == set(cas), "label mismatch between points and CAs"
    problems = []
    for i in range(len(labels)):
        for j in range(i + 1, len(labels)):
            a, b = labels[i], labels[j]
            pw = float(np.linalg.norm(np.array(tuple(points_by_label[a]))
                                      - np.array(tuple(points_by_label[b]))))
            pdb_d = float(np.linalg.norm(np.array(cas[a]) - np.array(cas[b])))
            if abs(pw - pdb_d * scale) > atol:
                problems.append(
                    f"{a}<->{b}: world {pw:.4f} vs pdb {pdb_d * scale:.4f} "
                    f"(pdb {pdb_d:.2f} A x {scale})")
    assert not problems, (
        "world pivot points do not match the intended residues:\n  "
        + "\n  ".join(problems))


def render_coverage(tmp_path, resolution=96):
    """Pixels covered by geometry in a Cycles render (film_transparent alpha>0).

    Ground truth for 'is anything on screen' and, compared frame-to-frame, for
    'did the geometry move' - Blender's renderer, independent of any addon
    coordinate maths.
    """
    import bpy
    import numpy as np

    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.samples = 1
    scene.cycles.device = "CPU"
    scene.render.resolution_x = resolution
    scene.render.resolution_y = resolution
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    out = str(tmp_path / "cov.png")
    scene.render.filepath = out
    cam_data = bpy.data.cameras.new("cov_cam")
    cam = bpy.data.objects.new("cov_cam", cam_data)
    scene.collection.objects.link(cam)
    cam.location = (0, -12, 0)
    cam.rotation_euler = (1.5707963, 0, 0)
    scene.camera = cam
    try:
        bpy.ops.render.render(write_still=True)
        img = bpy.data.images.load(out)
        try:
            px = np.array(img.pixels[:], dtype=np.float32).reshape(-1, 4)
            return px[:, 3] > 0.01
        finally:
            bpy.data.images.remove(img)
    finally:
        bpy.data.objects.remove(cam, do_unlink=True)
        bpy.data.cameras.remove(cam_data)
