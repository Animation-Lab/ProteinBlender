"""Membrane holes: opening one where the membrane is, and living on its surface.

Everything is measured off the lipids the depsgraph actually draws, against
geometry written down here: a 20 nm vesicle is a shell of radius 1.0 (the scene
is ten nanometers to the unit) with its two leaflets a fixed distance either
side, so where a lipid may stand and which way it must face follow from the
sphere, not from the node tree being tested. A deformed membrane is checked
against the test's own copy of its mesh, put through the same lattice.
"""

import math

import bpy
import numpy as np
import pytest
from mathutils import Vector
from mathutils.bvhtree import BVHTree

import helpers as H

from proteinblender.membrane_builder import membrane_geometry as mg

#: A 20 nm vesicle: small enough that a hole can be as big as it is.
RADIUS_NM = 10.0
RADIUS = 1.0
CURVED = ('SPHERE', 'HEMISPHERE')


def build(shape='SPHERE', **overrides):
    settings = dict(radius=RADIUS_NM, width=20.0, height=20.0, animate_bob=False)
    settings.update(overrides)
    names = H.build_membrane(shape=shape, **settings)
    return next(bpy.data.objects[n] for n in names
                if bpy.data.objects[n].get('pb_is_membrane', False))


def add_hole(root):
    before = {o.name for o in root.children}
    H.select_only(root)
    assert bpy.ops.proteinblender.membrane_add_hole() == {'FINISHED'}
    return next(o for o in root.children
                if o.name not in before and o.get('pb_is_membrane_hole', False))


def lipid_matrices(root):
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    owner = root.evaluated_get(dg)
    return [np.array(i.matrix_world) for i in dg.object_instances
            if i.is_instance and i.parent == owner]


def lipids(root):
    return np.array([m[:3, 3] for m in lipid_matrices(root)])


def shown_at(obj):
    """Where the object stands on screen, constraints included."""
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    return np.array(obj.evaluated_get(dg).matrix_world.translation)


def radii(points):
    return np.linalg.norm(points, axis=1)


def set_radius(hole, r):
    hole.scale = (r, r, r)


def deform(root, amount=0.5):
    """Push the lattice about: lift the middle and pull one side out."""
    lattice = next(c for c in root.children if c.type == 'LATTICE')
    for p in lattice.data.points:
        x, y, z = p.co
        lift = amount * max(0.0, 1.0 - 2.0 * math.hypot(x, y))
        p.co_deform = (x * 1.2, y, z + lift)
    return lattice


def surface_of(root):
    """The membrane's deformed surface, rebuilt from its mesh and lattice only.

    A BVH of a throwaway object carrying the same two datablocks, so nothing
    the product made is asked where the surface is.
    """
    mesh = root.data.copy()
    probe = bpy.data.objects.new('probe', mesh)
    bpy.context.scene.collection.objects.link(probe)
    probe.modifiers.new('L', 'LATTICE').object = next(
        c for c in root.children if c.type == 'LATTICE')
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    evaluated = probe.evaluated_get(dg).to_mesh()
    tree = BVHTree.FromPolygons([tuple(v.co) for v in evaluated.vertices],
                                [tuple(p.vertices) for p in evaluated.polygons])
    bpy.data.objects.remove(probe)
    return tree


def off_surface(tree, points):
    return np.array([tree.find_nearest(Vector(p))[3] for p in points])


# --------------------------------------------------------------------------
# Where a new hole opens
# --------------------------------------------------------------------------

@pytest.mark.integration
@pytest.mark.parametrize('shape', ('FLAT', *CURVED))
def test_a_new_hole_opens_in_the_membrane(scene, shape):
    """Add Hole, and there is a hole: bare membrane around the controller.

    A vesicle's first hole used to land at the vesicle's center, a full radius
    from the shell, where its default size touched no lipid at all.
    """
    root = build(shape)
    whole = lipids(root)
    hole = add_hole(root)
    center = shown_at(hole)
    # Half the bilayer is 2.5 nm, so a lipid head over the hole's center is
    # within 0.25 of it: this patch is lipid, or it is the hole.
    before = np.linalg.norm(whole - center, axis=1)
    after = np.linalg.norm(lipids(root) - center, axis=1)
    assert (before < 0.3).sum() > 5, (
        'the new hole is not where the membrane is', tuple(center), before.min())
    assert (after < 0.3).sum() == 0, (
        'lipids still cover the new hole', int((after < 0.3).sum()))
    # It opens in the surface, not in all of it: the lipids farther off are hardly
    # stirred: by less than it is from one lipid to the next.
    moved = np.linalg.norm(lipids(root) - whole, axis=1) > 0.06
    assert 0 < moved.mean() < 0.5, moved.mean()


@pytest.mark.integration
@pytest.mark.parametrize('shape', CURVED)
def test_a_new_hole_sits_on_the_shell(scene, shape):
    root = build(shape)
    hole = add_hole(root)
    assert np.linalg.norm(shown_at(hole)) == pytest.approx(RADIUS, abs=0.01)
    if shape == 'HEMISPHERE':
        assert shown_at(hole)[2] <= 0.01, 'the bowl has no upper half to open'


@pytest.mark.integration
@pytest.mark.parametrize('shape', ('FLAT', *CURVED))
def test_new_holes_do_not_land_on_each_other(scene, shape):
    root = build(shape, radius=20.0, width=40.0, height=40.0)
    holes = [add_hole(root) for _ in range(4)]
    places = [shown_at(h) for h in holes]
    reach = [h.scale.x for h in holes]
    for i in range(4):
        for j in range(i):
            gap = np.linalg.norm(places[i] - places[j])
            assert gap > reach[i] + reach[j] - 1e-3, (i, j, gap)


@pytest.mark.integration
def test_a_new_hole_opens_in_a_deformed_membrane(scene):
    root = build('FLAT')
    deform(root)
    hole = add_hole(root)
    surface = surface_of(root)
    assert off_surface(surface, [shown_at(hole)])[0] < 0.01


# --------------------------------------------------------------------------
# What a hole may do to the lipids
# --------------------------------------------------------------------------

@pytest.mark.integration
@pytest.mark.parametrize('place', ('shell', 'center', 'off center'))
@pytest.mark.parametrize('radius', (0.39, 0.6, 0.9, 1.05, 1.3, 2.0))
def test_no_hole_throws_lipids_off_the_vesicle(scene, place, radius):
    """However big the hole and wherever it is, the lipids stay in the bilayer.

    A hole reaching past the vesicle's center has no direction to push in, and
    used to push in whatever direction rounding gave it; one on the shell
    pushed in a straight line, which leaves a sphere.
    """
    root = build('SPHERE')
    whole = radii(lipids(root))
    hole = add_hole(root)
    if hasattr(hole, 'pb_hole_stick'):      # the push is under test, not this
        hole.pb_hole_stick = False
    hole.location = {'shell': (0.0, 0.0, RADIUS), 'center': (0.0, 0.0, 0.0),
                     'off center': (0.1, 0.1, 0.0)}[place]
    set_radius(hole, radius)
    spread = radii(lipids(root))
    assert len(spread) == len(whole), 'a hole moves lipids, it does not remove them'
    assert spread.max() < whole.max() + 0.02, (
        'lipids left the outside of the vesicle', spread.max(), whole.max())
    assert spread.min() > whole.min() - 0.02, (
        'lipids fell inside the vesicle', spread.min(), whole.min())


@pytest.mark.integration
@pytest.mark.parametrize('radius', (0.2, 0.39, 0.7, 1.0))
def test_a_hole_in_a_vesicle_is_as_big_as_its_controller(scene, radius):
    """The bare patch is exactly the shell inside the controller's sphere."""
    root = build('SPHERE')
    hole = add_hole(root)
    set_radius(hole, radius)
    center = Vector(shown_at(hole)).normalized()
    # The controller's sphere meets the shell at this angle from its center.
    edge = 2.0 * math.asin(radius / (2.0 * RADIUS))
    directions = lipids(root)
    directions /= radii(directions)[:, None]
    angles = np.arccos(np.clip(directions @ np.array(center), -1, 1))
    assert angles.min() == pytest.approx(edge, abs=0.03), (
        math.degrees(angles.min()), math.degrees(edge))


@pytest.mark.integration
@pytest.mark.parametrize('shape', CURVED)
def test_lipids_around_a_hole_still_stand_upright(scene, shape):
    """A lipid pushed round the shell turns with it.

    Each lipid's long axis is the shell's own normal where it stands. Moving it
    without turning it left it leaning by the whole angle it travelled.
    """
    root = build(shape)
    hole = add_hole(root)
    set_radius(hole, 0.7)
    worst = 1.0
    for m in lipid_matrices(root):
        out = m[:3, 3] / np.linalg.norm(m[:3, 3])
        axis = m[:3, 2] / np.linalg.norm(m[:3, 2])
        worst = min(worst, abs(float(out @ axis)))
    assert worst > math.cos(math.radians(8.0)), (
        'a lipid leans', math.degrees(math.acos(worst)))


@pytest.mark.integration
@pytest.mark.parametrize('shape', ('FLAT', *CURVED))
def test_lipids_around_a_hole_stay_on_a_deformed_membrane(scene, shape):
    """Pushed aside, the lipids still follow the surface's shape."""
    root = build(shape)
    deform(root)
    surface = surface_of(root)
    whole = off_surface(surface, lipids(root))
    hole = add_hole(root)
    set_radius(hole, 0.6)
    after = lipids(root)
    moved = off_surface(surface, after)
    # Each lipid stands half the bilayer off the surface, less at the very
    # edge of a sheet. Nothing may stand further off than it did.
    assert moved.max() < whole.max() + 0.03, (moved.max(), whole.max())
    center = shown_at(hole)
    assert np.linalg.norm(after - center, axis=1).min() > 0.4


@pytest.mark.integration
def test_a_hole_grows_smoothly(scene):
    """Keying the radius up opens the hole without lipids jumping about."""
    root = build('SPHERE')
    hole = add_hole(root)
    sizes = np.linspace(0.0, 0.9, 46)
    previous, step = None, sizes[1] - sizes[0]
    worst = 0.0
    for r in sizes:
        set_radius(hole, float(r))
        now = lipids(root)
        if previous is not None:
            worst = max(worst, radii(now - previous).max())
        previous = now
    # On the shell the rim travels a little further than the radius grows.
    assert worst < step * 2.0, (worst, step)


@pytest.mark.integration
def test_a_hole_of_no_size_leaves_the_membrane_whole(scene):
    root = build('SPHERE')
    whole = lipids(root)
    set_radius(add_hole(root), 0.0)
    assert np.abs(lipids(root) - whole).max() < 1e-4


@pytest.mark.integration
def test_a_flat_membranes_hole_is_unchanged(scene):
    """On a sheet a hole clears the same disc it always did."""
    root = build('FLAT')
    hole = add_hole(root)
    center = shown_at(hole)
    gaps = np.linalg.norm((lipids(root) - center)[:, :2], axis=1)
    # A sphere cut at the leaflet, half the head-to-head distance up. The
    # lipid's outer extent comes off the 5 nm bilayer on both faces.
    half = (5.0 - 2.0 * 0.75) / 20.0
    disc = math.sqrt(hole.scale.x ** 2 - half ** 2)
    assert gaps.min() == pytest.approx(disc, abs=0.02)


# --------------------------------------------------------------------------
# Stick to Membrane
# --------------------------------------------------------------------------

@pytest.mark.integration
@pytest.mark.parametrize('shape', CURVED)
def test_a_stuck_hole_stays_on_the_shell_wherever_it_is_dragged(scene, shape):
    root = build(shape)
    hole = add_hole(root)
    assert hole.pb_hole_stick, 'a new hole is stuck to its membrane'
    for target in ((3.0, 0.0, -0.5), (0.0, 0.4, -0.2), (-0.7, -2.0, -1.0)):
        hole.location = target
        assert np.linalg.norm(shown_at(hole)) == pytest.approx(RADIUS, abs=0.01)
        after = np.linalg.norm(lipids(root) - shown_at(hole), axis=1)
        assert after.min() > 0.3, 'the hole did not open where it is shown'


@pytest.mark.integration
def test_an_unstuck_hole_goes_anywhere(scene):
    root = build('SPHERE')
    hole = add_hole(root)
    at = shown_at(hole)
    hole.pb_hole_stick = False
    assert np.allclose(shown_at(hole), at, atol=1e-4), 'letting go moved the hole'
    hole.location = (0.0, 0.0, 3.0)
    assert np.allclose(shown_at(hole), (0.0, 0.0, 3.0), atol=1e-4)
    # Three units up it touches nothing, so the vesicle heals.
    assert np.linalg.norm(lipids(root) - np.array((0, 0, 1.0)), axis=1).min() < 0.3


@pytest.mark.integration
def test_sticking_a_hole_puts_it_on_the_surface(scene):
    root = build('SPHERE')
    hole = add_hole(root)
    hole.pb_hole_stick = False
    hole.location = (0.0, 2.0, 0.0)
    hole.pb_hole_stick = True
    assert np.allclose(shown_at(hole), (0.0, 1.0, 0.0), atol=0.02)
    # Its own location comes along, so the next drag starts from the surface.
    assert np.allclose(hole.location, (0.0, 1.0, 0.0), atol=0.02)


@pytest.mark.integration
@pytest.mark.parametrize('shape', ('FLAT', *CURVED))
def test_a_stuck_hole_follows_the_membrane_as_it_deforms(scene, shape):
    root = build(shape)
    hole = add_hole(root)
    if shape == 'SPHERE':
        hole.location = (0.0, 0.0, 1.0)
    before = shown_at(hole)
    deform(root)
    after = shown_at(hole)
    assert off_surface(surface_of(root), [after])[0] < 0.01
    if shape != 'HEMISPHERE':
        assert after[2] > before[2] + 0.1, 'the hole did not rise with the surface'


@pytest.mark.integration
def test_a_stuck_hole_stays_on_the_shell_between_keyframes(scene):
    """Two keys a quarter turn apart: the straight line between them is a chord
    through the vesicle, the hole's path is round the outside of it."""
    root = build('SPHERE')
    hole = add_hole(root)
    for frame, location in ((1, (1.0, 0.0, 0.0)), (21, (0.0, 1.0, 0.0))):
        hole.location = location
        hole.keyframe_insert('location', frame=frame)
    for frame in (1, 6, 11, 16, 21):
        scene.frame_set(frame)
        assert np.linalg.norm(shown_at(hole)) == pytest.approx(RADIUS, abs=0.01), frame
    scene.frame_set(11)
    assert np.allclose(shown_at(hole), (0.7071, 0.7071, 0.0), atol=0.03)


@pytest.mark.integration
def test_a_stuck_hole_moves_with_its_membrane(scene):
    root = build('SPHERE')
    hole = add_hole(root)
    offset = shown_at(hole)
    root.location = (4.0, -2.0, 1.0)
    root.rotation_euler = (0.0, 0.0, math.pi / 2)
    turned = np.array((-offset[1], offset[0], offset[2]))
    assert np.allclose(shown_at(hole), turned + (4.0, -2.0, 1.0), atol=0.02)
    after = np.linalg.norm(lipids(root) - shown_at(hole), axis=1)
    assert after.min() > 0.3


@pytest.mark.integration
def test_a_stuck_hole_takes_to_a_new_shape(scene):
    root = build('SPHERE')
    hole = add_hole(root)
    H.select_only(root)
    scene.membrane_builder_props.shape = 'FLAT'
    assert root['pb_mem_shape'] == 'FLAT'
    assert abs(shown_at(hole)[2]) < 0.01
    scene.membrane_builder_props.shape = 'SPHERE'
    scene.membrane_builder_props.radius = 2 * RADIUS_NM
    assert np.linalg.norm(shown_at(hole)) == pytest.approx(2 * RADIUS, abs=0.02)


@pytest.mark.integration
def test_the_surface_guide_is_never_drawn(scene):
    """The mesh a stuck hole holds on to is not something to look at, even
    after the membrane is hidden and shown again."""
    root = build('SPHERE')
    add_hole(root)
    guides = [c for c in root.children if c.type == 'MESH']
    assert guides, 'nothing for the hole to hold on to'
    row = next(r for r in scene.outliner_items if r.item_type == 'MEMBRANE')
    for _ in range(2):
        assert bpy.ops.proteinblender.toggle_visibility(item_id=row.item_id) == {'FINISHED'}
    for guide in guides:
        assert guide.hide_render and not guide.visible_get()
    assert not root.hide_render


@pytest.mark.integration
def test_deleting_the_membrane_takes_its_holes_and_guide(scene):
    root = build('SPHERE')
    add_hole(root)
    owned = {root.name, *(c.name for c in root.children)}
    assert len(owned) == 4, ('the membrane, its lattice, hole and guide', owned)
    assert bpy.ops.proteinblender.delete_membrane(membrane_name=root.name) == {'FINISHED'}
    assert not owned & {o.name for o in bpy.data.objects}
    assert not [c for c in bpy.data.collections if c.name.endswith('_Group')]


# --------------------------------------------------------------------------
# A hole is a row under its membrane
# --------------------------------------------------------------------------

def hole_rows(scene):
    return [r for r in scene.outliner_items if r.item_type == 'MEMBRANE_HOLE']


@pytest.mark.integration
def test_each_hole_is_a_row_under_its_membrane(scene):
    first, second = build('SPHERE'), build('FLAT')
    holes = [add_hole(first), add_hole(first), add_hole(second)]
    rows = hole_rows(scene)
    assert [r.object_name for r in rows] == [h.name for h in holes]
    items = list(scene.outliner_items)
    for row, root in zip(rows, (first, first, second)):
        parent = next(r for r in items if r.item_id == row.parent_id)
        assert parent.item_type == 'MEMBRANE' and parent.object_name == root.name
        assert row.indent_level == parent.indent_level + 1
        # Directly below its own membrane, before the next one.
        between = items[items.index(parent) + 1:items.index(row)]
        assert all(r.item_type == 'MEMBRANE_HOLE' for r in between)


@pytest.mark.integration
def test_selecting_the_row_selects_the_hole(scene):
    root = build('SPHERE')
    hole = add_hole(root)
    H.select_only(root)
    row = hole_rows(scene)[0]
    assert bpy.ops.proteinblender.outliner_select(item_id=row.item_id) == {'FINISHED'}
    assert hole.select_get() and bpy.context.view_layer.objects.active == hole
    assert bpy.ops.proteinblender.outliner_select(item_id=row.item_id) == {'FINISHED'}
    assert not hole.select_get()


@pytest.mark.integration
def test_selecting_the_hole_ticks_its_row(scene):
    from proteinblender.handlers import selection_sync
    root = build('SPHERE')
    hole = add_hole(root)
    H.select_only(hole)
    selection_sync.update_outliner_from_blender_selection()
    assert hole_rows(scene)[0].is_selected
    H.select_only(root)
    selection_sync.update_outliner_from_blender_selection()
    assert not hole_rows(scene)[0].is_selected


@pytest.mark.integration
def test_the_rows_eye_hides_the_controller_only(scene):
    root = build('SPHERE')
    hole = add_hole(root)
    opened = lipids(root)
    row = hole_rows(scene)[0]
    assert bpy.ops.proteinblender.toggle_visibility(item_id=row.item_id) == {'FINISHED'}
    assert hole.hide_get()
    assert np.abs(lipids(root) - opened).max() < 1e-4, 'hiding the handle closed the hole'
    assert bpy.ops.proteinblender.toggle_visibility(item_id=row.item_id) == {'FINISHED'}
    assert not hole.hide_get()


@pytest.mark.integration
def test_removing_a_hole_removes_its_row(scene):
    root = build('SPHERE')
    first, second = add_hole(root), add_hole(root)
    kept = second.name
    assert bpy.ops.proteinblender.membrane_remove_hole(hole_name=first.name) == {'FINISHED'}
    assert [r.object_name for r in hole_rows(scene)] == [kept]


@pytest.mark.integration
def test_the_trash_removes_the_hole_whatever_is_active(scene):
    """The row's trash is for its own hole, not for the active membrane's."""
    first, second = build('SPHERE'), build('FLAT')
    doomed, kept = add_hole(first), add_hole(second)
    H.select_only(second)
    assert bpy.ops.proteinblender.membrane_remove_hole(hole_name=doomed.name) == {'FINISHED'}
    assert [r.object_name for r in hole_rows(scene)] == [kept.name]
    assert first['pb_mem_holes'] == '' and second['pb_mem_holes'] == kept.name
    bpy.context.view_layer.objects.active = None
    assert bpy.ops.proteinblender.membrane_remove_hole(hole_name=kept.name) == {'FINISHED'}
    assert hole_rows(scene) == []


@pytest.mark.integration
def test_a_renamed_hole_keeps_its_row(scene):
    from proteinblender.utils.scene_manager import build_outliner_hierarchy
    root = build('SPHERE')
    hole = add_hole(root)
    row_id = hole_rows(scene)[0].item_id
    hole.name = 'Pore'
    build_outliner_hierarchy(bpy.context)
    row = hole_rows(scene)[0]
    assert (row.item_id, row.name, row.object_name) == (row_id, 'Pore', 'Pore')


@pytest.mark.integration
def test_a_renamed_membrane_keeps_its_holes(scene):
    from proteinblender.utils.scene_manager import build_outliner_hierarchy
    root = build('SPHERE')
    hole = add_hole(root)
    root.name = 'Vesicle'
    build_outliner_hierarchy(bpy.context)
    H.select_only(hole)
    assert bpy.ops.proteinblender.membrane_add_hole() == {'FINISHED'}
    rows = hole_rows(scene)
    assert len(rows) == 2 and len({r.parent_id for r in rows}) == 1
    groups = [c.name for c in bpy.data.collections if c.name.endswith('_Group')]
    assert len(groups) == 1, ('a second group for the same membrane', groups)


@pytest.mark.integration
def test_a_hole_deleted_in_the_viewport_loses_its_row_and_slot(scene):
    from proteinblender.membrane_builder import holes as holes_module
    root = build('SPHERE')
    first, second = add_hole(root), add_hole(root)
    kept = second.name
    H.select_only(first)
    bpy.ops.object.delete()
    holes_module.sync_holes()
    assert [r.object_name for r in hole_rows(scene)] == [kept]
    assert root['pb_mem_holes'] == kept
    after = np.linalg.norm(lipids(root) - shown_at(bpy.data.objects[kept]), axis=1)
    assert after.min() > 0.3


@pytest.mark.integration
def test_a_hole_duplicated_in_the_viewport_is_a_hole_too(scene):
    from proteinblender.membrane_builder import holes as holes_module
    root = build('SPHERE')
    hole = add_hole(root)
    hole.location = (0.0, 0.0, 1.0)
    H.select_only(hole)
    bpy.ops.object.duplicate()
    copy = bpy.context.active_object
    assert copy != hole
    copy.location = (0.0, 0.0, -1.0)
    holes_module.sync_holes()
    rows = hole_rows(scene)
    assert {r.object_name for r in rows} == {hole.name, copy.name}
    assert len({r.item_id for r in rows}) == 2
    for one in (hole, copy):
        assert np.linalg.norm(lipids(root) - shown_at(one), axis=1).min() > 0.3


# --------------------------------------------------------------------------
# Editing a hole
# --------------------------------------------------------------------------

@pytest.mark.integration
def test_the_radius_is_in_nanometers(scene):
    root = build('SPHERE')
    hole = add_hole(root)
    hole.pb_hole_radius = 6.0
    assert tuple(hole.scale) == pytest.approx((0.6, 0.6, 0.6))
    hole.scale = (0.25, 0.25, 0.25)
    assert hole.pb_hole_radius == pytest.approx(2.5)


@pytest.mark.integration
def test_stuck_holes_are_keyed_where_they_are_shown(scene):
    """The Animation panel keys a hole on the surface, not at the spot the
    mouse was let go of."""
    from proteinblender.membrane_builder import holes as holes_module
    root = build('SPHERE')
    hole = add_hole(root)
    hole.location = (0.0, 3.0, 0.0)
    bpy.context.view_layer.update()
    holes_module.settle(hole)
    assert np.allclose(hole.location, (0.0, 1.0, 0.0), atol=0.02)
    assert np.allclose(shown_at(hole), (0.0, 1.0, 0.0), atol=0.02)


@pytest.mark.integration
def test_settling_leaves_an_animated_hole_to_its_keys(scene):
    from proteinblender.membrane_builder import holes as holes_module
    root = build('SPHERE')
    hole = add_hole(root)
    for frame, location in ((1, (1.0, 0.0, 0.0)), (21, (0.0, 1.0, 0.0))):
        hole.location = location
        hole.keyframe_insert('location', frame=frame)
    scene.frame_set(11)
    between = tuple(hole.location)
    holes_module.settle_moved_holes()
    assert tuple(hole.location) == pytest.approx(between), (
        'a value off its own curve reads as an edit the user made')


@pytest.mark.integration
def test_scrubbing_a_deforming_membrane_does_not_move_the_hole(scene):
    """Only the user moves a hole. Settled at each frame looked at, it crept
    over a membrane that deforms over time, and ended up wherever the order of
    looking put it."""
    from proteinblender.membrane_builder import holes as holes_module
    root = build('FLAT')
    hole = add_hole(root)
    hole.location = (0.5, 0.3, 0.0)
    holes_module.settle_moved_holes()
    lattice = next(c for c in root.children if c.type == 'LATTICE')
    for frame, amount in ((1, 0.0), (21, 1.5)):
        deform(root, amount)
        for i in range(len(lattice.data.points)):
            lattice.data.keyframe_insert(f'points[{i}].co_deform', frame=frame)
    scene.frame_set(1)
    start = np.array(hole.location)
    shown = {}
    for frame in (1, 21, 8, 15, 3, 21, 1):
        scene.frame_set(frame)
        shown.setdefault(frame, shown_at(hole))
        assert np.allclose(shown_at(hole), shown[frame], atol=1e-4), frame
        holes_module.settle_moved_holes()
    assert np.allclose(hole.location, start, atol=1e-5), (tuple(hole.location), start)
    assert shown[21][2] > shown[1][2] + 0.2, 'the membrane did not deform'


def key(root, frame):
    return bpy.ops.proteinblender.create_keyframe(
        'EXEC_DEFAULT', frame_number=frame,
        puppet_items=[{
            'name': root.name, 'puppet_id': root.name, 'puppet_name': root.name,
            'controller_object_name': root.name, 'item_kind': 'MEMBRANE',
            'use_puppet': True, 'keyframe_location': True,
            'keyframe_rotation': True, 'keyframe_scale': True,
            'keyframe_pose': False, 'keyframe_color': False,
            'brownian_enabled': False}])


@pytest.mark.integration
def test_create_keyframe_keys_a_stuck_hole_on_the_surface(scene):
    """Let go of off to the side and keyed at once, its key is on the shell."""
    root = build('SPHERE')
    hole = add_hole(root)
    hole.location = (0.0, 3.0, 0.0)
    assert key(root, 1) == {'FINISHED'}
    hole.location = (3.0, 0.0, 0.0)
    assert key(root, 21) == {'FINISHED'}
    for frame, expected in ((1, (0, 1, 0)), (21, (1, 0, 0))):
        scene.frame_set(frame)
        assert np.allclose(hole.location, expected, atol=0.02), frame


@pytest.mark.integration
def test_a_hole_keyed_at_two_sizes_grows_between_them(scene):
    """A hole that slowly gets bigger: two keys, and every lipid stays in the
    shell the whole way."""
    root = build('SPHERE')
    whole = radii(lipids(root))
    hole = add_hole(root)
    hole.pb_hole_radius = 0.0
    assert key(root, 1) == {'FINISHED'}
    hole.pb_hole_radius = 9.0
    assert key(root, 41) == {'FINISHED'}
    sizes = []
    for frame in (1, 11, 21, 31, 41):
        scene.frame_set(frame)
        sizes.append(np.linalg.norm(lipids(root) - shown_at(hole), axis=1).min())
        spread = radii(lipids(root))
        assert spread.max() < whole.max() + 0.02, frame
        assert spread.min() > whole.min() - 0.02, frame
    assert sizes[-1] > 0.8 and sizes == sorted(sizes), sizes


# --------------------------------------------------------------------------
# Files from before
# --------------------------------------------------------------------------

@pytest.mark.integration
def test_an_older_membranes_holes_survive_the_upgrade(scene):
    """A hole made before this one keeps working once the tree is rebuilt, and
    is left free to move as it always was."""
    root = build('FLAT')
    hole = add_hole(root)
    hole.pb_hole_stick = False
    del hole['pb_hole_uid']
    hole.location = (0.4, 0.2, 0.0)
    tree = bpy.data.node_groups[mg.GN_TREE_NAME]
    tree['pb_gn_version'] = 39
    mg.get_or_build_membrane_gn_tree(scene)
    assert bpy.data.node_groups[mg.GN_TREE_NAME]['pb_gn_version'] == mg.GN_TREE_VERSION
    gaps = np.linalg.norm((lipids(root) - np.array((0.4, 0.2, 0.0)))[:, :2], axis=1)
    assert gaps.min() > 0.3
    from proteinblender.utils.scene_manager import build_outliner_hierarchy
    build_outliner_hierarchy(bpy.context)
    assert [r.object_name for r in hole_rows(scene)] == [hole.name]
    assert not hole.pb_hole_stick


@pytest.mark.integration
def test_a_second_membranes_holes_survive_the_first_growing(scene):
    first, second = build('SPHERE'), build('FLAT')
    add_hole(second)
    place = np.array(shown_at(next(c for c in second.children
                                   if c.get('pb_is_membrane_hole', False))))
    for _ in range(3):
        add_hole(first)
    gaps = np.linalg.norm(lipids(second) - place, axis=1)
    assert gaps.min() > 0.3, 'the other membrane lost its hole'


@pytest.mark.integration
@pytest.mark.parametrize('shape', ('FLAT', 'SPHERE'))
def test_a_second_membranes_hole_opens_at_once(scene, shape):
    """The node tree has its slot already, for the first membrane's hole."""
    add_hole(build('FLAT'))
    second = build(shape)
    rest = lipids(second)
    hole = add_hole(second)
    gaps = np.linalg.norm(lipids(second) - shown_at(hole), axis=1)
    assert (np.linalg.norm(rest - shown_at(hole), axis=1) < 0.3).any()
    assert gaps.min() > 0.3, 'nothing opened'


@pytest.mark.integration
def test_a_hole_in_a_slot_another_left_opens_and_is_followed(scene):
    root = build('FLAT')
    first, kept = add_hole(root), add_hole(root)
    for hole, x in ((first, -1.0), (kept, 1.0)):
        hole.pb_hole_stick = False
        hole.location = (x, 0.0, 0.0)
    H.select_only(first)
    assert bpy.ops.proteinblender.membrane_remove_hole(
        hole_name=first.name) == {'FINISHED'}
    lipids(root)
    again = add_hole(root)
    again.pb_hole_stick = False
    for spot in ((0.0, 1.0, 0.0), (0.0, -1.0, 0.0)):
        again.location = spot
        gaps = np.linalg.norm(lipids(root) - spot, axis=1)
        assert gaps.min() > 0.3, spot


@pytest.mark.integration
def test_a_duplicate_in_a_slot_another_left_opens(scene):
    from proteinblender.membrane_builder import holes as holes_module
    root = build('FLAT')
    first, kept = add_hole(root), add_hole(root)
    for hole, x in ((first, -1.0), (kept, 1.0)):
        hole.pb_hole_stick = False
        hole.location = (x, 0.0, 0.0)
    assert bpy.ops.proteinblender.membrane_remove_hole(
        hole_name=first.name) == {'FINISHED'}
    lipids(root)
    H.select_only(kept)
    bpy.ops.object.duplicate()
    copy = bpy.context.active_object
    copy.location = (0.0, 1.0, 0.0)
    holes_module.sync_holes()
    assert np.linalg.norm(lipids(root) - (0.0, 1.0, 0.0), axis=1).min() > 0.3
    assert np.linalg.norm(lipids(root) - (1.0, 0.0, 0.0), axis=1).min() > 0.3
