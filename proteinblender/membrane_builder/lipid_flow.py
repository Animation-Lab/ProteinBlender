"""How a membrane's lipids make way for its holes and force fields.

Holes do not delete lipids, they shove them aside, the way a real membrane parts
around a pore. Every hole and every force field is a sphere, and the patch each
cuts out of the membrane has to end up bare, whichever others there are. The
centers and radii are read live, so moving or resizing one makes the lipids flow.

Everything here is a pure function of one frame: no simulation, nothing carried
over from the frame before, so scrubbing and rendering agree.

All the patches are opened together from nothing to full size in GROW_STEPS
steps, and at each step the lipids go with the flow:

* **Carried.** An opening patch carries the lipids around it outward so that they
  stay evenly spread. By area: with ``x`` a lipid's distance from the patch's
  middle, ``t`` the square of the patch's radius, and ``s`` the square of how far
  out it stirs (SPREAD times its radius in the end), opening from t to t' takes

      x'^2 = s - (s - x^2) (s - t') / (s - t)

  which is exact, so one patch alone gives the same whatever the number of steps.
  Nothing beyond s moves at all.
  Where several patches carry a lipid, it goes the sum of their ways, each by its
  own share of the ground it covers: what two have in common they carry between
  them, one that lies inside another, as a chain does in its protein, carries
  nothing, and copies of one another carry what one of them would.
* **Squeezed.** Between two rims closing in on each other the lipids are squeezed
  out sideways, as the liquid between two surfaces is. A rim pushes harder the
  nearer it is; the pushes of two facing rims cancel across the gap between them
  and add up along it. Rims that face the same way do not squeeze at all.
* **Cleared.** Whatever is inside a patch is put on its rim.

Toward the open edge of a sheet or a bowl a patch stirs no further than the edge,
in each direction by itself, so the edge keeps its line and the lipids between it
and a hole only stand closer. One whose middle is off the edge carries the less
the further off it is, and nothing once it is clear of the membrane.

Some lipids have no good way to go, and those shrink out of sight meanwhile:

* **Torn apart.** A lipid right under the middle of a patch goes out to the rim
  one way or the other, and as the middle moves past it, to the other side of the
  hole in a frame. So does one between two patches, pressed out of the gap this
  way or that. It cannot be helped: no placing of lipids around a hole that is
  decided by this frame alone is free of such a seam. But it can be told: lipids
  that started side by side there end far apart. Three probes a little beside each
  lipid go through the same flow, and it shrinks with how far they are torn from
  it, TORN times as far as they started. No lipid in sight goes much faster than
  that many times what pushes it. Round a patch more than 10 nm in radius it
  starts later, or the ring of smaller lipids around it would show.
* **Caught.** Three or more patches can close in on an island of lipids that has
  nowhere to go but across one of them, and where a membrane is bent sharply a
  lipid can come to stand in a sphere after all. Those shrink with how deep in it
  they are.
* **Off the edge.** A patch that overlaps the open edge pushes lipids past it.

Patches are measured by chords. A cap of a sphere has the area of a disc whose
radius is the chord from the cap's middle to its rim, so one formula serves the
sheet and the shell. On a shell each lipid keeps its own distance from the middle
and goes round a great circle; on a sheet it goes along the plane it lies in.

The nodes are built as small groups. Python pays for a node tree by the square of
its size, and the same nodes in one tree took several seconds each time one was
rebuilt.
"""

import math
from typing import Sequence, Tuple

import bpy

#: How far out a patch stirs the lipids around it, in its own radii. Nearer, and
#: they crowd; at 3 they end up an eighth closer together than they were.
SPREAD = 3.0
#: The steps all the patches are opened in.
GROW_STEPS = 8
#: How hard lipids are squeezed out from between two rims, how near a rim stops
#: pushing any harder (about a third of a lipid), how far from a rim it is felt, in
#: the patch's radii, and the most in one step.
SQUEEZE = 0.25
SQUEEZE_SOFTNESS = 0.02
SQUEEZE_REACH = 1.25
SQUEEZE_MOST = 0.15
#: The least a way out of one patch may agree with the way out of several
#: together (a cosine). Less, and the step is left to the ones that follow.
GRAZE = 0.2
#: How deep inside a sphere, and how far past the edge, a lipid has shrunk to nothing.
CAUGHT = 0.02
OFF_EDGE = 0.04
#: How far one patch sticks out of another that bars the way again.
WITHIN = 0.16
#: How far a lipid's surroundings are torn apart when it starts to shrink and when
#: it is gone, in times as far apart as they were, the least between the two (round a
#: wide patch it starts later), how far off they are felt, and what is left of a lipid
#: that is gone (a matrix of no size has no inverse).
TORN = (2.5, 6.0)
TORN_LEAST = 0.8
FEEL = 0.015
GONE = 0.001
#: The share of its sphere's size, or of its patch, at which what is on the membrane
#: of it tells in full on the others'.
LIVE = 0.25
#: How far from a shell's middle a pusher is aimed in full, in the shell's radii.
AIMED = 0.05
#: How far past its own rim a patch stirs at the least, in its radii, but no
#: farther than so much: where it stands across the membrane's open edge there may
#: be no room at all.
LEAST_REACH = 0.2
LEAST_REACH_MOST = 0.1
#: How straight ahead a wall has to be to count in full (a cosine), and how far
#: below a bowl's rim a patch's middle has to be for the rim to.
AHEAD = 0.12
BELOW_RIM = 0.14
#: How nearly alike two pushers count as one, in the smaller one's radii.
ALIKE = 0.1
#: The widest opening in a curved membrane, from its own axis to the rim. A
#: sphere that swallows a whole vesicle would otherwise send every lipid to the
#: single point opposite it.
MAX_CAP_ANGLE = math.radians(150.0)

FLOAT, VECTOR, BOOL, GEOMETRY = (
    "NodeSocketFloat", "NodeSocketVector", "NodeSocketBool",
    "NodeSocketGeometry")

#: What shape the membrane is, as every group that measures along it takes it: a
#: shell or a sheet, whether the shell is a bowl, and the corners of the sheet.
SURFACE = (("Curved", BOOL), ("Bowl", BOOL),
           ("Edge High", VECTOR), ("Edge Low", VECTOR))


class _Kit:
    """Adds nodes to one tree. Values are sockets to link or constants."""

    ROWS = 12

    def __init__(self, tree):
        self.tree = tree
        self.count = 0

    def node(self, kind, label, **settings):
        node = self.tree.nodes.new(kind)
        node.name = node.label = label
        node.location = (200 * (self.count // self.ROWS),
                         -180 * (self.count % self.ROWS))
        self.count += 1
        for key, value in settings.items():
            setattr(node, key, value)
        return node

    def feed(self, socket, value):
        if isinstance(value, bpy.types.NodeSocket):
            self.tree.links.new(value, socket)
        else:
            socket.default_value = value

    def math(self, operation, label, *values):
        node = self.node("ShaderNodeMath", label, operation=operation)
        for socket, value in zip(node.inputs, values):
            self.feed(socket, value)
        return node.outputs[0]

    def vector(self, operation, label, *values, scale=None):
        """A number for a length, a distance or a dot product, else a vector."""
        node = self.node("ShaderNodeVectorMath", label, operation=operation)
        for socket, value in zip(node.inputs, values):
            self.feed(socket, value)
        if scale is not None:
            self.feed(node.inputs["Scale"], scale)
        return node.outputs["Value" if operation in
                            {"LENGTH", "DISTANCE", "DOT_PRODUCT"} else "Vector"]

    def choose(self, kind, label, condition, if_false, if_true):
        node = self.node("GeometryNodeSwitch", label, input_type=kind)
        self.feed(node.inputs[0], condition)
        self.feed(node.inputs["False"], if_false)
        self.feed(node.inputs["True"], if_true)
        return node.outputs[0]

    def position(self):
        return self.node("GeometryNodeInputPosition", "Here").outputs[0]

    @staticmethod
    def typed(sockets, name, kind):
        """The socket of that type, of several that share the name."""
        return next(s for s in sockets if s.name == name and s.type == kind)

    def group(self, tree, label, **values):
        node = self.node("GeometryNodeGroup", label, node_tree=tree)
        for name, value in values.items():
            self.feed(node.inputs[name.replace("_", " ")], value)
        return node.outputs

    def smooth(self, label, value, off, on):
        """0 where ``value`` is ``off`` and 1 where it is ``on``, smooth between."""
        step = self.node("ShaderNodeMapRange", label, interpolation_type="SMOOTHSTEP")
        for socket, given in (("Value", value), ("From Min", off), ("From Max", on),
                              ("To Min", 0.0), ("To Max", 1.0)):
            self.feed(step.inputs[socket], given)
        return step.outputs["Result"]

    def total(self, label, terms, operation="ADD"):
        result = terms[0]
        add = self.vector if result.type == 'VECTOR' else self.math
        for k, term in enumerate(terms[1:]):
            result = add(operation, f"{label} {k}", result, term)
        return result


def _group(name, takes, gives, fill):
    """A node group, filled by ``fill(kit, inputs)`` with a dict of outputs."""
    tree = bpy.data.node_groups.new(name, "GeometryNodeTree")
    for label, kind in gives:
        tree.interface.new_socket(name=label, in_out="OUTPUT", socket_type=kind)
    for label, kind in takes:
        tree.interface.new_socket(name=label, in_out="INPUT", socket_type=kind)
    kit = _Kit(tree)
    inputs = tree.nodes.new("NodeGroupInput")
    inputs.location = (-250, 0)
    outputs = tree.nodes.new("NodeGroupOutput")
    for label, value in fill(kit, inputs.outputs).items():
        kit.feed(outputs.inputs[label], value)
    outputs.location = (200 * (kit.count // kit.ROWS + 1), 0)
    return tree


# ==========================================================================
# The geometry of one patch
# ==========================================================================

def _shell(kit):
    """The lipid's place, its distance from the middle of a shell, and the
    direction it lies in from there."""
    place = kit.position()
    return (place, kit.vector("LENGTH", "Depth", place),
            kit.vector("NORMALIZE", "Outward", place))


def _away(kit, curved, center):
    """How far the lipid is from a patch's middle, squared, and which way leads
    away from it along the membrane."""
    place, depth, outward = _shell(kit)
    across = kit.vector("SUBTRACT", "Across", place, center)
    # From the two directions and not from two nearly equal points: a pusher at
    # the shell's middle has none, and gives exactly no way instead of a unit
    # vector of rounding noise.
    turn = kit.vector("SUBTRACT", "Turn", outward,
                      kit.vector("NORMALIZE", "Toward", center))
    turn_sq = kit.vector("DOT_PRODUCT", "Turn Squared", turn, turn)
    level = kit.vector("SUBTRACT", "Level", turn, kit.vector(
        "SCALE", "Rise", outward,
        scale=kit.math("MULTIPLY", "Half Turn", turn_sq, 0.5)))
    away_sq = kit.choose(
        "FLOAT", "Away Squared", curved,
        kit.vector("DOT_PRODUCT", "Sheet Squared", across, across),
        kit.math("MULTIPLY", "Shell Squared", turn_sq,
                 kit.math("MULTIPLY", "Depth Squared", depth, depth)))
    way = kit.choose("VECTOR", "Way", curved,
                     kit.vector("NORMALIZE", "Sheet Way", across),
                     kit.vector("NORMALIZE", "Shell Way", level))
    return away_sq, way, depth


def _reach(kit, takes, center, room, carry, way, depth):
    """How far out a patch stirs toward this lipid, squared."""
    wide = kit.math("MULTIPLY", "Wide", carry, SPREAD * SPREAD)

    # A sheet: no further than its edge in this direction. Only the walls ahead
    # count, so each axis has one, and one straight to the side is nowhere near.
    walls = []
    way_xyz = kit.node("ShaderNodeSeparateXYZ", "Way Parts")
    kit.feed(way_xyz.inputs[0], way)
    for side, sign in (("High", 1.0), ("Low", -1.0)):
        room_to = kit.node("ShaderNodeSeparateXYZ", f"To {side}")
        kit.feed(room_to.inputs[0], kit.vector(
            "SUBTRACT", f"Wall {side}", takes[f"Edge {side}"], center))
        for axis in "XY":
            ahead = kit.math("MULTIPLY", f"Ahead {side} {axis}",
                             way_xyz.outputs[axis], sign)
            gap = kit.math("MAXIMUM", f"Gap {side} {axis}", kit.math(
                "MULTIPLY", f"Gap Raw {side} {axis}", room_to.outputs[axis], sign), 0.0)
            wall = kit.math("DIVIDE", f"Wall Far {side} {axis}", gap, kit.math(
                "MAXIMUM", f"Ahead Safe {side} {axis}", ahead, 1e-6))
            wall = kit.math("MINIMUM", f"Wall Near {side} {axis}", wide, kit.math(
                "MULTIPLY", f"Wall Squared {side} {axis}", wall, wall))
            # A wall behind is no wall, though the patch's middle be on it.
            walls.append(kit.math(
                "ADD", f"Wall Reach {side} {axis}", wide, kit.math(
                    "MULTIPLY", f"Wall Less {side} {axis}",
                    kit.smooth(f"Faced {side} {axis}", ahead, 0.0, AHEAD),
                    kit.math("SUBTRACT", f"Wall Less Raw {side} {axis}", wall, wide))))
    on_sheet = kit.total("Reach Sheet", walls, "MINIMUM")

    # A shell: no further than the point opposite. A bowl: than its rim, where
    # the great circle through the patch's middle and this lipid comes up to it.
    depth_sq = kit.math("MULTIPLY", "Depth Squared Too", depth, depth)
    furthest = kit.math("MULTIPLY", "Furthest", depth_sq, 3.996)
    toward = kit.vector("NORMALIZE", "Toward Patch", center)
    place = kit.vector("NORMALIZE", "Place Outward", kit.position())
    off_axis = kit.vector("NORMALIZE", "Off Axis", kit.vector(
        "SUBTRACT", "Off Axis Raw", place, kit.vector(
            "SCALE", "On Axis", toward,
            scale=kit.vector("DOT_PRODUCT", "Over", place, toward))))
    parts = [kit.node("ShaderNodeSeparateXYZ", label) for label in ("Down", "Up")]
    kit.feed(parts[0].inputs[0], toward)
    kit.feed(parts[1].inputs[0], off_axis)
    below = kit.math("MAXIMUM", "Below", kit.math(
        "MULTIPLY", "Below Raw", parts[0].outputs["Z"], -1.0), 1e-6)
    half = kit.math("SINE", "Rim Half", kit.math("MULTIPLY", "Rim Angle Half", kit.math(
        "ARCTAN2", "Rim Angle", below, parts[1].outputs["Z"]), 0.5))
    bowl = kit.math("MULTIPLY", "Rim Chord", depth_sq, kit.math(
        "MULTIPLY", "Rim Scale", kit.math("MULTIPLY", "Rim Sq", half, half), 4.0))
    bowl = kit.math("MINIMUM", "Rim Near", bowl, wide)
    # From above the rim it leads down into the bowl, and the rim is no limit.
    bowl = kit.math("ADD", "Rim Ahead", bowl, kit.math(
        "MULTIPLY", "Rim Behind",
        kit.smooth("From Above", parts[0].outputs["Z"], -BELOW_RIM, 0.0),
        kit.math("SUBTRACT", "Rim To Wide", wide, bowl)))
    on_shell = kit.math("MINIMUM", "Reach Shell", wide, kit.choose(
        "FLOAT", "Reach Bowl", takes["Bowl"], furthest, bowl))

    rim = kit.math("SQRT", "Rim Radius", room)
    least = kit.math("ADD", "Least Radius", rim, kit.math(
        "MINIMUM", "Least Past", LEAST_REACH_MOST,
        kit.math("MULTIPLY", "Least Past Raw", rim, LEAST_REACH)))
    reach = kit.math("MAXIMUM", "Reach Least", kit.choose(
        "FLOAT", "Reach Raw", takes["Curved"], on_sheet, on_shell),
        kit.math("MULTIPLY", "Least", least, least))
    return kit.choose("FLOAT", "Reach", takes["Curved"], reach,
                      kit.math("MINIMUM", "Reach Round", reach, furthest))


def _along(kit, curved, depth, chord_sq, label):
    """The distance along the membrane that a chord spans."""
    chord = kit.math("SQRT", f"{label} Chord", chord_sq)
    twice = kit.math("MULTIPLY", f"{label} Twice", depth, 2.0)
    arc = kit.math("MULTIPLY", f"{label} Arc", twice, kit.math(
        "ARCSINE", f"{label} Half Angle",
        kit.math("DIVIDE", f"{label} Sine", chord, twice)))
    return kit.choose("FLOAT", f"{label} Along", curved, chord, arc)


def _cut(kit, curved, depth, away_sq, room, label):
    """How far it is along the membrane to the rim, for a lipid inside."""
    inside = kit.math("MINIMUM", f"{label} Inside", away_sq, room)
    return kit.math("MAXIMUM", f"{label} Cut", kit.math(
        "SUBTRACT", f"{label} Cut Raw",
        _along(kit, curved, depth, room, f"{label} Rim"),
        _along(kit, curved, depth, inside, f"{label} In")), 0.0)


# ==========================================================================
# The groups
# ==========================================================================

def _room_group(name):
    """What a pusher's sphere cuts out of the membrane: where the patch's middle
    is, and the square of its radius, measured as a chord. Nothing if the sphere
    does not get that far."""
    def fill(kit, takes):
        place, depth, _outward = _shell(kit)
        center, radius = takes["Center"], takes["Radius"]
        radius_sq = kit.math("MULTIPLY", "Radius Squared", radius, radius)

        # A sheet: each lipid takes it for the plane it lies in. The sphere meets
        # that in a circle, whose middle is straight below the sphere's.
        level = kit.vector("NORMALIZE", "Up", takes["Normal"])
        rise = kit.vector("DOT_PRODUCT", "Rise", level,
                          kit.vector("SUBTRACT", "To Center", center, place))
        gap = kit.math("SUBTRACT", "Gap", rise, takes["Sheet Offset"])
        disc = kit.math("SUBTRACT", "Disc", radius_sq,
                        kit.math("MULTIPLY", "Gap Squared", gap, gap))
        center = kit.choose("VECTOR", "Middle", takes["Curved"], kit.vector(
            "SUBTRACT", "Foot", center,
            kit.vector("SCALE", "Risen", level, scale=rise)), center)

        # A shell: a sphere of radius R about a point h from the middle of a
        # shell of radius p meets it in a circle, a chord c from the point
        # nearest the sphere, with c^2 = (R^2 - (p - h)^2) p / h. Measured on
        # the shell the lipids are on, depth from the middle: (depth / p)^2 of
        # that. One that stops short of the shell, as one at the middle does,
        # comes out negative.
        shell = kit.math("MAXIMUM", "Shell", kit.math(
            "ADD", "Leaflet", depth, takes["Shell Offset"]),
            kit.math("MULTIPLY", "Shell Least", depth, 0.05))
        height = kit.vector("LENGTH", "Height", center)
        short = kit.math("SUBTRACT", "Short", shell, height)
        met = kit.math("SUBTRACT", "Met", radius_sq,
                       kit.math("MULTIPLY", "Short Squared", short, short))
        depth_sq = kit.math("MULTIPLY", "Depth Squared", depth, depth)
        lean = kit.math("DIVIDE", "Lean", depth_sq, kit.math(
            "MAXIMUM", "Lean Safe",
            kit.math("MULTIPLY", "Shell Height", shell, height), 1e-9))
        widest = kit.math("MULTIPLY", "Widest", depth_sq,
                          2.0 * (1.0 - math.cos(MAX_CAP_ANGLE)))
        cap = kit.math("MINIMUM", "Cap",
                       kit.math("MULTIPLY", "Cap Raw", met, lean), widest)
        # At the very middle a sphere has no direction, so no patch either.
        # The patch's radius comes on with how far off the middle it is.
        aimed = kit.math("MINIMUM", "Aimed", 1.0, kit.math(
            "DIVIDE", "Aim", height, kit.math(
                "MAXIMUM", "Aim Safe",
                kit.math("MULTIPLY", "Aim Full", depth, AIMED), 1e-9)))
        cap = kit.math("MULTIPLY", "Cap Aimed", cap,
                       kit.math("MULTIPLY", "Aimed Squared", aimed, aimed))

        room = kit.math("MAXIMUM", "Room Whole", kit.choose(
            "FLOAT", "Room Raw", takes["Curved"], disc, cap), 0.0)
        room = kit.math("MULTIPLY", "Room On", room, takes["Enabled"])

        # How far its middle is off the membrane, squared.
        outside = kit.vector("SUBTRACT", "Outside", center, kit.vector(
            "MINIMUM", "Not Above", takes["Edge High"],
            kit.vector("MAXIMUM", "Not Below", takes["Edge Low"], center)))
        outside = kit.vector("MULTIPLY", "Outside Level", outside, (1.0, 1.0, 0.0))
        toward = kit.node("ShaderNodeSeparateXYZ", "Toward Parts")
        kit.feed(toward.inputs[0], kit.vector("NORMALIZE", "Toward Center", center))
        level = kit.vector("LENGTH", "Level", kit.vector(
            "MULTIPLY", "Level Raw",
            kit.vector("NORMALIZE", "Toward Again", center), (1.0, 1.0, 0.0)))
        over_rim = kit.math("MULTIPLY", "Over Rim", kit.math(
            "MULTIPLY", "Over Bowl", takes["Bowl"], kit.math(
                "GREATER_THAN", "Over", toward.outputs["Z"], 0.0)),
            kit.math("MULTIPLY", "Over Rim Squared", depth_sq, kit.math(
                "MULTIPLY", "Over Rim Twice", kit.math(
                    "SUBTRACT", "Over Rim Raw", 1.0, level), 2.0)))
        carry = kit.math("MAXIMUM", "Carry", kit.math(
            "SUBTRACT", "Carry Raw", room, kit.choose(
                "FLOAT", "Off Membrane", takes["Curved"],
                kit.vector("DOT_PRODUCT", "Outside Squared", outside, outside),
                over_rim)), 0.0)
        room = kit.math("MULTIPLY", "Room", room, kit.math(
            "GREATER_THAN", "Touches", carry, 0.0))

        away_sq, way, _depth = _away(kit, takes["Curved"], center)
        return {
            "Middle": center, "Room": room, "Carry": carry,
            # Above nothing where this patch stirs the lipid.
            "Stirs": kit.math("SUBTRACT", "Stirs", _reach(
                kit, takes, center, room, carry, way, depth), away_sq),
        }

    return _group(name, (*SURFACE, ("Normal", VECTOR), ("Enabled", BOOL),
                         ("Center", VECTOR), ("Radius", FLOAT),
                         ("Sheet Offset", FLOAT), ("Shell Offset", FLOAT)),
                  (("Middle", VECTOR), ("Room", FLOAT), ("Carry", FLOAT),
                   ("Stirs", FLOAT)), fill)


def _within_group(name):
    """Two pushers, and how much each has to say beside the other: where they share
    what they have in common (``Less``), how far each is spared from barring the way
    (``Spared``, if its ``Counts``), and how many times it is there at all, the other
    being one and the same (``Times``). The last two are added to what they came to
    with the pushers before. The spheres are asked and not their patches, so that is
    the same for every lipid but for how much of the other there is (``Live``)."""
    def fill(kit, takes):
        apart = kit.vector("DISTANCE", "Apart", takes["Center A"], takes["Center B"])
        wide, stands_out = {}, {}
        for which in "AB":
            wide[which] = kit.math("MULTIPLY", f"Wide {which}", kit.math(
                "ABSOLUTE", f"Size {which}", takes[f"Radius {which}"]),
                takes[f"Enabled {which}"])
        for which, other in ("AB", "BA"):
            stands_out[which] = kit.math("MAXIMUM", f"Out {which}", kit.math(
                "SUBTRACT", f"Out Raw {which}", kit.math(
                    "ADD", f"Far Side {which}", apart, wide[which]), wide[other]), 0.0)
        both = kit.math("ADD", "Both", kit.math(
            "ADD", "Both Out", stands_out["A"], stands_out["B"]), 1e-6)
        # How much of the smaller one lies in the other: a chord's worth of the
        # lens they share, right at both ends and smooth between.
        smaller = kit.math("MINIMUM", "Smaller Of", wide["A"], wide["B"])
        into = kit.math("MINIMUM", "Into", kit.math("MAXIMUM", "Into Raw", kit.math(
            "DIVIDE", "Into Part", kit.math("SUBTRACT", "Overlap", kit.math(
                "ADD", "Reach", wide["A"], wide["B"]), apart),
            kit.math("MAXIMUM", "Across", kit.math(
                "MULTIPLY", "Across Raw", smaller, 2.0), 1e-9)), 0.0), 1.0)
        lens = kit.math("MULTIPLY", "Lens", kit.math("MULTIPLY", "Into Squared", into, into),
                        kit.math("SUBTRACT", "Lens Left", 2.0, into))
        gives = {}
        for which, other in ("AB", "BA"):
            part = kit.math("DIVIDE", f"Part {which}", smaller, kit.math(
                "MAXIMUM", f"Wide Safe {which}", wide[which], 1e-9))
            shared = kit.math("MULTIPLY", f"Shared {which}", lens, kit.math(
                "MULTIPLY", f"Part Squared {which}", part, part))
            gives[f"Less {which}"] = kit.math(
                "MULTIPLY", f"Less {which}",
                kit.math("DIVIDE", f"Shared Part {which}", shared, kit.math(
                    "SUBTRACT", f"Shared Left {which}", 2.0, shared)),
                kit.math("DIVIDE", f"Ratio {which}",
                         kit.math("ADD", f"Out Safe {other}", stands_out[other], 1e-6),
                         kit.math("ADD", f"Out Safe {which}", stands_out[which], 1e-6)))
            lies_in = kit.math("MULTIPLY", f"Lies In {which}", lens, kit.smooth(
                f"Sticks Out {which}", stands_out[which], WITHIN, 0.0))
            spared = kit.math("MULTIPLY", f"Spared Full {which}", lies_in, kit.math(
                "MAXIMUM", f"Smaller {which}", kit.math(
                    "SUBTRACT", f"Smaller Raw {which}", 1.0, kit.math(
                        "DIVIDE", f"Smaller Part {which}", kit.math(
                            # Copies of one another bar the way alike.
                            "ADD", f"Twice Safe {which}", kit.math(
                                "MULTIPLY", f"Twice {which}",
                                stands_out[which], 2.0), 1e-6),
                        both)), 0.0))
            gives[f"Spared {which}"] = kit.math(
                "MAXIMUM", f"Spared {which}", takes[f"Spared {which}"], kit.math(
                    "MULTIPLY", f"Spared Here {which}",
                    kit.math("MULTIPLY", f"Spared Counts {which}",
                             spared, takes[f"Counts {which}"]), takes[f"Live {other}"]))
        more = kit.math("MAXIMUM", "Out More", stands_out["A"], stands_out["B"])
        same = kit.math("MULTIPLY", "Same", kit.smooth("Same Place", kit.math(
            "DIVIDE", "Unlike", more, kit.math("MAXIMUM", "Alike", kit.math(
                "MULTIPLY", "Alike Raw", smaller, ALIKE), 1e-9)), 1.0, 0.0),
            # One that lies inside the other is not.
            kit.math("DIVIDE", "Same Size",
                     kit.math("ADD", "Out Less Safe", kit.math(
                         "MINIMUM", "Out Less", stands_out["A"], stands_out["B"]), 1e-6),
                     kit.math("ADD", "Out More Safe", more, 1e-6)))
        for which, other in ("AB", "BA"):
            gives[f"Times {which}"] = kit.math(
                "MULTIPLY_ADD", f"Times {which}", same, takes[f"Live {other}"],
                takes[f"Times {which}"])
        return gives

    each_takes = (("Center", VECTOR), ("Radius", FLOAT), ("Enabled", BOOL), ("Live", FLOAT),
                  ("Counts", FLOAT), ("Times", FLOAT), ("Spared", FLOAT))
    each_gives = ("Less", "Times", "Spared")
    return _group(
        name, [(f"{part} {which}", kind) for which in "AB" for part, kind in each_takes],
        [(f"{part} {which}", FLOAT) for which in "AB" for part in each_gives], fill)


def _open_group(name):
    """One patch opening from ``Before`` to ``After`` (shares of its room): how
    it carries a lipid, how its rim presses on it, and how deep inside it is."""
    def fill(kit, takes):
        curved, room = takes["Curved"], takes["Room"]
        center, carry = takes["Center"], takes["Carry"]
        away_sq, way, depth = _away(kit, curved, center)
        reach = _reach(kit, takes, center, room, carry, way, depth)
        before = kit.math("MULTIPLY", "Before", carry, takes["Before"])
        after = kit.math("MULTIPLY", "After", carry, takes["After"])
        rim_sq = kit.math("MULTIPLY", "Rim Squared", room, takes["After"])

        held = kit.math("MINIMUM", "Held", away_sq, reach)
        shrink = kit.math("DIVIDE", "Shrink",
                          kit.math("SUBTRACT", "Left After", reach, after),
                          kit.math("SUBTRACT", "Left Before", reach, before))
        landed = kit.math("SUBTRACT", "Landed", reach, kit.math(
            "MULTIPLY", "Left", kit.math("SUBTRACT", "Left Now", reach, held),
            shrink))
        gone = kit.math("MAXIMUM", "Gone", kit.math(
            "SUBTRACT", "Gone Raw",
            _along(kit, curved, depth, landed, "To"),
            _along(kit, curved, depth, held, "From")), 0.0)
        pull = kit.math("MULTIPLY", "Pull", gone, takes["Say"])

        chord = kit.math("SQRT", "Chord", away_sq)
        rim = kit.math("SQRT", "Rim", rim_sq)
        clear = kit.math("MAXIMUM", "Clear", kit.math(
            "SUBTRACT", "Clear Raw", chord, rim), 0.0)
        # It is felt no farther than this patch stirs.
        felt = kit.math("MINIMUM", "Felt", kit.math(
            "MULTIPLY", "Felt Raw", kit.math("SQRT", "Carried", carry), SQUEEZE_REACH),
            kit.math("SUBTRACT", "Stirred Past", kit.math("SQRT", "Stirred To", reach), rim))
        near = kit.math("MAXIMUM", "Near", kit.math(
            "SUBTRACT", "Near Raw", 1.0, kit.math(
                "DIVIDE", "Near Part", clear,
                kit.math("MAXIMUM", "Felt Safe", felt, 1e-6))), 0.0)
        # A rim pushes nothing at the middle of its own patch, where its way turns.
        from_middle = kit.math("MINIMUM", "From Middle", kit.math(
            "DIVIDE", "From Middle Raw", chord, kit.math(
                "MAXIMUM", "Half Rim", kit.math("MULTIPLY", "Half Rim Raw", rim, 0.5),
                1e-6)), 1.0)
        # Nor does one that only just reaches over the membrane's open edge.
        over_edge = kit.math("MINIMUM", "Over Edge", 1.0, kit.math(
            "DIVIDE", "Over Edge Raw", carry, kit.math(
                "MAXIMUM", "Over Edge Safe",
                kit.math("MULTIPLY", "Over Edge Full", room, LIVE), 1e-9)))
        fade = kit.math("MULTIPLY", "Fade", kit.math(
            "MULTIPLY", "Near Squared", near, near),
            kit.math("MULTIPLY", "Held Back", from_middle, over_edge))
        press = kit.math("MULTIPLY", "Press", takes["Say"], kit.math(
            "SQRT", "Press Whole", kit.math("MULTIPLY", "Press Faded", fade, kit.math(
                "DIVIDE", "Press Raw",
                kit.math("SUBTRACT", "Growth", after, before),
                kit.math("ADD", "Softened", clear, SQUEEZE_SOFTNESS)))))

        cut = _cut(kit, curved, depth, away_sq, rim_sq, "After")
        return {
            "Way": way, "Press": press,
            "Cut": kit.math("MULTIPLY", "Cut", cut, takes["Bars"]),
            "Pull Way": kit.vector("SCALE", "Pull Way", way, scale=pull),
            "Press Way": kit.vector("SCALE", "Press Way", way, scale=press),
            "Cut Way": kit.vector("SCALE", "Cut Way", way, scale=kit.math(
                "MULTIPLY", "Cut Told", cut, takes["Say"])),
        }

    return _group(name, (*SURFACE, ("Center", VECTOR), ("Room", FLOAT),
                         ("Carry", FLOAT), ("Say", FLOAT), ("Bars", FLOAT),
                         ("Before", FLOAT), ("After", FLOAT)),
                  (("Way", VECTOR), ("Pull Way", VECTOR),
                   ("Press", FLOAT), ("Press Way", VECTOR),
                   ("Cut", FLOAT), ("Cut Way", VECTOR)), fill)


def _squeeze_group(name):
    """How hard one rim's push tells, given what all of them come to."""
    def fill(kit, takes):
        against = kit.math("SUBTRACT", "Against", takes["All"], kit.vector(
            "DOT_PRODUCT", "With", takes["Way"], takes["Net"]))
        return {"Squeeze": kit.vector("SCALE", "Squeeze", takes["Way"],
                                      scale=kit.math("MULTIPLY", "By",
                                                     takes["Press"], against))}

    return _group(name, (("Way", VECTOR), ("Press", FLOAT), ("All", FLOAT),
                         ("Net", VECTOR)), (("Squeeze", VECTOR),), fill)


def _need_group(name):
    """How far to go in the direction ``Out`` to be clear of one patch."""
    def fill(kit, takes):
        agree = kit.vector("DOT_PRODUCT", "Agree", takes["Way"], takes["Out"])
        need = kit.math("DIVIDE", "Need Raw", takes["Cut"],
                        kit.math("MAXIMUM", "Agree Safe", agree, GRAZE))
        return {"Need": kit.math("MULTIPLY", "Need", need, kit.math(
            "GREATER_THAN", "Agrees", agree, GRAZE))}

    return _group(name, (("Way", VECTOR), ("Cut", FLOAT), ("Out", VECTOR)),
                  (("Need", FLOAT),), fill)


def _slide_group(name):
    """Move the stirred points on by a vector along the membrane."""
    def fill(kit, takes):
        place, depth, _outward = _shell(kit)
        by = takes["By"]
        angle = kit.math("DIVIDE", "Angle",
                         kit.vector("LENGTH", "Length", by),
                         kit.math("MAXIMUM", "Depth Safe", depth, 1e-6))
        onward = kit.vector(
            "SCALE", "Onward", kit.vector("NORMALIZE", "Heading", by),
            scale=kit.math("MULTIPLY", "Ahead", depth,
                           kit.math("SINE", "Sine", angle)))
        stay = kit.vector("SCALE", "Stay", place,
                          scale=kit.math("COSINE", "Cosine", angle))
        step = kit.node("GeometryNodeSetPosition", "Slide")
        kit.feed(step.inputs["Geometry"], takes["Geometry"])
        kit.feed(step.inputs["Selection"], takes["Selection"])
        kit.feed(step.inputs["Position"], kit.choose(
            "VECTOR", "To", takes["Curved"],
            kit.vector("ADD", "Straight", place, by),
            kit.vector("ADD", "Round", stay, onward)))
        return {"Geometry": step.outputs["Geometry"]}

    return _group(name, (("Geometry", GEOMETRY), ("Selection", BOOL),
                         ("Curved", BOOL), ("By", VECTOR)),
                  (("Geometry", GEOMETRY),), fill)


# ==========================================================================
# All together
# ==========================================================================

def build_make_way_group(name: str, pushers: Sequence[Tuple[str, bool]]
                         ) -> bpy.types.GeometryNodeTree:
    """The group that moves a leaflet's points out of every pusher.

    ``pushers`` is ``(label, each_leaflet)`` for each. The group takes, for each,
    ``<label> Enabled``, ``<label> Center`` and ``<label> Radius``. On a shell a
    pusher that is ``each_leaflet`` is measured against the leaflet itself, so a
    protein resting on the outside of a vesicle parts the leaflet it touches;
    otherwise against the middle of the bilayer, so a hole goes straight through
    both. On a sheet both always were, and are, measured at the leaflet.

    ``Normal`` is the live one of a sheet where each lipid starts.

    Gives the points, as ``Start`` where each of them was, and as ``Size`` how big
    each is left: 1, or less (even below 0) where it was torn off.
    """
    room_tree = _room_group(f"{name} Room")
    open_tree = _open_group(f"{name} Open")
    squeeze_tree = _squeeze_group(f"{name} Squeeze")
    need_tree = _need_group(f"{name} Need")
    slide_tree = _slide_group(f"{name} Slide")
    within_tree = _within_group(f"{name} Within") if len(pushers) > 1 else None

    def fill(kit, takes):
        curved = takes["Curved"]
        surface = {label.replace(" ", "_"): takes[label] for label, _kind in SURFACE}
        record = kit.node("GeometryNodeCaptureAttribute", "Record", domain="POINT")
        record.capture_items.new("VECTOR", "start")
        record.capture_items.new("FLOAT", "stirs")
        record.capture_items.new("FLOAT", "widest")
        kit.feed(record.inputs["Geometry"], takes["Geometry"])
        kit.feed(record.inputs["start"], kit.position())

        slots, stirs, live, rooms = [], [], [], []
        for label, each_leaflet in pushers:
            made = kit.group(
                room_tree, f"Room {label}", **surface, Normal=takes["Normal"],
                Enabled=takes[f"{label} Enabled"], Center=takes[f"{label} Center"],
                Radius=takes[f"{label} Radius"],
                Sheet_Offset=takes["Leaflet Offset"],
                Shell_Offset=takes["Leaflet Offset"] if each_leaflet else 0.0)
            record.capture_items.new("VECTOR", f"middle {label}")
            kit.feed(record.inputs[f"middle {label}"], made["Middle"])
            record.capture_items.new("FLOAT", f"room {label}")
            kit.feed(record.inputs[f"room {label}"], made["Room"])
            record.capture_items.new("FLOAT", f"carry {label}")
            kit.feed(record.inputs[f"carry {label}"], made["Carry"])
            stirs.append(made["Stirs"])
            rooms.append(kit.math("MULTIPLY", f"Room Here {label}", made["Room"],
                                  kit.math("GREATER_THAN", f"Stirs {label}",
                                           made["Stirs"], 0.0)))
            # One that only just gets to this leaflet tells little on the others.
            full = kit.math("MULTIPLY", f"Full {label}", kit.math(
                "MULTIPLY", f"Sphere {label}", takes[f"{label} Radius"],
                takes[f"{label} Radius"]), LIVE)
            live.append(kit.math("MINIMUM", f"Live {label}", 1.0, kit.math(
                "DIVIDE", f"Live Raw {label}", made["Carry"],
                kit.math("MAXIMUM", f"Full Safe {label}", full, 1e-9))))
            slots.append(dict(Center=record.outputs[f"middle {label}"],
                              Room=record.outputs[f"room {label}"],
                              Carry=record.outputs[f"carry {label}"]))
        kit.feed(record.inputs["stirs"], kit.total("Stirs", stirs, "MAXIMUM"))
        # The radius of the widest patch that stirs it, but a 10 nm one's at least.
        kit.feed(record.inputs["widest"], kit.math("MAXIMUM", "Widest Radius", 1.0, kit.math(
            "SQRT", "Widest Root", kit.total("Widest", rooms, "MAXIMUM"))))
        stirred = kit.math("GREATER_THAN", "Stirred", record.outputs["stirs"], 0.0)

        # ---- How much each has to say, beside the others ----
        less = [[] for _ in pushers]
        times, spared = [1.0] * len(pushers), [0.0] * len(pushers)
        # On a shell a hole and a force field are not measured alike: what a force
        # field leaves of a hole it holds, the hole has to take.
        alike = kit.math("SUBTRACT", "Alike", 1.0, curved)
        for a, (one, one_each) in enumerate(pushers):
            for b, (two, two_each) in enumerate(pushers[:a]):
                takes_in = {
                    f"{part}_{which}": takes[f"{label} {part}"]
                    for part in ("Center", "Radius", "Enabled")
                    for which, label in (("A", one), ("B", two))}
                for which, k, each, other_each in (("A", a, one_each, two_each),
                                                   ("B", b, two_each, one_each)):
                    takes_in[f"Live_{which}"] = live[k]
                    takes_in[f"Counts_{which}"] = alike if other_each and not each else 1.0
                    takes_in[f"Times_{which}"] = times[k]
                    takes_in[f"Spared_{which}"] = spared[k]
                pair = kit.group(within_tree, f"Within {one} {two}", **takes_in)
                for which, k, j in (("A", a, b), ("B", b, a)):
                    less[k].append((j, pair[f"Less {which}"]))
                    times[k], spared[k] = pair[f"Times {which}"], pair[f"Spared {which}"]
        # Each of several that are one and the same has its part of one's say, and
        # one that has no patch of its own has none.
        bars, once, tells = list(spared), list(live), list(live)
        if len(pushers) > 1:
            for k in range(len(pushers)):
                bars[k] = kit.math("SUBTRACT", f"Bars {k}", 1.0, spared[k])
                once[k] = kit.math("DIVIDE", f"Once {k}", live[k], times[k])
                tells[k] = kit.math("MULTIPLY", f"Tells {k}", once[k], bars[k])
        for k, slot in enumerate(slots):
            slot["Say"] = slot["Bars"] = 1.0
            if less[k]:
                shares = once[k]
                for j, part in less[k]:
                    shares = kit.math("MULTIPLY_ADD", f"Shares {k} {j}", part, tells[j], shares)
                said = {"Bars": bars[k], "Say": kit.math(
                    "DIVIDE", f"Say {k}", once[k],
                    kit.math("MAXIMUM", f"Shares Safe {k}", shares, 1e-9))}
                for label, value in said.items():
                    record.capture_items.new("FLOAT", f"{label} {k}")
                    kit.feed(record.inputs[f"{label} {k}"], value)
                    slot[label] = record.outputs[f"{label} {k}"]

        # ---- Three probes round each lipid that is stirred ----
        beside = kit.node("GeometryNodeDeleteGeometry", "Stirred Only", domain="POINT")
        kit.feed(beside.inputs["Geometry"], record.outputs["Geometry"])
        kit.feed(beside.inputs["Selection"], kit.math(
            "SUBTRACT", "Not Stirred", 1.0, stirred))
        _place, _depth, outward = _shell(kit)
        lie = kit.node("FunctionNodeAlignRotationToVector", "Lie", axis="Z")
        kit.feed(lie.inputs["Vector"], kit.choose(
            "VECTOR", "Up", curved, takes["Normal"], outward))
        followed = [("Lipids", record.outputs["Geometry"])]
        for label, turn in (("Probe A", 0.0), ("Probe B", 1.0), ("Probe C", 2.0)):
            offset = (FEEL * math.cos(turn * math.tau / 3.0),
                      FEEL * math.sin(turn * math.tau / 3.0), 0.0)
            aside = kit.node("FunctionNodeRotateVector", f"{label} Aside")
            kit.feed(aside.inputs["Vector"], offset)
            kit.feed(aside.inputs["Rotation"], lie.outputs["Rotation"])
            probe = kit.node("GeometryNodeSetPosition", label)
            kit.feed(probe.inputs["Geometry"], beside.outputs["Geometry"])
            kit.feed(probe.inputs["Offset"], aside.outputs["Vector"])
            followed.append((label, probe.outputs["Geometry"]))

        def slide(label, geometries, by):
            # One field for all of them: each evaluates it where its own points are.
            return [kit.group(slide_tree, f"{label} {which}", Geometry=geometry,
                              Selection=stirred, Curved=curved, By=by)["Geometry"]
                    for (which, _start), geometry in zip(followed, geometries)]

        # ---- Opened a step at a time ----
        enter = kit.node("GeometryNodeRepeatInput", "Open In")
        leave = kit.node("GeometryNodeRepeatOutput", "Open Out")
        enter.pair_with_output(leave)
        leave.repeat_items.clear()
        for label, _geometry in followed:
            leave.repeat_items.new("GEOMETRY", label)
        enter.inputs["Iterations"].default_value = GROW_STEPS
        for label, geometry in followed:
            kit.feed(enter.inputs[label], geometry)
        share = 1.0 / GROW_STEPS
        before = kit.math("MULTIPLY", "Before", enter.outputs["Iteration"], share)
        after = kit.math("ADD", "After", before, share)
        opened = [kit.group(open_tree, f"Open {k}", Before=before, After=after,
                            **surface, **slot)
                  for k, slot in enumerate(slots)]

        by = kit.total("Pull Way", [o["Pull Way"] for o in opened])
        if len(slots) > 1:
            everything = kit.total("Press", [o["Press"] for o in opened])
            net = kit.total("Press Way", [o["Press Way"] for o in opened])
            squeeze = kit.vector("SCALE", "Squeeze", kit.total("Squeezed", [
                kit.group(squeeze_tree, f"Squeeze {k}", Way=o["Way"],
                          Press=o["Press"], All=everything, Net=net)["Squeeze"]
                for k, o in enumerate(opened)]), scale=SQUEEZE)
            # As far in a step as 10 nm patches need, and the farther the wider.
            most = kit.math("MULTIPLY", "Most", SQUEEZE_MOST, record.outputs["widest"])
            limit = kit.math("MINIMUM", "Limit", 1.0, kit.math(
                "DIVIDE", "Limit Raw", most, kit.math(
                    "MAXIMUM", "Size Safe",
                    kit.vector("LENGTH", "Size", squeeze), 1e-9)))
            by = kit.vector("ADD", "By", by, kit.vector(
                "SCALE", "Squeeze Limited", squeeze, scale=limit))
        flowed = slide("Flow", [enter.outputs[label] for label, _g in followed], by)

        out = kit.vector("NORMALIZE", "Out", kit.total(
            "Cut Way", [o["Cut Way"] for o in opened]))
        need = kit.total("Need", [
            kit.group(need_tree, f"Need {k}", Way=o["Way"], Cut=o["Cut"], Out=out)["Need"]
            for k, o in enumerate(opened)], "MAXIMUM")
        cleared = slide("Clear", flowed, kit.vector("SCALE", "Clear By", out, scale=need))
        for (label, _geometry), geometry in zip(followed, cleared):
            kit.feed(leave.inputs[label], geometry)

        # ---- What was torn apart shrinks ----
        # A probe is as far down its list as there are stirred lipids before its own.
        rank = kit.node("GeometryNodeAccumulateField", "Rank", data_type="INT",
                        domain="POINT")
        kit.feed(rank.inputs["Value"], stirred)
        apart = []
        for label, _geometry in followed[1:]:
            sample = kit.node("GeometryNodeSampleIndex", f"{label} Now",
                              data_type="FLOAT_VECTOR", domain="POINT")
            kit.feed(sample.inputs["Geometry"], leave.outputs[label])
            kit.feed(sample.inputs["Value"], kit.position())
            kit.feed(sample.inputs["Index"], rank.outputs["Trailing"])
            gap = kit.vector("SUBTRACT", f"{label} Gap",
                             sample.outputs["Value"], kit.position())
            apart.append(kit.vector("DOT_PRODUCT", f"{label} Gap Squared", gap, gap))
        torn = kit.math("SQRT", "Torn", kit.math(
            "MULTIPLY", "Torn Squared", kit.total("Torn Apart", apart),
            2.0 / len(apart) / FEEL ** 2))
        whole = kit.math(
            "DIVIDE", "Torn Part", kit.math("SUBTRACT", "Torn Left", TORN[1], torn),
            kit.math("MAXIMUM", "Torn Band", TORN_LEAST, kit.math(
                "DIVIDE", "Torn Band Raw", TORN[1] - TORN[0], record.outputs["widest"])))
        size = kit.choose("FLOAT", "Size Here", stirred, 1.0,
                          kit.math("MINIMUM", "Size", whole, 1.0))
        sized = kit.node("GeometryNodeCaptureAttribute", "Sized", domain="POINT")
        sized.capture_items.new("FLOAT", "size")
        kit.feed(sized.inputs["Geometry"], leave.outputs["Lipids"])
        kit.feed(sized.inputs["size"], size)
        return {"Geometry": sized.outputs["Geometry"],
                "Start": record.outputs["start"], "Size": sized.outputs["size"]}

    takes = [("Geometry", GEOMETRY), *SURFACE, ("Normal", VECTOR),
             ("Leaflet Offset", FLOAT)]
    for label, _each in pushers:
        takes += [(f"{label} Enabled", BOOL), (f"{label} Center", VECTOR),
                  (f"{label} Radius", FLOAT)]
    return _group(name, takes, (("Geometry", GEOMETRY), ("Start", VECTOR),
                                ("Size", FLOAT)), fill)


def build_set_down_group(name: str) -> bpy.types.GeometryNodeTree:
    """The group that sets the points that moved down on the membrane.

    A lipid has gone straight on along the sheet or round the shell. It is brought onto the
    live, lattice-deformed surface by taking out whatever stands off it along its
    normal - and only that, so a lipid pushed past the open edge of a sheet or a
    bowl carries on rather than heaping up on it.

    Gives the points, the normal each has where it stands, and as ``Off`` how far
    past the edge that is.
    """
    def fill(kit, takes):
        place = kit.position()
        moved = kit.math("GREATER_THAN", "Moved", kit.vector(
            "DISTANCE", "Gone", place, takes["Start"]), 1e-6)

        def nearest(label, value):
            node = kit.node("GeometryNodeSampleNearestSurface", label,
                            data_type="FLOAT_VECTOR")

            kit.feed(node.inputs["Mesh"], takes["Surface"])
            kit.feed(kit.typed(node.inputs, "Value", 'VECTOR'), value)
            kit.feed(node.inputs["Sample Position"], place)
            return kit.typed(node.outputs, "Value", 'VECTOR')

        # The point normals captured off the mesh, not the Normal node: sampled
        # on the faces that one is faceted.
        facing = kit.vector("NORMALIZE", "Facing",
                            nearest("Facing Raw", takes["Surface Normal"]))
        spot = nearest("Surface", takes["Surface Position"])
        off = kit.vector("SUBTRACT", "Off", place, spot)
        stands = kit.vector("DOT_PRODUCT", "Stands", off, facing)
        drop = kit.vector("SCALE", "Drop", facing, scale=stands)
        landing = kit.vector("SUBTRACT", "Landing", place, drop)
        # Past the edge it is not: it is over an edge that has one face only.
        edges = kit.node("GeometryNodeSeparateGeometry", "Open Edges", domain="EDGE")
        kit.feed(edges.inputs["Geometry"], takes["Surface"])
        kit.feed(edges.inputs["Selection"], kit.math(
            "LESS_THAN", "Is Open", kit.node(
                "GeometryNodeInputMeshEdgeNeighbors", "Neighbors").outputs["Face Count"], 1.5))
        border = kit.node("GeometryNodeProximity", "Border", target_element="EDGES")
        kit.feed(border.inputs["Geometry"], edges.outputs["Selection"])
        kit.feed(border.inputs["Sample Position"], spot)
        over = kit.math("MULTIPLY", "Over Border", border.outputs["Is Valid"], kit.math(
            "LESS_THAN", "At Border", border.outputs["Distance"], 1e-3))
        past = kit.vector("LENGTH", "Aside", kit.vector("SUBTRACT", "Beside", off, drop))

        # Taken down before they are: the Position every field above reads is
        # the one the lipid is leaving.
        record = kit.node("GeometryNodeCaptureAttribute", "Record", domain="POINT")
        record.capture_items.new("VECTOR", "landing")
        record.capture_items.new("VECTOR", "facing")
        record.capture_items.new("FLOAT", "off")
        kit.feed(record.inputs["Geometry"], takes["Geometry"])
        kit.feed(record.inputs["landing"],
                 kit.choose("VECTOR", "Land At", moved, place, landing))
        kit.feed(record.inputs["facing"],
                 kit.choose("VECTOR", "Face", moved, kit.vector(
                     "NORMALIZE", "Faced", takes["Normal"]), facing))
        kit.feed(record.inputs["off"], kit.math(
            "MULTIPLY", "Past Edge", past, kit.math("MULTIPLY", "Off", over, moved)))
        down = kit.node("GeometryNodeSetPosition", "Set Down")
        kit.feed(down.inputs["Geometry"], record.outputs["Geometry"])
        kit.feed(down.inputs["Position"], record.outputs["landing"])
        return {"Geometry": down.outputs["Geometry"],
                "Normal": record.outputs["facing"],
                "Off": record.outputs["off"]}

    return _group(name, (("Geometry", GEOMETRY), ("Start", VECTOR),
                         ("Normal", VECTOR), ("Surface", GEOMETRY),
                         ("Surface Position", VECTOR), ("Surface Normal", VECTOR)),
                  (("Geometry", GEOMETRY), ("Normal", VECTOR), ("Off", FLOAT)), fill)


def build_look_group(name: str, pushers: Sequence[Tuple[str, bool]]
                     ) -> bpy.types.GeometryNodeTree:
    """The group that looks whether a lipid, where it was set down, is past the
    edge or stands in any pusher's sphere after all, and gives how big it is left.

    Takes ``Size``, ``Off``, the mid-bilayer ``Place`` and ``Normal`` of the lipid, and the
    pushers as the other group does. Measured as that one measures them: a hole in
    a shell at the middle of the bilayer, everything else at the leaflet.
    """
    def fill(kit, takes):
        at_leaflet = kit.vector("ADD", "At Leaflet", takes["Place"], kit.vector(
            "SCALE", "Leaflet", takes["Normal"], scale=takes["Leaflet Offset"]))
        at_middle = kit.choose("VECTOR", "At Middle", takes["Curved"],
                               at_leaflet, takes["Place"])
        depths = []
        for label, each_leaflet in pushers:
            apart = kit.vector("DISTANCE", f"Apart {label}",
                               at_leaflet if each_leaflet else at_middle,
                               takes[f"{label} Center"])
            depths.append(kit.math("MULTIPLY", f"Depth {label}", kit.math(
                "SUBTRACT", f"Depth Raw {label}", kit.math(
                    "ABSOLUTE", f"Size {label}", takes[f"{label} Radius"]), apart),
                takes[f"{label} Enabled"]))
        lost = kit.math("MAXIMUM", "Lost", kit.math(
            "DIVIDE", "Caught Part", kit.total("Deepest", depths, "MAXIMUM"), CAUGHT),
            kit.math("DIVIDE", "Off Part", takes["Off"], OFF_EDGE))
        left = kit.math("SUBTRACT", "Left", 1.0, lost)
        return {"Size": kit.math("MAXIMUM", "Size", kit.math(
            "MINIMUM", "Size Raw", takes["Size"], left), GONE)}

    takes = [("Size", FLOAT), ("Off", FLOAT), ("Place", VECTOR), ("Normal", VECTOR),
             ("Curved", BOOL), ("Leaflet Offset", FLOAT)]
    for label, _each in pushers:
        takes += [(f"{label} Enabled", BOOL), (f"{label} Center", VECTOR),
                  (f"{label} Radius", FLOAT)]
    return _group(name, takes, (("Size", FLOAT),), fill)
