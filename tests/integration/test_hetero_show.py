"""The protein's pencil has a checkbox for its ligands, its ions and its water.

Ligands start ticked, so that a structure's drugs and cofactors are there to be
seen; ions and water start unticked, so that they do not crowd the view.
What a ligand can do on its own is in ``test_ligands.py``.

Ground truth is the structure files' own text (residue names, numbers and
coordinates) against what Blender draws, never the add-on's own counts.
"""

import gzip

import bpy
import numpy as np
import pytest

import helpers as H

FIXTURE = "4bv3.cif.gz"
LIGAND_NAMES = {"NAD", "APR", "OCZ", "GOL"}
ION_NAMES = {"ZN", "NA", "CL", "NO3"}
WATER_NAMES = {"HOH"}
NAMES = {"ligands": LIGAND_NAMES, "ions": ION_NAMES, "water": WATER_NAMES}
LABELS = {"ligands": "Ligands", "ions": "Ions", "water": "Water"}

ANGSTROM = 0.01     # Blender units per angstrom, MolecularNodes' scale


def _atoms():
    """Author chain A of 4BV3: (group_PDB, res_name, auth_seq_id, altloc, xyz)."""
    found = []
    with gzip.open(H.data_path(FIXTURE), "rt") as handle:
        for line in handle:
            if line.startswith(("ATOM ", "HETATM")):
                f = line.split()
                if f[18] == "A":
                    found.append((f[0], f[5], int(f[16]), f[4],
                                  tuple(float(v) for v in f[10:13])))
    return found


def _file_res_ids(names):
    return {a[2] for a in _atoms() if a[0] == "HETATM" and a[1] in names}


def _polymer_res_ids():
    return {a[2] for a in _atoms() if a[0] == "ATOM"}


def _drawn(names=None):
    """(res_id, world position) of every vertex Blender draws, optionally only
    for the objects named."""
    bpy.context.view_layer.update()
    ids, points = [np.zeros(0, int)], [np.zeros((0, 3))]
    for instance in bpy.context.evaluated_depsgraph_get().object_instances:
        owner = (instance.parent.original if instance.is_instance
                 else instance.object.original)
        if names is not None and owner.name not in names:
            continue
        if instance.object.type not in ("MESH", "POINTCLOUD"):
            continue
        data = instance.object.data
        attr = data.attributes.get("res_id")
        if attr is None or attr.domain != "POINT" or not len(attr.data):
            continue
        n = len(attr.data)
        res = np.zeros(n, dtype=np.int32)
        attr.data.foreach_get("value", res)
        co = np.zeros(n * 3, dtype=np.float32)
        data.attributes["position"].data.foreach_get("vector", co)
        matrix = np.array(instance.matrix_world)
        ids.append(res)
        points.append(co.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3])
    return np.concatenate(ids), np.concatenate(points)


def _drawn_ids(names=None):
    return set(int(i) for i in _drawn(names)[0])


def _is_ligand(mid, row):
    return row.item_id.startswith(f"{mid}_hetero_ligand_")


def _rows(mid):
    """The protein's ligand rows, under its chains, and its Ions and Water
    rows, under it, as the outliner lists them."""
    return [it for it in bpy.context.scene.outliner_items
            if it.item_type == "HETERO" and not it.reference_target_id
            and (it.parent_id == mid or _is_ligand(mid, it))]


def _row(mid, label):
    return next(r for r in _rows(mid) if r.name.startswith(label))


def _labels(mid):
    """The kinds the outliner lists for the protein, in its order."""
    found = []
    for row in _rows(mid):
        label = "Ligands" if _is_ligand(mid, row) else row.name.split(" (")[0]
        if label not in found:
            found.append(label)
    return found


def _show(mid, **kinds):
    return bpy.ops.proteinblender.edit_protein_visuals(
        'EXEC_DEFAULT', item_id=mid,
        **{f"show_{kind}": value for kind, value in kinds.items()})


@pytest.fixture
def sirt3(scene):
    mid = H.import_local(FIXTURE, "4bv3")
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    return mid


@pytest.fixture
def bare(sirt3):
    """4BV3 with its ligands unticked too: the protein alone."""
    _show(sirt3, ligands=False)
    return sirt3


def _names(mid, label):
    return H.hetero_object_names(mid, label)


@pytest.mark.integration
def test_import_shows_the_protein_and_its_ligands(sirt3):
    assert _labels(sirt3) == ["Ligands"]
    assert _drawn_ids() == _polymer_res_ids() | _file_res_ids(LIGAND_NAMES)


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["ligands", "ions", "water"])
def test_each_tick_shows_its_own_kind(bare, kind):
    sirt3 = bare
    expected = _file_res_ids(NAMES[kind])
    assert expected     # sanity: the file has some

    assert _show(sirt3, **{kind: True}) == {"FINISHED"}

    assert _labels(sirt3) == [LABELS[kind]]
    if kind == "ligands":
        assert len(_rows(sirt3)) == len(expected)       # one row each
    else:
        assert _rows(sirt3)[0].name == f"{LABELS[kind]} ({len(expected)})"
    assert _drawn_ids(_names(sirt3, LABELS[kind])) == expected
    assert _drawn_ids() == _polymer_res_ids() | expected


@pytest.mark.integration
def test_water_stands_where_the_file_puts_it(sirt3):
    """Every water keeps the file's own offset from a residue of the protein."""
    _show(sirt3, water=True)
    by_res = {}
    for group, _name, res, alt, xyz in _atoms():
        if alt in (".", "A"):
            by_res.setdefault(res, []).append(xyz)
    plain = {a[2] for a in _atoms()} - {a[2] for a in _atoms() if a[3] != "."}
    anchor = min(r for r in plain if r in _polymer_res_ids())
    anchor_file = np.mean(by_res[anchor], axis=0)

    domains = [d.object.name for d in H.sm().molecules[sirt3].domains.values()]
    ids, points = _drawn(domains)
    anchor_drawn = points[ids == anchor].mean(axis=0)
    ids, points = _drawn([_row(sirt3, "Water").object_name])

    checked = 0
    for res in sorted(plain & _file_res_ids(WATER_NAMES)):
        drawn = points[ids == res].mean(axis=0) - anchor_drawn
        expected = (np.array(by_res[res][0]) - anchor_file) * ANGSTROM
        np.testing.assert_allclose(drawn, expected, atol=2e-3, err_msg=f"HOH {res}")
        checked += 1
    assert checked > 100


@pytest.mark.integration
def test_a_protein_with_only_waters_offers_them(scene):
    """1UBQ holds no ligand and no ion: its HETATM records are 58 HOH, 77-134."""
    mid = H.import_local("1ubq.pdb", "1ubq")
    expected = set()
    with open(H.data_path("1ubq.pdb")) as handle:
        for line in handle:
            if line.startswith("HETATM"):
                assert line[17:20] == "HOH"
                expected.add(int(line[22:26]))
    assert _drawn_ids().isdisjoint(expected)
    _show(mid, water=True)
    assert _drawn_ids([_row(mid, "Water").object_name]) == expected


@pytest.mark.integration
def test_water_stays_out_of_the_protein_atoms(sirt3):
    """Conformations, alignment and morphs match the protein's atoms one to
    one, so a tick must not change them - and a conformation must still load."""
    import os
    import tempfile
    from proteinblender.core import conformation_library
    molecule = H.sm().molecules[sirt3]
    # An importer keeps one alternate location of each residue, its first (APR
    # 1393 is all location B, so "the A ones" would lose it).
    first = {}
    for _group, _name, res, alt, _xyz in _atoms():
        if alt != ".":
            first.setdefault(res, alt)
    kept = [a for a in _atoms() if a[1] != "HOH" and a[3] in (".", first.get(a[2]))]
    _show(sirt3, ligands=True, ions=True, water=True)
    assert len(molecule.object.data.vertices) == len(kept)

    with gzip.open(H.data_path(FIXTURE), "rb") as handle:
        text = handle.read()
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "4bv3.cif")
        with open(path, "wb") as out:
            out.write(text)
        assert conformation_library.add_file(molecule, path) == 1


@pytest.mark.integration
def test_unticking_hides_the_group_and_keeps_its_look(bare):
    sirt3 = bare
    _show(sirt3, water=True)
    row_id = _row(sirt3, "Water").item_id
    assert bpy.ops.proteinblender.edit_hetero_group(
        'EXEC_DEFAULT', item_id=row_id, vs_style='spheres', vs_size=2.0,
        vs_color=(1.0, 0.0, 0.0, 1.0), vs_by_element=False) == {"FINISHED"}
    ids, points = _drawn([_row(sirt3, "Water").object_name])
    res = int(ids[0])
    width = np.ptp(points[ids == res, 0])
    assert width > 0

    _show(sirt3, water=False)
    assert _labels(sirt3) == []
    assert _drawn_ids() == _polymer_res_ids()

    _show(sirt3, water=True)
    row = _row(sirt3, "Water")
    ids, points = _drawn([row.object_name])
    assert np.ptp(points[ids == res, 0]) == pytest.approx(width, rel=1e-4)
    assert tuple(row.row_color)[:3] == pytest.approx((1.0, 0.0, 0.0), abs=1e-4)


@pytest.mark.integration
def test_a_tick_leaves_the_other_kinds_and_the_style_alone(sirt3):
    _show(sirt3, ligands=True)
    _show(sirt3, ions=True)
    assert _labels(sirt3) == ["Ligands", "Ions"]
    # An edit that names no kind changes no kind.
    assert bpy.ops.proteinblender.edit_protein_visuals(
        'EXEC_DEFAULT', item_id=sirt3, vs_style='sticks') == {"FINISHED"}
    assert _labels(sirt3) == ["Ligands", "Ions"]
    assert H.sm().molecules[sirt3].style == 'sticks'


@pytest.mark.integration
def test_the_protein_eye_does_not_bring_back_what_is_unticked(sirt3):
    _show(sirt3, ligands=True)
    for _ in range(2):      # off, then on
        assert bpy.ops.proteinblender.toggle_visibility(item_id=sirt3) == {"FINISHED"}
    assert _drawn_ids() == _polymer_res_ids() | _file_res_ids(LIGAND_NAMES)


@pytest.mark.integration
def test_unticked_stays_hidden_through_its_visibility_keys(sirt3):
    scene = bpy.context.scene
    names = _names(sirt3, "Ligands")
    for frame, visible in ((1, True), (10, False), (20, True)):
        scene.frame_set(frame)
        for name in names:
            if (not bpy.data.objects[name].hide_viewport) != visible:
                row = next(r for r in _rows(sirt3) if r.object_name == name)
                bpy.ops.proteinblender.toggle_visibility(item_id=row.item_id)
        # Create Keyframe's row for all of the protein's ligands.
        assert bpy.ops.proteinblender.create_keyframe(
            'EXEC_DEFAULT', frame_number=frame, hetero_items=[{
                "item_id": f"{sirt3}_hetero_ligand", "name": "4bv3 Ligands", "object_name": "",
                "use_group": True, "keyframe_visibility": True,
                "keyframe_color": False, "keyframe_size": False}]) == {"FINISHED"}
    expected = _file_res_ids(LIGAND_NAMES)

    _show(sirt3, ligands=False)
    for frame in (1, 10, 20):
        scene.frame_set(frame)
        assert _drawn_ids(names) == set(), frame

    _show(sirt3, ligands=True)      # at frame 20, keyed visible
    assert _drawn_ids(names) == expected
    for frame, drawn in ((1, expected), (10, set()), (20, expected)):
        scene.frame_set(frame)
        assert _drawn_ids(names) == drawn, frame
        assert all(bpy.data.objects[n].hide_render == (not drawn) for n in names), frame


@pytest.mark.integration
def test_a_tick_between_hidden_keys_follows_the_keys(bare):
    """Ticked while its keys say hidden, the group is listed but not drawn."""
    sirt3 = bare
    scene = bpy.context.scene
    _show(sirt3, ions=True)
    row = _row(sirt3, "Ions")
    name = row.object_name
    bpy.ops.proteinblender.toggle_visibility(item_id=row.item_id)
    row = _row(sirt3, "Ions")
    bpy.ops.proteinblender.create_keyframe(
        'EXEC_DEFAULT', frame_number=1, hetero_items=[{
            "item_id": row.item_id, "name": row.name, "object_name": name,
            "use_group": True, "keyframe_visibility": True,
            "keyframe_color": False, "keyframe_size": False}])
    _show(sirt3, ions=False)
    _show(sirt3, ions=True)
    assert _labels(sirt3) == ["Ions"]
    assert _drawn_ids([name]) == set()
    scene.frame_set(5)
    assert _drawn_ids([name]) == set()


@pytest.mark.integration
def test_a_duplicate_keeps_the_ticks_and_the_look(sirt3):
    _show(sirt3, ligands=True, water=True)
    assert bpy.ops.proteinblender.edit_hetero_group(
        'EXEC_DEFAULT', item_id=_row(sirt3, "Water").item_id,
        vs_color=(0.0, 1.0, 0.0, 1.0), vs_by_element=False) == {"FINISHED"}
    before = set(H.sm().molecules)
    assert bpy.ops.molecule.duplicate_protein(molecule_id=sirt3) == {"FINISHED"}
    copy_id = (set(H.sm().molecules) - before).pop()

    assert _labels(copy_id) == ["Ligands", "Water"]
    assert _drawn_ids([_row(copy_id, "Water").object_name]) == _file_res_ids(WATER_NAMES)
    assert tuple(_row(copy_id, "Water").row_color)[:3] == pytest.approx((0, 1, 0), abs=1e-4)

    # Two proteins, two waters: one's tick is not the other's.
    _show(sirt3, water=False)
    assert _labels(sirt3) == ["Ligands"]
    assert _drawn_ids([_row(copy_id, "Water").object_name]) == _file_res_ids(WATER_NAMES)


@pytest.mark.integration
def test_water_follows_the_protein_when_it_moves(sirt3):
    _show(sirt3, water=True)
    name = _row(sirt3, "Water").object_name
    _ids, before = _drawn([name])
    H.sm().molecules[sirt3].object.location.x += 3.0
    _ids, after = _drawn([name])
    np.testing.assert_allclose(after - before, np.tile((3.0, 0, 0), (len(after), 1)), atol=1e-4)


@pytest.mark.integration
def test_deleting_the_protein_takes_its_water_along(sirt3):
    _show(sirt3, water=True)
    name = _row(sirt3, "Water").object_name
    mesh = bpy.data.objects[name].data.name
    assert bpy.ops.molecule.delete(molecule_id=sirt3) == {"FINISHED"}
    assert bpy.data.objects.get(name) is None
    assert bpy.data.meshes.get(mesh) is None, "the water's mesh was left behind"


@pytest.mark.integration
def test_the_pencil_lists_only_what_the_structure_has(scene):
    """1UBQ's HETATM records are all HOH, so only Water is offered."""
    from proteinblender.core import hetero_groups
    mid = H.import_local("1ubq.pdb", "1ubq")
    offered = hetero_groups.counts(H.sm().molecules[mid])
    assert {hetero_groups.KINDS[kind][1]: n for kind, n in offered.items()} == {"Water": 58}


def _water_width(name):
    """Mean width of a drawn water's sphere."""
    ids, points = _drawn([name])
    return float(np.mean([np.ptp(points[ids == res, 0]) for res in np.unique(ids)]))


def _water_color(name):
    """The colors Blender draws the waters in, one row per vertex or corner."""
    bpy.context.view_layer.update()
    for instance in bpy.context.evaluated_depsgraph_get().object_instances:
        owner = (instance.parent.original if instance.is_instance
                 else instance.object.original)
        attr = (instance.object.data.attributes.get("Color")
                if owner.name == name and instance.object.type == "MESH" else None)
        if attr is not None and len(attr.data):
            values = np.zeros(len(attr.data) * 4, dtype=np.float32)
            attr.data.foreach_get("color", values)
            return values.reshape(-1, 4)
    raise AssertionError(f"{name} draws no colored geometry")


def _edit_water(mid, **fields):
    return bpy.ops.proteinblender.edit_hetero_group(
        'EXEC_DEFAULT', item_id=_row(mid, "Water").item_id, **fields)


def _key_water(mid, frame, **channels):
    row = _row(mid, "Water")
    return bpy.ops.proteinblender.create_keyframe(
        'EXEC_DEFAULT', frame_number=frame, hetero_items=[{
            "item_id": row.item_id, "name": row.name, "object_name": row.object_name,
            "use_group": True,
            **{f"keyframe_{c}": channels.get(c, False)
               for c in ("visibility", "color", "size")}}])


@pytest.mark.integration
@pytest.mark.parametrize("style", ["ball_and_stick", "sticks", "spheres"])
def test_water_can_be_drawn_in_each_style(sirt3, style):
    _show(sirt3, water=True)
    assert _edit_water(sirt3, vs_style=style) == {"FINISHED"}
    assert _drawn_ids([_row(sirt3, "Water").object_name]) == _file_res_ids(WATER_NAMES)


@pytest.mark.integration
def test_water_visibility_color_and_size_can_be_keyframed(sirt3):
    scene = bpy.context.scene
    _show(sirt3, water=True)
    name = _row(sirt3, "Water").object_name
    scene.frame_set(1)
    _edit_water(sirt3, vs_color=(0, 1, 0, 1), vs_by_element=False)
    base = _water_width(name)
    assert _key_water(sirt3, 1, visibility=True, color=True, size=True) == {"FINISHED"}
    scene.frame_set(21)
    _edit_water(sirt3, vs_color=(0, 0, 1, 1), vs_size=2.0)
    assert _key_water(sirt3, 21, visibility=True, color=True, size=True) == {"FINISHED"}
    scene.frame_set(31)
    bpy.ops.proteinblender.toggle_visibility(item_id=_row(sirt3, "Water").item_id)
    assert _key_water(sirt3, 31, visibility=True) == {"FINISHED"}

    for frame, color, size in ((1, (0, 1, 0), 1.0), (11, (0, 0.5, 0.5), 1.5), (21, (0, 0, 1), 2.0)):
        scene.frame_set(frame)
        assert _water_width(name) == pytest.approx(size * base, rel=0.02), frame
        np.testing.assert_allclose(_water_color(name)[:, :3].mean(axis=0), color, atol=0.02)
    scene.frame_set(31)
    assert _drawn_ids([name]) == set()


def _placed(name):
    """World x/y/z centers of every copy of the object Blender draws."""
    bpy.context.view_layer.update()
    centers = []
    for instance in bpy.context.evaluated_depsgraph_get().object_instances:
        owner = (instance.parent.original if instance.is_instance
                 else instance.object.original)
        if owner.name != name or instance.object.type not in ("MESH", "POINTCLOUD"):
            continue
        attr = instance.object.data.attributes.get("position")
        if attr is None or not len(attr.data):
            continue
        co = np.zeros(len(attr.data) * 3, dtype=np.float32)
        attr.data.foreach_get("vector", co)
        matrix = np.array(instance.matrix_world)
        centers.append(co.reshape(-1, 3).mean(axis=0) @ matrix[:3, :3].T + matrix[:3, 3])
    return np.array(sorted(map(tuple, np.round(centers, 4))))


@pytest.mark.integration
@pytest.mark.parametrize("label, kind", [("Ions", "ions"), ("Water", "water")])
def test_a_group_ticked_after_the_assembly_stands_on_every_copy(scene, label, kind):
    """4INS assembly 3 is three placements. Ticked before or after it is built,
    and with the protein moved in between, a group stands in the same places."""
    from proteinblender.core import assembly
    found = []
    for ticked_first in (True, False):
        H.reset_scene()
        mid = H.import_local("4ins.pdb", "4ins")
        molecule = H.sm().molecules[mid]
        if ticked_first:
            _show(mid, **{kind: True})
        molecule.object.location = (2.0, -1.0, 0.5)
        assert assembly.build_assembly(molecule, "3")
        if not ticked_first:
            _show(mid, **{kind: True})
        found.append(_placed(_row(mid, label).object_name))
    assert len(found[0]) == 3
    np.testing.assert_allclose(found[1], found[0], atol=1e-3)


def _drawn_centers(name):
    """{residue id: world center} of what an object draws, one copy of it."""
    ids, points = _drawn([name])
    return {int(r): points[ids == r].mean(axis=0) for r in np.unique(ids)}


@pytest.mark.integration
@pytest.mark.parametrize("dry_chain", ["", "A"])
@pytest.mark.parametrize("assembly_id, chains", [("1", "AB"), ("2", "CD")])
def test_part_of_a_protein_draws_only_its_own_waters(
        scene, tmp_path, assembly_id, chains, dry_chain):
    """4INS REMARK 350: biomolecule 1 is chains A and B, 2 is chains C and D.
    Its waters are numbered per chain, so each is told apart by its place.
    With chain A's waters left out of the file, the waters' chains and the
    protein's no longer count up alike."""
    from proteinblender.core import assembly
    path = tmp_path / "4ins.pdb"
    with open(H.data_path("4ins.pdb")) as handle:
        lines = [line for line in handle
                 if not (line.startswith("HETATM") and line[17:20] == "HOH"
                         and line[21] == dry_chain)]
    path.write_text("".join(lines))
    mid = H.import_local(str(path), "4ins")
    _show(mid, water=True)
    name = _row(mid, "Water").object_name
    expected, every = set(), set()
    for line in lines:
        if line.startswith("HETATM") and line[17:20] == "HOH":
            xyz = tuple(float(line[a:b]) for a, b in ((30, 38), (38, 46), (46, 54)))
            every.add(xyz)
            if line[21] in chains and line[16] in " A":
                expected.add(xyz)
    assert expected and len(expected) < len(every)

    def drawn():
        ids, points = _drawn([name])
        # One sphere per water: split the vertices into equal runs.
        size = len(points) // round(len(points) / _verts_per_water(name))
        return points.reshape(-1, size, 3).mean(axis=1)

    whole = drawn()
    assert assembly.build_assembly(H.sm().molecules[mid], assembly_id)
    part = drawn()
    offset = whole.mean(axis=0) - np.mean(
        sorted(every), axis=0) * ANGSTROM
    assert len(part) == len(expected), (len(part), len(expected), len(whole))
    wanted = np.array(sorted(expected)) * ANGSTROM + offset
    gaps = np.linalg.norm(part[:, None] - wanted[None], axis=2).min(axis=1)
    assert gaps.max() < 0.02, f"a water of another chain is drawn ({gaps.max():.2f})"


@pytest.mark.integration
def test_part_of_an_mmcif_draws_only_its_own_waters(scene):
    """1STM's _pdbx_struct_assembly_gen, by eye: assembly 2 is chains A and F,
    once, and F is the water the authors put in chain A."""
    from proteinblender.core import assembly
    waters = {}
    with gzip.open(H.data_path("1stm.cif.gz"), "rt") as handle:
        for line in handle:
            f = line.split()
            if line.startswith("HETATM") and f[5] == "HOH":
                waters.setdefault(f[6], []).append(tuple(float(v) for v in f[10:13]))
    assert sorted(waters) == list("FGHIJ") and len(waters["F"]) == 66

    mid = H.import_local("1stm.cif.gz", "1stm")
    _show(mid, water=True)
    name = _row(mid, "Water").object_name

    def drawn():
        _ids, points = _drawn([name])
        return points.reshape(-1, _verts_per_water(name), 3).mean(axis=1)

    whole = drawn()
    every = np.array([xyz for chain in waters.values() for xyz in chain])
    assert len(whole) == len(every) == 328
    offset = whole.mean(axis=0) - every.mean(axis=0) * ANGSTROM
    assert assembly.build_assembly(H.sm().molecules[mid], "2")
    part = drawn()
    assert len(part) == 66
    wanted = np.array(waters["F"]) * ANGSTROM + offset
    gaps = np.linalg.norm(part[:, None] - wanted[None], axis=2).min(axis=1)
    assert gaps.max() < 0.02


def _verts_per_water(name):
    """Vertices Blender draws per water: every water is the same sphere."""
    ids, _points = _drawn([name])
    counts = [int((ids == r).sum()) for r in np.unique(ids)]
    return int(np.gcd.reduce(counts))


#: Vertices of one drawn water: a twice-subdivided icosahedron has 162.
SPHERE = 162


def _every_water_place(mesh_names):
    """World centers of every water drawn from these meshes, copies included."""
    bpy.context.view_layer.update()
    found = []
    for instance in bpy.context.evaluated_depsgraph_get().object_instances:
        owner = (instance.parent.original if instance.is_instance
                 else instance.object.original)
        if getattr(owner.data, "name", None) not in mesh_names:
            continue
        if instance.object.type != "MESH":
            continue
        attr = instance.object.data.attributes.get("position")
        if attr is None or not len(attr.data):
            continue
        co = np.zeros(len(attr.data) * 3, dtype=np.float32)
        attr.data.foreach_get("vector", co)
        matrix = np.array(instance.matrix_world)
        world = co.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]
        assert len(world) % SPHERE == 0, len(world)
        found.append(world.reshape(-1, SPHERE, 3).mean(axis=1))
    return np.concatenate(found) if found else np.zeros((0, 3))


@pytest.mark.integration
@pytest.mark.parametrize("ticked_first, eye_closed", [
    (True, False), (False, False), (False, True)])
def test_waters_realized_inside_a_protein_follow_its_tick(scene, ticked_first, eye_closed):
    """1STM assembly 4 draws chain A three times and the rest once, so Realize
    makes plain copies of the waters. They have no row: the protein's own
    checkbox is what shows and hides them, ticked before or after realizing,
    and whether or not the row's eye was closed when it was unticked."""
    mid = H.import_local("1stm.cif.gz", "1stm")
    molecule = H.sm().molecules[mid]
    _show(mid, water=True)
    name = _row(mid, "Water").object_name
    mesh = {bpy.data.objects[name].data.name}
    assert bpy.ops.molecule.symmetry_dialog(
        target_id=mid, source="BIOLOGICAL", assembly_id="4") == {"FINISHED"}
    before = _every_water_place(mesh)
    # asym_id_list by eye: F three times, G, H, I and J once each.
    assert len(before) == 3 * 66 + 66 + 66 + 66 + 64
    if eye_closed:
        assert bpy.ops.proteinblender.toggle_visibility(
            item_id=_row(mid, "Water").item_id) == {"FINISHED"}
    if not ticked_first:
        _show(mid, water=False)
        assert len(_every_water_place(mesh)) == 0

    assert bpy.ops.molecule.realize_copies('EXEC_DEFAULT', molecule_id=mid) == {"FINISHED"}
    # Moved as a whole between realizing and ticking, they are ticked in place.
    molecule.object.location = np.add(molecule.object.location, (2.0, -1.0, 0.5))
    if not ticked_first:
        assert len(_every_water_place(mesh)) == 0
        assert not [o for o in bpy.data.objects if "Water_copy" in o.name], (
            "copies of unticked waters were left in the scene")
        _show(mid, water=True)
    after = _every_water_place(mesh) - (2.0, -1.0, 0.5)
    assert len(after) == len(before)
    gaps = np.linalg.norm(before[:, None] - after[None], axis=2).min(axis=1)
    assert gaps.max() < 0.02, f"a realized water moved {gaps.max():.2f}"

    _show(mid, water=False)
    assert len(_every_water_place(mesh)) == 0
    _show(mid, water=True)
    assert len(_every_water_place(mesh)) == len(before)


# ---------------------------------------------------------------------------
# Color: what is drawn is what the PB Outliner's swatch shows
# ---------------------------------------------------------------------------

def _drawn_colors(name):
    """The distinct colors Blender draws an object in, whatever its style."""
    bpy.context.view_layer.update()
    found = []
    for instance in bpy.context.evaluated_depsgraph_get().object_instances:
        owner = (instance.parent.original if instance.is_instance
                 else instance.object.original)
        if owner.name != name or instance.object.type not in ("MESH", "POINTCLOUD"):
            continue
        attr = instance.object.data.attributes.get("Color")
        if attr is None or not len(attr.data):
            continue
        values = np.zeros(len(attr.data) * 4, dtype=np.float32)
        attr.data.foreach_get("color", values)
        found.append(values.reshape(-1, 4)[:, :3])
    assert found, f"{name} draws nothing with a color"
    return np.unique(np.round(np.concatenate(found), 3), axis=0)


def _assert_drawn_in(name, color):
    drawn = _drawn_colors(name)
    np.testing.assert_allclose(
        drawn, np.tile(np.array(color)[:3], (len(drawn), 1)), atol=0.01,
        err_msg=f"{name} is not drawn in {tuple(color)[:3]}")


@pytest.mark.integration
@pytest.mark.parametrize("label, kind", [("Water", "water"), ("Ions", "ions")])
@pytest.mark.parametrize("style", ["surface", "spheres", "sticks", "ball_and_stick", "cartoon"])
def test_the_swatch_is_the_color_drawn(scene, style, label, kind):
    """Water and 4BV3's ions have no carbon, the only element a by-element swatch
    colors, so their swatch showed a color nothing was drawn in, and a pick in it
    changed nothing."""
    mid = H.import_local(FIXTURE, "4bv3", style=style)
    _show(mid, **{kind: True})
    name = _row(mid, label).object_name
    _assert_drawn_in(name, _row(mid, label).row_color)

    _row(mid, label).row_color = (1.0, 0.0, 0.0, 1.0)
    _assert_drawn_in(name, (1.0, 0.0, 0.0))
    np.testing.assert_allclose(_row(mid, label).row_color[:3], (1.0, 0.0, 0.0), atol=0.01)
    _row(mid, label).row_color = (0.0, 0.25, 1.0, 1.0)
    _assert_drawn_in(name, (0.0, 0.25, 1.0))


@pytest.mark.integration
@pytest.mark.parametrize("label, kind", [("Water", "water"), ("Ions", "ions")])
def test_the_pencil_color_is_the_color_drawn(sirt3, label, kind):
    """The pencil's own color field, with nothing else chosen."""
    _show(sirt3, **{kind: True})
    row = _row(sirt3, label)
    name = row.object_name
    assert bpy.ops.proteinblender.edit_hetero_group(
        'EXEC_DEFAULT', item_id=row.item_id, vs_color=(1.0, 0.5, 0.0, 1.0)) == {"FINISHED"}
    _assert_drawn_in(name, (1.0, 0.5, 0.0))
    np.testing.assert_allclose(_row(sirt3, label).row_color[:3], (1.0, 0.5, 0.0), atol=0.01)


@pytest.mark.integration
def test_ions_can_still_be_colored_by_element(sirt3):
    """4BV3's ions are Zn, Na, Cl and a nitrate: ticked, more than one color;
    and a swatch pick after that still colors what is drawn."""
    _show(sirt3, ions=True)
    row = _row(sirt3, "Ions")
    name = row.object_name
    assert bpy.ops.proteinblender.edit_hetero_group(
        'EXEC_DEFAULT', item_id=row.item_id, vs_by_element=True) == {"FINISHED"}
    assert len(_drawn_colors(name)) > 1
    _row(sirt3, "Ions").row_color = (0.0, 1.0, 0.0, 1.0)
    _assert_drawn_in(name, (0.0, 1.0, 0.0))


@pytest.mark.integration
def test_a_ligand_swatch_still_colors_only_its_carbons(sirt3):
    names = _names(sirt3, "Ligands")
    before = {tuple(c) for name in names for c in _drawn_colors(name)}
    for row in _rows(sirt3):
        row.row_color = (1.0, 0.0, 1.0, 1.0)
    after = {tuple(c) for name in names for c in _drawn_colors(name)}
    assert (1.0, 0.0, 1.0) in after
    # 4BV3's ligands also hold N, O and P (NAD) and Cl (OCZ).
    assert len(before & after) >= 3, (before, after)


@pytest.mark.integration
@pytest.mark.parametrize("label, kind", [("Water", "water"), ("Ions", "ions")])
def test_a_picked_color_survives_unticking_and_duplicating(sirt3, label, kind):
    _show(sirt3, **{kind: True})
    _row(sirt3, label).row_color = (1.0, 1.0, 0.0, 1.0)
    _show(sirt3, **{kind: False})
    _show(sirt3, **{kind: True})
    _assert_drawn_in(_row(sirt3, label).object_name, (1.0, 1.0, 0.0))
    others = set(H.sm().molecules)
    assert bpy.ops.molecule.duplicate_protein(
        'EXEC_DEFAULT', molecule_id=sirt3) == {"FINISHED"}
    copy, = set(H.sm().molecules) - others
    _assert_drawn_in(_row(copy, label).object_name, (1.0, 1.0, 0.0))
    np.testing.assert_allclose(_row(copy, label).row_color[:3], (1.0, 1.0, 0.0), atol=0.01)
