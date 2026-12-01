"""Several holes in one membrane, and how the lipids make way for them.

Where a lipid may stand follows from geometry written down here. A hole is a
sphere of its controller's radius R about its controller. On a sheet, a leaflet
standing z off the hole's center loses a disc of radius sqrt(R^2 - z^2), and z
is read off the lipids of the same membrane before it has any hole. On a
vesicle of radius 1.0 a hole standing on the shell takes every point within R
of it. The union of those patches is bare, and nothing is asked of the node
tree under test.
"""

import math

import numpy as np
import pytest
from mathutils import Vector

from test_membrane_holes import (
    add_hole, build, lipid_matrices, lipids, off_surface, radii, set_radius, surface_of)
from test_membrane_targets import DOT, _field, _scheduled

R = 0.39
#: How far into a hole a lipid's anchor may stand and still look outside it: a
#: twentieth of the distance between two neighbors.
GRACE = 0.003


def drawn(root):
    """Every lipid's place, and whether there is anything of it to see.

    The few that would have to jump across a hole, or that have nowhere to go,
    shrink out of sight meanwhile. Their instances stay."""
    found = np.array(lipid_matrices(root))
    size = np.linalg.norm(found[:, :3, 0], axis=1)
    return found[:, :3, 3], size > 0.2 * np.median(size)


def few(seen, displaced):
    """Only a few of the lipids the holes displace may be out of sight."""
    return (~seen).sum() <= 0.1 * displaced + 2


def open_holes(root, count):
    holes = [add_hole(root) for _ in range(count)]
    for hole in holes:
        hole.pb_hole_stick = False          # placed by hand below
    return holes


def place(holes, spec):
    for hole, (where, radius) in zip(holes, spec):
        hole.location = where
        set_radius(hole, radius)


def sheet(size=40.0):
    root = build('FLAT', width=size, height=size)
    return root, lipids(root)


def into_flat(points, spec):
    """How deep each lipid stands in the deepest of the holes (< 0: clear)."""
    depth = np.full(len(points), -np.inf)
    for (x, y, z), radius in spec:
        reach = np.sqrt(np.maximum(radius ** 2 - (points[:, 2] - z) ** 2, 0.0))
        away = np.hypot(points[:, 0] - x, points[:, 1] - y)
        depth = np.maximum(depth, np.where(reach > 0, reach - away, -np.inf))
    return depth


def into_shell(points, spec):
    """As above on a vesicle of radius 1, for holes standing on its shell."""
    out = points / radii(points)[:, None]
    depth = np.full(len(points), -np.inf)
    for where, radius in spec:
        axis = np.array(where) / np.linalg.norm(where)
        cap = 2.0 * math.asin(min(1.0, radius / 2.0))
        angle = np.arccos(np.clip(out @ axis, -1.0, 1.0))
        depth = np.maximum(depth, cap - angle)
    return depth


def nearest(points, rest_z):
    """Distance from each lipid to the next in its own leaflet."""
    found = np.full(len(points), np.inf)
    for leaflet in (rest_z > 0, rest_z <= 0):
        pts = points[leaflet]
        best = np.full(len(pts), np.inf)
        for start in range(0, len(pts), 500):
            gap = np.linalg.norm(pts[start:start + 500, None] - pts[None], axis=2)
            gap[np.arange(len(gap)), start + np.arange(len(gap))] = np.inf
            best[start:start + 500] = gap.min(axis=1)
        found[leaflet] = best
    return found


def on_shell(degrees, about=0.0):
    t, a = math.radians(degrees), math.radians(about)
    return (math.sin(t) * math.cos(a), math.sin(t) * math.sin(a), math.cos(t))


def pair(distance, radius=R):
    return [((-distance / 2, 0, 0), radius), ((distance / 2, 0, 0), radius)]


GRID = [((x, y, 0.0), R) for x in (-1.35, -0.45, 0.45, 1.35) for y in (-0.6, 0.6)]


# --------------------------------------------------------------------------
# The bare patch
# --------------------------------------------------------------------------

@pytest.mark.integration
def test_two_holes_in_a_sheet_are_both_as_big_as_their_controllers(scene):
    """However near the other is: apart, nearly touching, merged, or nested."""
    root, rest = sheet()
    holes = open_holes(root, 2)
    for distance in (3.0, 1.5, 1.0, 0.8, 0.72, 0.68, 0.6, 0.5, 0.35, 0.2, 0.0):
        spec = pair(distance)
        displaced = (into_flat(rest, spec) > 0).sum()
        assert displaced > 50, 'no lipids to move'
        place(holes, spec)
        where, seen = drawn(root)
        assert few(seen, displaced), (distance, (~seen).sum(), displaced)
        depth = into_flat(where[seen], spec)
        assert (depth > GRACE).sum() == 0, (
            'lipids stand in a hole', distance, int((depth > GRACE).sum()),
            depth.max())


@pytest.mark.integration
def test_two_holes_in_a_vesicle_are_both_as_big_as_their_controllers(scene):
    root = build('SPHERE')
    rest = lipids(root)
    holes = open_holes(root, 2)
    for degrees in (180, 120, 90, 60, 50, 45, 40, 30, 15, 0):
        spec = [(on_shell(-degrees / 2), R), (on_shell(degrees / 2), R)]
        place(holes, spec)
        where, seen = drawn(root)
        displaced = (into_shell(rest, spec) > 0).sum()
        assert few(seen, displaced), (degrees, (~seen).sum(), displaced)
        depth = into_shell(where[seen], spec)
        assert (depth > GRACE).sum() == 0, (
            'lipids stand in a hole', degrees, int((depth > GRACE).sum()),
            depth.max())


@pytest.mark.integration
@pytest.mark.parametrize('name,spec', [
    ('a grid of eight', GRID),
    ('five in a chain', [((x, 0.0, 0.0), R) for x in (-1.2, -0.6, 0.0, 0.6, 1.2)]),
    ('three round a gap', [((0.0, 0.45, 0.0), R), ((-0.39, -0.22, 0.0), R),
                           ((0.39, -0.22, 0.0), R)]),
    ('a small one beside a big one', [((0.0, 0.0, 0.0), 0.9), ((1.0, 0.0, 0.0), 0.25)]),
    ('a small one on a big one\'s rim', [((0.0, 0.0, 0.0), 0.9), ((0.85, 0.0, 0.0), 0.3)]),
    ('a small one in a big one', [((0.0, 0.0, 0.0), 0.9), ((0.3, 0.0, 0.0), 0.3)]),
    ('two on the edge', [((1.9, 0.0, 0.0), R), ((1.9, 0.7, 0.0), R)]),
])
def test_every_hole_in_a_sheet_is_bare(scene, name, spec):
    root, rest = sheet()
    holes = open_holes(root, len(spec))
    place(holes, spec)
    after, seen = drawn(root)
    assert len(after) == len(rest), 'a hole moves lipids, it does not remove them'
    displaced = (into_flat(rest, spec) > 0).sum()
    off_edge = ((np.abs(after[:, :2]) > 2.0).any(axis=1) & ~seen).sum()
    assert few(seen, displaced + 10 * off_edge), ((~seen).sum(), displaced, off_edge)
    depth = into_flat(after[seen], spec)
    assert (depth > GRACE).sum() == 0, (int((depth > GRACE).sum()), depth.max())


@pytest.mark.integration
@pytest.mark.parametrize('name,spec', [
    ('one on each side', [((0, 0, 1), 1.0), ((0, 0, -1), 1.0)]),
    ('one on each axis', [(tuple(s * np.eye(3)[a]), 0.6)
                          for a in range(3) for s in (1, -1)]),
    ('eight', [((a / 3 ** .5, b / 3 ** .5, c / 3 ** .5), 0.5)
               for a in (1, -1) for b in (1, -1) for c in (1, -1)]),
])
def test_every_hole_in_a_crowded_vesicle_is_bare(scene, name, spec):
    root = build('SPHERE')
    rest = lipids(root)
    whole = radii(rest)
    holes = open_holes(root, len(spec))
    place(holes, spec)
    after, seen = drawn(root)
    displaced = (into_shell(rest, spec) > 0).sum()
    assert few(seen, displaced), ((~seen).sum(), displaced)
    depth = into_shell(after[seen], spec)
    assert (depth > GRACE).sum() == 0, (int((depth > GRACE).sum()), depth.max())
    # And they stay in the bilayer while they make way.
    assert radii(after).max() < whole.max() + 0.02
    assert radii(after).min() > whole.min() - 0.02


# --------------------------------------------------------------------------
# One hole leaves another alone
# --------------------------------------------------------------------------

@pytest.mark.integration
@pytest.mark.parametrize('far,radius', [
    ((0.0, 0.0, 5.0), R),           # off the membrane, over the first
    ((0.0, 0.0, 0.0), 0.0),         # of no size, inside the first
    ((1.6, 1.6, 0.0), 0.0),         # of no size, elsewhere
    ((0.0, 30.0, 0.0), R),          # far past the sheet's edge
    ((0.0, 0.0, 0.6), 0.42),        # just over the first, overlapping its sphere
])
def test_a_hole_that_reaches_nothing_changes_nothing(scene, far, radius):
    root, rest = sheet()
    first, other = open_holes(root, 2)
    place([first, other], [((0, 0, 0), R), ((0, 0, 50), 0.0)])
    other.location = (500.0, 500.0, 500.0)
    alone = lipids(root)
    assert (np.linalg.norm(alone - rest, axis=1) > 1e-3).sum() > 50
    place([other], [(far, radius)])
    assert np.abs(lipids(root) - alone).max() < 1e-5


@pytest.mark.integration
def test_a_vesicles_hole_is_the_same_with_another_on_the_far_side(scene):
    root = build('SPHERE')
    near, far = open_holes(root, 2)
    # Small enough that neither crowds the other's half.
    place([near, far], [((0, 0, 1), 0.3), ((0, 0, -1), 0.0)])
    alone = lipids(root)
    place([far], [((0, 0, -1), 0.3)])
    both = lipids(root)
    top = alone[:, 2] > 0
    assert np.abs(both[top] - alone[top]).max() < 1e-4
    assert np.abs(both[~top] - alone[~top]).max() > 0.1, 'the far hole opened'


@pytest.mark.integration
def test_a_protein_in_a_hole_of_its_size_pushes_no_farther(scene):
    root, rest = sheet()
    hole, = open_holes(root, 1)
    place([hole], [((0, 0, 0), R)])
    alone = lipids(root)
    assert (np.linalg.norm(alone - rest, axis=1) > 1e-3).sum() > 50
    # A dot 0.04 across, and the spacing kept around it.
    field = _field('pb_field_in_hole', DOT, spacing=10.0 * (R - 0.02))
    _scheduled()
    assert np.linalg.norm(lipids(root) - alone, axis=1).max() < 0.005
    field.location.x = 0.3
    _scheduled()
    assert np.linalg.norm(lipids(root) - alone, axis=1).max() > 0.1, 'the field works'


@pytest.mark.integration
def test_a_hole_under_a_bigger_protein_changes_nothing(scene):
    root, rest = sheet()
    hole, = open_holes(root, 1)
    place([hole], [((500.0, 500.0, 500.0), 0.35)])
    _field('pb_field_over_hole', DOT, spacing=10.0 * (0.9 - 0.02))
    _scheduled()
    alone = lipids(root)
    assert (np.linalg.norm(alone - rest, axis=1) > 0.1).sum() > 100
    place([hole], [((0.5, 0.0, 0.0), 0.35)])
    assert np.linalg.norm(lipids(root) - alone, axis=1).max() < 1e-3


@pytest.mark.integration
def test_a_big_hole_far_off_leaves_a_small_one_alone(scene):
    """It stirs lipids out to three times its radius, and no farther."""
    root, rest = sheet(size=140.0)
    small, big = open_holes(root, 2)
    place([small, big], [((5.0, 0.0, 0.0), R), ((500.0, 500.0, 500.0), 1.8)])
    near = np.linalg.norm(rest[:, :2] - (5.0, 0.0), axis=1) < 1.5
    before = np.array(lipid_matrices(root))[near]
    place([big], [((-4.0, 0.0, 0.0), 1.8)])
    after = np.array(lipid_matrices(root))[near]
    assert np.abs(after - before).max() < 1e-4


@pytest.mark.integration
@pytest.mark.parametrize('spec', (((0.0, 0.0, 0.0), R), ((0.0, 0.0, 2.05), 2.0)))
def test_holes_stacked_on_each_other_are_one_hole(scene, spec):
    """Right on the membrane, and where they only just reach it."""
    root, rest = sheet()
    holes = open_holes(root, 4)
    nowhere = ((500.0, 500.0, 500.0), R)
    place(holes, [spec] + [nowhere] * 3)
    one = lipids(root)
    assert (np.linalg.norm(one - rest, axis=1) > 0.1).sum() > 20
    place(holes, [spec] * 4)
    assert np.abs(lipids(root) - one).max() < 1e-3


@pytest.mark.integration
@pytest.mark.parametrize('inner', [((0.3, 0.0, 0.0), 0.3), ((0.5, 0.1, 0.0), 0.3),
                                   ((0.0, 0.0, 0.0), 0.2)])
def test_a_hole_inside_another_changes_nothing(scene, inner):
    root, rest = sheet()
    outer, other = open_holes(root, 2)
    place([outer, other], [((0, 0, 0), 0.9), ((500.0, 500.0, 500.0), 0.3)])
    alone = lipids(root)
    assert (into_flat(rest, [inner]) > 0).sum() > 10
    place([other], [inner])
    assert np.abs(lipids(root) - alone).max() < 1e-4


@pytest.mark.integration
@pytest.mark.parametrize('distance', (0.82, 0.5, 0.3))
def test_copies_of_one_of_two_holes_change_nothing(scene, distance):
    root, _ = sheet()
    holes = open_holes(root, 4)
    pair_of = [((-0.3, 0.0, 0.0), R), ((distance - 0.3, 0.05, 0.0), R)]
    place(holes, pair_of + [((500.0, 500.0, 500.0), R)] * 2)
    two = lipids(root)
    place(holes, pair_of + pair_of[:1] * 2)
    assert np.abs(lipids(root) - two).max() < 1e-3


@pytest.mark.integration
@pytest.mark.parametrize('inner,radius', (((-0.25, 0.0, 0.0), 0.499),
                                          ((-0.25, 0.0, 0.0), 0.45),
                                          ((-0.2, 0.0, 0.0), 0.3)))
def test_a_hole_inside_one_of_two_changes_nothing(scene, inner, radius):
    root, _ = sheet()
    holes = open_holes(root, 5)
    two = [((-0.25, 0.0, 0.0), 0.5), ((0.25, 0.0, 0.0), 0.5)]
    place(holes, two + [((500.0, 500.0, 500.0), radius)] * 3)
    without = lipids(root)
    place(holes, two + [(inner, radius)] * 3)
    assert np.linalg.norm(lipids(root) - without, axis=1).max() < 0.01


@pytest.mark.integration
@pytest.mark.parametrize('here,above', [(((0.0, 0.0, 0.02), 0.2), ((0.0, 0.0, 0.44), 0.59)),
                                        (((0.0, 0.0, -0.05), 0.25), ((0.0, 0.0, 0.45), 0.6))])
def test_a_hole_in_one_leaflet_leaves_the_other_alone(scene, here, above):
    """It stops short of the lower leaflet, though it holds most of a hole there."""
    root, rest = sheet()
    both, upper = open_holes(root, 2)
    low = rest[:, 2] < 0
    assert above[0][2] + abs(rest[low, 2]).min() > above[1], 'it stops short'
    place([both, upper], [here, ((500.0, 500.0, 500.0), R)])
    alone = lipids(root)
    assert (np.linalg.norm(alone - rest, axis=1)[low] > 1e-3).sum() > 20
    place([upper], [above])
    after = lipids(root)
    assert np.abs(after - alone)[low].max() < 1e-4
    assert np.abs(after - alone)[~low].max() > 0.1, 'it opened the upper one'


@pytest.mark.integration
def test_it_does_not_matter_which_hole_came_first(scene):
    root, _ = sheet()
    holes = open_holes(root, 3)
    spec = [((-0.3, 0.0, 0.0), R), ((0.3, 0.1, 0.0), 0.5), ((0.1, -0.6, 0.0), 0.3)]
    place(holes, spec)
    one_way = lipids(root)
    place(holes, spec[::-1])
    assert np.abs(lipids(root) - one_way).max() < 5e-3


# --------------------------------------------------------------------------
# How the lipids lie round the holes
# --------------------------------------------------------------------------

@pytest.mark.integration
@pytest.mark.parametrize('distance', (None, 1.2, 0.9, 0.75))
def test_lipids_do_not_heap_up_on_the_rim(scene, distance):
    """They spread out around a hole, where they used to be set down on its rim
    one on top of another, a hundred deep to the width of one lipid."""
    root, rest = sheet()
    holes = open_holes(root, 1 if distance is None else 2)
    place(holes, pair(distance) if distance else [((0, 0, 0), R)])
    after = lipids(root)
    moved = np.linalg.norm(after - rest, axis=1) > 0.02
    assert moved.sum() > 100
    apart = np.median(nearest(rest, rest[:, 2]))
    close = np.percentile(nearest(after, rest[:, 2])[moved], 5)
    assert close > 0.3 * apart, (close, apart)


@pytest.mark.integration
@pytest.mark.parametrize('name,spec', [
    ('one', [((0.0, 0.0, 0.0), R)]),
    ('a big one', [((0.0, 0.0, 0.0), 0.9)]),
    ('two apart', pair(1.2)),
    ('two merged', pair(0.6)),
    ('one beside a big one', [((0.0, 0.0, 0.0), 0.9), ((1.0, 0.0, 0.0), 0.25)]),
])
def test_a_hole_is_no_bigger_than_its_controller(scene, name, spec):
    """The lipids stand up to its rim, at nearly the density they had."""
    root, rest = sheet()
    place(open_holes(root, len(spec)), spec)
    where, seen = drawn(root)
    per_area = len(rest) / 2 / 16.0
    band = -into_flat(where[seen], spec)
    there = ((band > -GRACE) & (band < 0.06)).sum()
    # The ground in that band, by points strewn over the sheet at each leaflet.
    strewn = np.random.default_rng(0).uniform(-2.0, 2.0, (200000, 2))
    ground = 0.0
    for z in (rest[rest[:, 2] > 0, 2].mean(), rest[rest[:, 2] < 0, 2].mean()):
        out = -into_flat(np.c_[strewn, np.full(len(strewn), z)], spec)
        ground += 16.0 * ((out > 0) & (out < 0.06)).mean()
    assert there > 0.6 * per_area * ground, (there, per_area * ground)


@pytest.mark.integration
def test_lipids_are_not_squeezed_into_a_strand_between_two_holes(scene):
    """As two holes close in on each other the lipids between them leave, rather
    than being wrung into a thread."""
    root, rest = sheet()
    holes = open_holes(root, 2)
    per_area = (rest[:, 2] > 0).sum() / 16.0      # a 4 by 4 sheet
    for distance in (1.0, 0.9, 0.8):
        place(holes, pair(distance))
        after = lipids(root)[rest[:, 2] > 0]
        reach = math.sqrt(R ** 2 - rest[0, 2] ** 2)
        gap = distance - 2 * reach
        between = ((np.abs(after[:, 0]) < gap / 2 + 0.02)
                   & (np.abs(after[:, 1]) < 0.15)).sum()
        crowding = between / (0.3 * (gap + 0.04)) / per_area
        assert crowding < 2.5, (distance, crowding)


# --------------------------------------------------------------------------
# How the lipids move
# --------------------------------------------------------------------------

def largest_steps(root, holes, frames, bare=True):
    """How far the lipid that goes farthest goes, frame by frame, and the most
    lipids ever out of sight at once. None in sight is in a sphere meanwhile."""
    flat = root.dimensions.z < 0.5
    steps, before, hidden = [], None, 0
    for spec in frames:
        place(holes, spec)
        now, seen = drawn(root)
        hidden = max(hidden, int((~seen).sum()))
        depth = (into_flat if flat else into_shell)(now[seen], spec).max()
        assert not bare or depth < 0.02, ('a lipid in sight stands in a hole', depth, spec)
        if before is not None:
            step = np.linalg.norm(now - before[0], axis=1)
            steps.append(step[seen & before[1]].max())
        before = now, seen
    return np.array(steps), hidden


THROWN = 0.12       # twice as far as it is from one lipid to the next


@pytest.mark.integration
def test_two_holes_grow_into_each_other_smoothly(scene):
    """No lipid is thrown as the two merge: each frame grows them by 0.01."""
    root, rest = sheet()
    holes = open_holes(root, 2)
    frames = [[((-0.5, 0.0, 0.0), r), ((0.5, 0.0, 0.0), r)]
              for r in np.arange(0.16, 0.9, 0.01)]
    steps, hidden = largest_steps(root, holes, frames)
    assert steps.max() < THROWN, (steps.max(), int(steps.argmax()))
    assert hidden < 0.1 * (into_flat(rest, frames[-1]) > 0).sum(), hidden


@pytest.mark.integration
def test_two_holes_in_a_vesicle_grow_into_each_other_smoothly(scene):
    root = build('SPHERE')
    rest = lipids(root)
    holes = open_holes(root, 2)
    frames = [[(on_shell(-30), r), (on_shell(30), r)]
              for r in np.arange(0.02, 0.8, 0.01)]
    steps, hidden = largest_steps(root, holes, frames)
    assert steps.max() < THROWN, (steps.max(), int(steps.argmax()))
    assert hidden < 0.1 * (into_shell(rest, frames[-1]) > 0).sum(), hidden


@pytest.mark.integration
def test_three_holes_close_in_on_an_island_smoothly(scene):
    """The lipids between them end up with nowhere to go."""
    root, rest = sheet()
    holes = open_holes(root, 3)
    frames = [[((0.0, 0.5, 0.0), r), ((-0.43, -0.25, 0.0), r), ((0.43, -0.25, 0.0), r)]
              for r in np.arange(0.16, 0.62, 0.01)]
    steps, hidden = largest_steps(root, holes, frames)
    assert steps.max() < THROWN, (steps.max(), int(steps.argmax()))
    assert hidden < 0.1 * (into_flat(rest, frames[-1]) > 0).sum(), hidden


@pytest.mark.integration
def test_a_hole_leaves_a_bigger_one_smoothly(scene):
    root, _ = sheet()
    holes = open_holes(root, 2)
    frames = [[((0.0, 0.0, 0.0), 0.7), ((x, 0.05, 0.0), 0.3)]
              for x in np.arange(0.0, 1.2, 0.02)]
    steps, _ = largest_steps(root, holes, frames)
    assert steps.max() < THROWN, (steps.max(), int(steps.argmax()))


@pytest.mark.integration
@pytest.mark.parametrize('beside', (None, 0.07, 0.8))
def test_a_moving_hole_throws_no_lipid(scene, beside):
    """The lipid right under a moving hole's center has to go round it one way or
    the other, so even one hole alone took some from one side of it to the other
    in a frame. Alone, over another, and close by another: each frame moves it by
    a third of a lipid."""
    root, _ = sheet()
    passing, standing = open_holes(root, 2)
    spot = ((500.0, 500.0, 500.0), R) if beside is None else ((0.0, 0.0, 0.0), R)
    frames = [[((x, beside or 0.07, 0.0), R), spot] for x in np.arange(-1.2, 1.2, 0.02)]
    steps, hidden = largest_steps(root, [passing, standing], frames)
    assert steps.max() < THROWN, (steps.max(), int(steps.argmax()))
    assert 0 < hidden < 30, hidden


@pytest.mark.integration
def test_a_hole_going_round_another_throws_no_lipid(scene):
    """The seam between the two sweeps past the lipids from every side."""
    root, _ = sheet()
    holes = open_holes(root, 2)
    frames = [[((0.0, 0.0, 0.0), R),
               ((0.38 * math.cos(a), 0.38 * math.sin(a), 0.0), 0.55)]
              for a in np.arange(0.0, math.tau, 0.02 / 0.38)]
    steps, hidden = largest_steps(root, holes, frames)
    assert steps.max() < THROWN, (steps.max(), int(steps.argmax()))
    assert hidden < 30, hidden


@pytest.mark.integration
def test_a_hole_going_round_another_on_a_vesicle_throws_no_lipid(scene):
    root = build('SPHERE')
    holes = open_holes(root, 2)
    frames = [[(on_shell(28.0, 0.05 * k), 0.45), ((0.0, 0.0, 1.0), 0.4)]
              for k in range(126)]
    steps, hidden = largest_steps(root, holes, frames)
    assert steps.max() < THROWN, (steps.max(), int(steps.argmax()))
    assert hidden < 30, hidden


@pytest.mark.integration
def test_a_hole_at_a_vesicles_middle_turns_no_lipid_round(scene):
    """As big as the vesicle, and passing through its very middle: there it faces
    no way at all, so it may not open one side in a frame."""
    root = build('SPHERE')
    hole, = open_holes(root, 1)
    frames = [[((0.0, 0.0, z), 1.0)] for z in np.arange(-0.0105, 0.011, 0.001)]
    steps, _ = largest_steps(root, [hole], frames, bare=False)
    assert steps.max() < THROWN, (steps.max(), int(steps.argmax()))


@pytest.mark.integration
def test_a_big_holes_rim_is_full(scene):
    """No ring of small lipids around it, as far as the eye tells: one lipid wide."""
    root, rest = sheet(size=100.0)
    hole, = open_holes(root, 1)
    place([hole], [((0.0, 0.0, 0.0), 3.0)])
    found = np.array(lipid_matrices(root))
    size = np.linalg.norm(found[:, :3, 0], axis=1)
    out = -into_flat(found[:, :3, 3], [((0.0, 0.0, 0.0), 3.0)])
    ring = (out > 0.03) & (out < 0.09)
    assert ring.sum() > 300, ring.sum()
    assert np.median(size[ring]) > 0.8 * np.median(size), np.median(size[ring])


@pytest.mark.integration
def test_a_big_hole_slides_without_throwing_a_lipid(scene):
    root, _ = sheet(size=100.0)
    hole, = open_holes(root, 1)
    frames = [[((x, 0.01, 0.0), 3.0)] for x in np.arange(0.0, 0.13, 0.02)]
    steps, _ = largest_steps(root, [hole], frames)
    assert steps.max() < THROWN, (steps.max(), int(steps.argmax()))


@pytest.mark.integration
@pytest.mark.parametrize('heights', ((1.7, 1.0), (0.5, 1.0)))
def test_a_protein_and_its_hole_come_to_a_vesicle_smoothly(scene, heights):
    """From outside, and from inside: the two are not measured alike on a shell."""
    root = build('SPHERE')
    hole, = open_holes(root, 1)
    field = _field('pb_field_with_hole', DOT, location=(500.0, 500.0, 500.0),
                   spacing=10.0 * (0.45 - 0.02))
    _scheduled()
    set_radius(hole, 0.45)
    before, steps = None, []
    for z in np.linspace(*heights, int(abs(heights[1] - heights[0]) / 0.01) + 1):
        hole.location = field.location = (0.0, 0.0, z)
        now, seen = drawn(root)
        if before is not None:
            step = np.linalg.norm(now - before[0], axis=1)
            steps.append(step[seen & before[1]].max())
        before = now, seen
    assert max(steps) < THROWN, (max(steps), int(np.argmax(steps)))


@pytest.mark.integration
@pytest.mark.parametrize('radius, apart, start, end', (
    (3.0, 2.5, 4.9, 4.4), (3.0, 1.2, 4.95, 4.6)))
def test_two_holes_come_over_a_sheets_edge_gently(scene, radius, apart, start, end):
    """They squeeze what is between them no sooner than they have a patch to squeeze
    it with."""
    root, _ = sheet()
    holes = open_holes(root, 2)
    frames = [[((x, apart, 0.0), radius), ((x, -apart, 0.0), radius)]
              for x in np.arange(start, end, -0.02)]
    steps, _ = largest_steps(root, holes, frames)
    assert steps.max() < THROWN, (steps.max(), int(steps.argmax()))


@pytest.mark.integration
def test_the_lipids_at_a_turned_sheets_edge_stay_within_it(scene):
    """Turned by its lattice, so that its edges run aslant."""
    root, flat = sheet()
    hole, = open_holes(root, 1)
    place([hole], [((500.0, 500.0, 500.0), R)])
    lattice = next(c for c in root.children if c.type == 'LATTICE')
    for p in lattice.data.points:
        x, y, z = p.co
        p.co_deform = ((x - y) * 0.7071, (x + y) * 0.7071, z)
    rest = lipids(root)
    surface = surface_of(root)
    reach = rest[:, 0].max()
    assert off_surface(surface, rest).max() < 0.2
    place([hole], [((reach - 0.25, 0.0, 0.0), 0.6)])
    where, seen = drawn(root)
    assert (np.linalg.norm(where - rest, axis=1) > 0.1).sum() > 20, 'it opened'
    # A leaflet stands 0.159 off the surface.
    assert off_surface(surface, where[seen]).max() < 0.2


@pytest.mark.integration
def test_the_lipids_at_a_sheets_edge_stay_within_it(scene):
    """A hole by the edge and one over it: nothing to see past it, and its line
    stays full."""
    root, rest = sheet()
    near, over = open_holes(root, 2)
    for spec in ([((1.45, 0.0, 0.0), R), ((500.0, 500.0, 500.0), R)],
                 [((1.85, 0.0, 0.0), R), ((-1.9, -1.9, 0.0), 0.6)]):
        place([near, over], spec)
        where, seen = drawn(root)
        past = (np.abs(where[seen][:, :2]) - 2.0).max()
        assert past < 0.04, past
        assert few(seen, 2 * (into_flat(rest, spec) > 0).sum()), (~seen).sum()


@pytest.mark.integration
def test_the_lipids_at_a_bowls_rim_stay_below_it(scene):
    root = build('HEMISPHERE')
    rest = lipids(root)
    hole, = open_holes(root, 1)
    place([hole], [((0.989, 0.0, -0.15), R)])
    where, seen = drawn(root)
    assert (np.linalg.norm(where - rest, axis=1) > 0.1).sum() > 20, 'it opened'
    assert where[seen][:, 2].max() < rest[:, 2].max() + 0.04


@pytest.mark.integration
@pytest.mark.parametrize('spot', [(2.4, 0.0, 0.0), (-2.3, 2.3, 0.0), (0.0, -2.36, 0.0)])
def test_a_hole_past_a_sheets_edge_moves_nothing(scene, spot):
    """The leaflets lose a disc of 0.356 to it, and it is farther off than that."""
    root, rest = sheet()
    hole, = open_holes(root, 1)
    place([hole], [(spot, R)])
    assert np.abs(lipids(root) - rest).max() < 1e-5


@pytest.mark.integration
@pytest.mark.parametrize('spot,radius', [((0.5, 0.0, 0.866), 0.6), ((0.0, 0.0, 1.0), 0.9),
                                         ((0.9, 0.0, 0.5), 0.4)])
def test_a_hole_above_a_bowls_rim_moves_nothing(scene, spot, radius):
    """Nothing of the bowl is inside it: the bowl is the lower half of a ball."""
    root = build('HEMISPHERE')
    rest = lipids(root)
    out = rest / radii(rest)[:, None]
    assert np.linalg.norm(out - spot, axis=1).min() > radius - 0.05
    hole, = open_holes(root, 1)
    place([hole], [(spot, radius)])
    assert np.abs(lipids(root) - rest).max() < 1e-5


@pytest.mark.integration
@pytest.mark.parametrize('x', (1.95, 1.99, 2.0, 2.01))
def test_a_hole_on_a_sheets_edge_takes_only_its_own_patch(scene, x):
    """The edge is whole on both sides of it."""
    root, rest = sheet()
    hole, = open_holes(root, 1)
    place([hole], [((x, 0.0, 0.0), R)])
    _, seen = drawn(root)
    along = (rest[:, 0] > 1.9) & (np.abs(rest[:, 1]) > R + 0.02)
    assert along.sum() > 80 and seen[along].all(), rest[along & ~seen]


@pytest.mark.integration
def test_a_hole_goes_over_a_sheets_edge_smoothly(scene):
    root, rest = sheet()
    hole, = open_holes(root, 1)
    frames = [[((x, 0.05, 0.0), R)] for x in np.arange(1.5, 2.5, 0.02)]
    steps, hidden = largest_steps(root, [hole], frames)
    assert steps.max() < THROWN, (steps.max(), int(steps.argmax()))
    assert steps[-1] < 1e-4, 'and it is gone'


@pytest.mark.integration
@pytest.mark.parametrize('radius', (R, 0.7))
def test_a_hole_goes_over_a_bowls_rim_smoothly(scene, radius):
    root = build('HEMISPHERE')
    hole, = open_holes(root, 1)
    frames = [[((math.cos(math.radians(a)), 0.0, math.sin(math.radians(a))), radius)]
              for a in np.arange(-30.0, 45.0, 1.0)]
    steps, hidden = largest_steps(root, [hole], frames)
    assert steps.max() < THROWN, (steps.max(), int(steps.argmax()))
    assert steps[-1] < 1e-4, 'and it is gone'


@pytest.mark.integration
@pytest.mark.parametrize('lift', (1.0, 3.0))
def test_holes_in_a_sloping_sheet_are_bare(scene, lift):
    """A sheet put on a slope, and holes near enough to push lipids at each other."""
    root, flat = sheet()
    holes = open_holes(root, 3)
    place(holes, [((500.0, 500.0, 500.0), R)] * 3)
    lattice = next(c for c in root.children if c.type == 'LATTICE')
    for p in lattice.data.points:
        x, y, z = p.co
        p.co_deform = (x, y, z + lift * x)
    rest = lipids(root)
    assert np.ptp(rest[:, 2]) > np.ptp(flat[:, 2]) + 0.4 * lift, 'it slopes'
    surface = surface_of(root)
    spec = [(np.array(surface.ray_cast(Vector((x, y, 20.0)), Vector((0, 0, -1)))[0]), R)
            for x, y in ((-0.3, 0.0), (0.3, 0.1), (0.0, 0.6))]
    place(holes, spec)
    where, seen = drawn(root)

    def into(points):
        return np.max([r - np.linalg.norm(points - c, axis=1) for c, r in spec], axis=0)
    displaced = (into(rest) > 0).sum()
    assert displaced > 100 and few(seen, displaced), ((~seen).sum(), displaced)
    assert into(where[seen]).max() < 0.02, into(where[seen]).max()


@pytest.mark.integration
def test_no_lipid_is_lost_over_a_fold(scene):
    """One pushed over a fold stands well off the faces beside it and is still not
    off the sheet: only past the sheet's open edge does it have to go."""
    root, _ = sheet()
    down = math.radians(85.0)
    for vertex in root.data.vertices:
        x, y, z = vertex.co
        if x > 0.0:
            vertex.co = (x * math.cos(down), y, z - x * math.sin(down))
    root.data.update()
    hole, = open_holes(root, 1)
    center = np.array((-0.85, 0.0, 0.0))
    place([hole], [((500.0, 500.0, 500.0), 1.0)])
    before, seen = drawn(root)
    assert seen.all()
    place([hole], [(tuple(center), 1.0)])
    now, seen = drawn(root)
    out = np.linalg.norm(now - center, axis=1)
    # Over the fold, clear of the hole and of the seam under its middle.
    over = ((now[:, 0] > -0.1) & (out > 1.03) & (np.linalg.norm(now - before, axis=1) > 0.05)
            & (np.linalg.norm(before - center, axis=1) > 0.4))
    assert over.sum() > 50
    assert seen[over].all(), int((over & ~seen).sum())
