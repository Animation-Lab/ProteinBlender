"""The color swatches on the Protein Outliner's rows.

Every protein, chain and domain row carries a ``row_color`` swatch: it shows
the color the item currently renders with, and editing it recolors the item
on the spot. These tests pin both directions of that binding.

Ground truth is kept independent of the code under test (see CLAUDE.md): the
color an object "renders with" is read straight off its geometry-node graph -
whichever node feeds the Set Color group's Color input - never through the
addon's own ``get_object_color`` / ``seed_from_objects`` helpers, which are
exactly the code the swatches go through.
"""

import json

import bpy
import pytest

import helpers as H

from proteinblender.core import domain_layout


# --------------------------------------------------------------------------
# Independent color read
# --------------------------------------------------------------------------

def _rendered_rgb(obj):
    """The RGB an object's node graph feeds into Set Color.

    Handles both wirings: the import path drives it from the "Color Common"
    group (RGBA "Carbon" socket), a recolor relinks it to a "Custom Combine
    Color" node (three float channels). Read raw, not via the addon helpers.
    """
    tree = next(m.node_group for m in obj.modifiers
                if m.type == 'NODES' and m.node_group)
    set_color = tree.nodes["Set Color"]
    color_input = next(s for s in set_color.inputs if "Color" in s.name)
    driver = next(l.from_node for l in tree.links if l.to_socket == color_input)
    if driver.name == "Custom Combine Color":
        return tuple(driver.inputs[c].default_value
                     for c in ("Red", "Green", "Blue"))
    return tuple(driver.inputs["Carbon"].default_value)[:3]


def _build_outliner():
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)


def _rows(item_type, parent_id=None):
    return [it for it in bpy.context.scene.outliner_items
            if it.item_type == item_type
            and (parent_id is None or it.parent_id == parent_id)
            and "_ref_" not in it.item_id]


def _chain_objects(mol, chain_row):
    from proteinblender.utils.chain_utils import get_chain_objects
    return get_chain_objects(mol, chain_row)


def _split_first_chain(mid, pieces=2):
    """Split a chain via the splitter's scripted path; returns the chain row id."""
    row = _rows("CHAIN", parent_id=mid)[0]
    row_id = row.item_id
    mol = H.sm().molecules[mid]
    low, high = domain_layout.chain_residue_range(mol, row.chain_id)
    spans = domain_layout.even_split(low, high, pieces)
    payload = json.dumps([{"name": f"Piece {i}", "start": a, "end": b,
                           "domain_id": ""}
                          for i, (a, b) in enumerate(spans, start=1)])
    assert bpy.ops.proteinblender.edit_chain_domains(
        'EXEC_DEFAULT', item_id=row_id, layout_json=payload) == {'FINISHED'}
    _build_outliner()
    return row_id


@pytest.mark.integration
@pytest.mark.parametrize('rebuild', [False, True])
def test_domain_swatch_can_supply_a_second_pose_color(scene, monkeypatch, rebuild):
    """The domain picker must still reach the visible colors after a timed change."""
    from proteinblender.panels import pose_library_panel
    monkeypatch.setattr(pose_library_panel, 'capture_pose_preview', lambda *args: False)
    mid = H.import_local("1ubq.pdb", "colors")
    _build_outliner()
    chain_id = _split_first_chain(mid)
    for it in scene.outliner_items:
        it.is_selected = it.item_id == chain_id
    assert bpy.ops.proteinblender.create_puppet(puppet_name="Chain") == {'FINISHED'}
    pid = next(it.item_id for it in _rows("PUPPET") if it.name == "Chain")
    assert bpy.ops.proteinblender.create_pose(pose_name="Folded", puppet_ids=pid) == {'FINISHED'}
    pose = scene.pose_library[0]
    assert bpy.ops.proteinblender.save_pose_color(
        pose_index=0, label="Inactive", use_shared_color=True, shared_color=(0, 0, 1, 1)) == {'FINISHED'}
    members = pose.color_variants[0].members
    assert len(members) == 2 and all(tuple(m.color) == (0, 0, 1, 1) for m in members)
    scene.frame_set(1)
    assert bpy.ops.proteinblender.keyframe_pose_color(
        pose_index=0, color_transition="GRADUAL", color_frames=6) == {'FINISHED'}
    scene.frame_set(8)
    if rebuild:
        H.scene_manager_module().sync_molecule_list_after_undo()
    domain = _rows('DOMAIN', parent_id=chain_id)[0]
    slot = next(t.slot_id for t in pose.transforms if t.object_name == domain.object_name)
    domain.row_color = (0, 1, 0, 1)
    assert bpy.ops.proteinblender.save_pose_color(pose_index=0, label="Active") == {'FINISHED'}
    saved = {m.slot_id: tuple(m.color) for m in pose.color_variants[-1].members}
    assert saved[slot] == pytest.approx((0, 1, 0, 1))
    assert next(c for key, c in saved.items() if key != slot) == pytest.approx((0, 0, 1, 1))


# --------------------------------------------------------------------------
# Seeding: the swatch shows what the item looks like
# --------------------------------------------------------------------------

@pytest.mark.integration
def test_chain_swatches_seed_from_what_each_chain_renders_with(scene):
    """Each chain row's swatch matches its own objects' node-graph color."""
    mid = H.import_local("4hhb.pdb", "4hhb")
    _build_outliner()
    mol = H.sm().molecules[mid]

    chain_rows = _rows("CHAIN", parent_id=mid)
    assert len(chain_rows) >= 2

    seeded = 0
    for row in chain_rows:
        objects = _chain_objects(mol, row)
        if not objects:
            continue
        expected = _rendered_rgb(objects[0])
        assert tuple(row.row_color)[:3] == pytest.approx(expected, abs=1e-3), (
            f"chain {row.name}'s swatch does not show the chain's color")
        seeded += 1
    assert seeded >= 2, "no chain swatch was actually checked"


@pytest.mark.integration
def test_protein_swatch_shows_its_actual_chain_colors(scene):
    """Mixed is a palette of the colors reaching geometry, distinct from grey."""
    mid = H.import_local("4hhb.pdb", "4hhb")
    _build_outliner()
    mol = H.sm().molecules[mid]

    colors = {_rendered_rgb(d.object) for d in mol.domains.values() if d.object}
    assert len(colors) > 1, (
        "the fixture painted every chain alike, so 'mixed' cannot be observed")

    protein_row = next(it for it in bpy.context.scene.outliner_items
                       if it.item_type == "PROTEIN" and it.item_id == mid)
    palette = json.loads(protein_row.row_palette_json)
    assert len(palette) == len(colors)
    for expected in colors:
        assert any(tuple(color[:3]) == pytest.approx(expected, abs=1e-4)
                   for color in palette)
    assert protein_row.row_domain_count == len(mol.domains)


# --------------------------------------------------------------------------
# Applying: editing a swatch recolors the item
# --------------------------------------------------------------------------

@pytest.mark.integration
def test_editing_a_chain_swatch_recolors_every_object_of_the_chain(scene):
    mid = H.import_local("4hhb.pdb", "4hhb")
    _build_outliner()
    mol = H.sm().molecules[mid]

    chain_rows = _rows("CHAIN", parent_id=mid)
    target, other = chain_rows[0], chain_rows[1]
    other_before = _rendered_rgb(_chain_objects(mol, other)[0])

    picked = (0.9, 0.15, 0.1, 1.0)
    target.row_color = picked

    for obj in _chain_objects(mol, target):
        assert _rendered_rgb(obj) == pytest.approx(picked[:3], abs=1e-4), (
            f"{obj.name} did not take the color picked on its chain row")
    assert _rendered_rgb(_chain_objects(mol, other)[0]) == pytest.approx(
        other_before, abs=1e-4), (
        "recoloring one chain repainted a different chain")
    # The swatch keeps showing what was picked (the re-seed agrees with it).
    target = next(it for it in bpy.context.scene.outliner_items
                  if it.item_id == target.item_id)
    assert tuple(target.row_color)[:3] == pytest.approx(picked[:3], abs=1e-3)


@pytest.mark.integration
def test_editing_the_protein_swatch_recolors_the_whole_protein(scene):
    """A pick on a mixed protein row resolves the mix to a solid swatch."""

    mid = H.import_local("4hhb.pdb", "4hhb")
    _build_outliner()
    mol = H.sm().molecules[mid]

    protein_row = next(it for it in bpy.context.scene.outliner_items
                       if it.item_type == "PROTEIN" and it.item_id == mid)
    assert len(json.loads(protein_row.row_palette_json)) > 1

    picked = (0.1, 0.3, 0.85, 1.0)
    protein_row.row_color = picked

    for domain in mol.domains.values():
        if domain.object:
            assert _rendered_rgb(domain.object) == pytest.approx(
                picked[:3], abs=1e-4), (
                f"{domain.name} did not take the protein-wide color")

    protein_row = next(it for it in bpy.context.scene.outliner_items
                       if it.item_type == "PROTEIN" and it.item_id == mid)
    assert tuple(protein_row.row_color)[:3] == pytest.approx(
        picked[:3], abs=1e-3), (
        "after resolving the mix the swatch should show the picked color, "
        "not the grey placeholder")
    assert len(json.loads(protein_row.row_palette_json)) == 1


@pytest.mark.integration
def test_split_chain_palette_tracks_recolor_rebuild_and_solid_grey(scene):
    from proteinblender.core.outliner_colors import palette_description

    mid = H.import_local("1ubq.pdb", "palette")
    _build_outliner()
    chain_id = _split_first_chain(mid, pieces=6)
    colors = [(1, 0, 0, 1), (0, 1, 0, 1), (0, 0, 1, 1),
              (1, 1, 0, 1), (1, 0, 1, 1), (0, 1, 1, 1)]
    for row, color in zip(_rows("DOMAIN", parent_id=chain_id), colors):
        row.row_color = color
    _build_outliner()
    for row in (*_rows("PROTEIN"), *_rows("CHAIN", parent_id=mid)):
        assert json.loads(row.row_palette_json) == [list(c) for c in colors]
        assert row.row_domain_count == 6
        assert "6 domains" in palette_description(row)
        assert "Showing 4 of 6 colors" in palette_description(row)
        for band, color in enumerate(colors[:4]):
            assert tuple(getattr(row, f'palette_color_{band}')) == pytest.approx(color)

    # A true grey shared color must remain a single swatch, never "mixed".
    chain = next(row for row in _rows("CHAIN") if row.item_id == chain_id)
    chain.row_color = (0.5, 0.5, 0.5, 1)
    for row in (*_rows("PROTEIN"), *_rows("CHAIN", parent_id=mid)):
        assert json.loads(row.row_palette_json) == [[0.5, 0.5, 0.5, 1]]
    for domain in H.sm().molecules[mid].domains.values():
        assert _rendered_rgb(domain.object) == pytest.approx((0.5, 0.5, 0.5))


@pytest.mark.integration
@pytest.mark.parametrize('item_type', ['PROTEIN', 'CHAIN'])
def test_shared_color_picker_applies_only_to_its_row(scene, item_type):
    mid = H.import_local('4hhb.pdb', 'shared_color')
    _build_outliner()
    mol = H.sm().molecules[mid]
    row = _rows(item_type)[0]
    item_id = row.item_id
    objects = ([d.object for d in mol.domains.values()] if item_type == 'PROTEIN'
               else _chain_objects(mol, row))
    targets = {obj.name for obj in objects}
    before = {d.object.name: _rendered_rgb(d.object) for d in mol.domains.values()}
    picked = (0.2, 0.7, 0.1, 1)
    assert bpy.ops.proteinblender.outliner_color_picker(
        item_id=item_id, item_type=item_type, color=picked) == {'FINISHED'}
    for domain in mol.domains.values():
        obj = domain.object
        expected = picked[:3] if obj.name in targets else before[obj.name]
        assert _rendered_rgb(obj) == pytest.approx(expected, abs=1e-4)


@pytest.mark.integration
def test_editing_a_domain_swatch_recolors_only_that_domain(scene):
    mid = H.import_local("1ubq.pdb", "1ubq")
    _build_outliner()
    chain_row_id = _split_first_chain(mid, pieces=2)
    mol = H.sm().molecules[mid]

    domain_rows = _rows("DOMAIN", parent_id=chain_row_id)
    assert len(domain_rows) == 2
    target, sibling = domain_rows
    sibling_obj = bpy.data.objects[sibling.object_name]
    sibling_before = _rendered_rgb(sibling_obj)

    picked = (0.2, 0.8, 0.3, 1.0)
    target.row_color = picked

    assert _rendered_rgb(bpy.data.objects[target.object_name]) == pytest.approx(
        picked[:3], abs=1e-4), "the domain did not take its picked color"
    assert _rendered_rgb(sibling_obj) == pytest.approx(sibling_before,
                                                       abs=1e-4), (
        "recoloring one domain repainted its sibling")


@pytest.mark.integration
@pytest.mark.parametrize('count', [2, 3, 4, 6])
def test_each_native_palette_band_edits_shared_color(scene, count):
    mid = H.import_local('1ubq.pdb', 'palette bands')
    cid = _split_first_chain(mid, pieces=count)
    colors = [(1, 0, 0, 1), (0, 1, 0, 1), (0, 0, 1, 1),
              (1, 1, 0, 1), (1, 0, 1, 1), (0, 1, 1, 1)]
    for row, color in zip(_rows('DOMAIN', parent_id=cid), colors):
        row.row_color = color
    row = next(r for r in _rows('CHAIN') if r.item_id == cid)
    assert len(json.loads(row.row_palette_json)) == count
    setattr(row, f'palette_color_{min(count, 4)-1}', (0.2, 0.4, 0.6, 1))
    for domain in H.sm().molecules[mid].domains.values():
        assert _rendered_rgb(domain.object) == pytest.approx((0.2, 0.4, 0.6))
