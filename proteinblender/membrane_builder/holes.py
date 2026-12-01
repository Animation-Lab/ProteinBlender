"""The holes of a membrane: where they open, what holds them there, editing one.

A hole is an Empty parented to its membrane. Its location is the hole's center
and its scale the hole's radius; the membrane's node tree reads both, so moving,
scaling or keying the Empty is moving, scaling or keying the hole.

Stuck to the membrane
---------------------
A hole only opens where its sphere meets the lipids, and on a vesicle or a
deformed sheet that is hard to hit and harder to stay on. So a hole is stuck to
its membrane unless told otherwise: a Shrinkwrap constraint puts it on the
nearest point of the surface. Being a constraint, it holds through a drag,
between two keyframes, while the membrane deforms, and in a render or a file
opened without the add-on.

The constraint cannot aim at the membrane itself. That object's geometry is the
lipids, which depend on the hole, which would depend on them. It aims at a
*surface guide*: a hidden object sharing the membrane's mesh and lattice, so it
is the same surface, deforming and resizing with it, and nothing more.
"""

from __future__ import annotations

import math
import uuid

import bpy
from bpy.app.handlers import persistent
from bpy.props import StringProperty
from bpy.types import Operator
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from .membrane_geometry import NM_PER_BU, SHAPE_FLAT

HOLE_KEY = "pb_is_membrane_hole"
UID_KEY = "pb_hole_uid"
GUIDE_KEY = "pb_is_membrane_surface"
SETTLED_KEY = "pb_hole_settled_at"
STICK_NAME = "Stick to Membrane"
ROW_TYPE = 'MEMBRANE_HOLE'
ROW_ICON = 'MESH_TORUS'

# How far off the surface a stuck hole's own location may stand before it is
# brought back to where it is shown.
SETTLE_TOLERANCE = 1e-4


# ---------------------------------------------------------------------------
# Lookups
# ---------------------------------------------------------------------------

def is_hole(obj) -> bool:
    return obj is not None and bool(obj.get(HOLE_KEY, False))


def membrane_of(obj):
    """The membrane a hole, lattice or guide belongs to.

    By parent first. The owner's name stored on each is only a fallback: it is
    a name, and the membrane can be renamed.
    """
    if obj is None:
        return None
    if obj.get("pb_is_membrane", False):
        return obj
    parent = obj.parent
    if parent is not None and parent.get("pb_is_membrane", False):
        return parent
    owner = bpy.data.objects.get(obj.get("pb_membrane_owner") or "")
    if owner is not None and owner.get("pb_is_membrane", False):
        return owner
    return None


def holes_of(root):
    """The membrane's holes, in the order they were made."""
    from .membrane_operators import _iter_holes
    return list(_iter_holes(root))


def hole_by_uid(uid):
    return next((o for o in bpy.data.objects
                 if is_hole(o) and o.get(UID_KEY) == uid), None) if uid else None


def _ensure_uids(holes, taken) -> None:
    """Give each hole an id of its own, one a rename does not change.

    A hole duplicated in the viewport arrives with its original's id.
    """
    for hole in holes:
        if not hole.get(UID_KEY) or hole[UID_KEY] in taken:
            hole[UID_KEY] = uuid.uuid4().hex
        taken.add(hole[UID_KEY])


# ---------------------------------------------------------------------------
# The surface
# ---------------------------------------------------------------------------

def is_surface_guide(obj) -> bool:
    return obj is not None and bool(obj.get(GUIDE_KEY, False))


def surface_guide(root):
    """The hidden copy of the membrane's surface, made if there is none yet."""
    from .membrane_operators import LATTICE_MOD_NAME

    guide = next((c for c in root.children if is_surface_guide(c)), None)
    if guide is None:
        guide = bpy.data.objects.new(f"{root.name}.surface", root.data)
        guide[GUIDE_KEY] = True
        guide["pb_membrane_owner"] = root.name
        for collection in root.users_collection:
            collection.objects.link(guide)
        guide.parent = root
        guide.hide_viewport = True
        guide.hide_render = True
        guide.hide_select = True
    lattice = root.modifiers.get(LATTICE_MOD_NAME)
    if lattice is not None and lattice.object is not None:
        modifier = guide.modifiers.get(LATTICE_MOD_NAME)
        if modifier is None:
            modifier = guide.modifiers.new(LATTICE_MOD_NAME, "LATTICE")
        if modifier.object != lattice.object:
            modifier.object = lattice.object
    return guide


def _surface_tree(root):
    """The membrane's surface as it now is, in the membrane's own space."""
    guide = surface_guide(root)
    # Blender does not work out the geometry of an object it need not show.
    guide.hide_viewport = False
    try:
        bpy.context.view_layer.update()
        return BVHTree.FromObject(guide, bpy.context.evaluated_depsgraph_get())
    except (RuntimeError, ValueError):
        # Not in the view layer, such as in an excluded collection: the shape
        # it was built at is the best that can be had.
        mesh = root.data
        return BVHTree.FromPolygons([tuple(v.co) for v in mesh.vertices],
                                    [tuple(p.vertices) for p in mesh.polygons])
    finally:
        guide.hide_viewport = True


# ---------------------------------------------------------------------------
# Where a new hole opens
# ---------------------------------------------------------------------------

def default_radius(root) -> float:
    """A radius for a new hole, in Blender units.

    The hole is where the controller's sphere meets the membrane, so to open
    both leaflets it must reach past half the bilayer. On a vesicle not much
    thicker than its own wall that would be most of the vesicle.
    """
    half_thickness = float(root.get("pb_mem_bilayer_thickness", 5.0)) / (2.0 * NM_PER_BU)
    radius = half_thickness + 0.15
    if str(root.get("pb_mem_shape", SHAPE_FLAT)) != SHAPE_FLAT:
        radius = min(radius, 0.6 * float(root.get("pb_mem_radius", 15.0)) / NM_PER_BU)
    return radius


def _viewer(context):
    """The 3D viewport the user is looking at: (eye, view rotation).

    The eye is None in a view with no perspective, where every sight line runs
    the same way. (None, None) with no viewport to go by.
    """
    space = getattr(context, "space_data", None)
    region = space.region_3d if space is not None and space.type == 'VIEW_3D' else None
    if region is None:
        screen = getattr(context, "screen", None)
        areas = [a for a in screen.areas if a.type == 'VIEW_3D'] if screen else []
        if areas:
            region = max(areas, key=lambda a: a.width * a.height).spaces.active.region_3d
    if region is None:
        return None, None
    view = region.view_matrix.inverted()
    return (view.translation if region.is_perspective else None), view.to_3x3()


def place_new_hole(context, root, hole) -> None:
    """Put a new hole on the membrane, facing the viewer and clear of the rest.

    It opens where the line of sight to the membrane's middle first meets the
    surface, so it is in view. Where that spot is taken the search goes out from
    it in rings.
    """
    tree = _surface_tree(root)
    bounds = [Vector(v.co) for v in root.data.vertices]
    low = Vector([min(v[i] for v in bounds) for i in range(3)])
    high = Vector([max(v[i] for v in bounds) for i in range(3)])
    middle, extent = (low + high) / 2, (high - low).length

    to_local = root.matrix_world.inverted()
    eye, rotation = _viewer(context)
    turn = to_local.to_3x3() @ rotation if rotation is not None else None
    if turn is not None:
        right, up, back = (turn.col[i].normalized() for i in range(3))
    else:
        right, up, back = Vector((1, 0, 0)), Vector((0, 1, 0)), Vector((0, 0, 1))
    eye = to_local @ eye if eye is not None else None

    def seen_at(x, y):
        target = middle + right * x + up * y
        start = eye if eye is not None else target + back * (2 * extent)
        found, *_ = tree.ray_cast(start, (target - start).normalized())
        return found

    reach = abs(hole.scale.x)
    others = [(_shown_in(root, h), abs(h.scale.x))
              for h in holes_of(root) if h != hole]

    def clearance(point):
        return min(((point - where).length - size - reach for where, size in others),
                   default=math.inf)

    best, best_clearance = None, -math.inf
    rings = max(1, int(extent / reach))
    for ring in range(rings + 1):
        spokes = 6 * ring or 1
        for spoke in range(spokes):
            turned = 2 * math.pi * spoke / spokes
            point = seen_at(ring * reach * math.cos(turned), ring * reach * math.sin(turned))
            if point is None:
                continue
            room = clearance(point)
            if room > best_clearance:
                best, best_clearance = point, room
            if room > 0.0:
                break
        if best_clearance > 0.0:
            break
    if best is None:
        # Nothing in the line of sight, as with a sheet seen edge on.
        best = tree.find_nearest(middle)[0] or middle
    hole.location = best


def _shown_in(root, hole):
    """Where a hole is shown, in its membrane's own space."""
    return root.matrix_world.inverted() @ _shown_at(hole)


# ---------------------------------------------------------------------------
# Stick to Membrane
# ---------------------------------------------------------------------------

def stick_constraint(hole):
    return next((c for c in hole.constraints
                 if c.type == 'SHRINKWRAP' and c.name.startswith(STICK_NAME)), None)


def is_stuck(hole) -> bool:
    return stick_constraint(hole) is not None


def stick(hole) -> None:
    """Hold the hole to the surface of its membrane."""
    root = membrane_of(hole)
    if root is None or is_stuck(hole):
        return
    constraint = hole.constraints.new('SHRINKWRAP')
    constraint.name = STICK_NAME
    constraint.target = surface_guide(root)
    constraint.shrinkwrap_type = 'NEAREST_SURFACE'
    constraint.wrap_mode = 'ON_SURFACE'
    constraint.distance = 0.0
    if not _location_is_keyed(hole):
        settle(hole)


def let_go(hole) -> None:
    """Free the hole, leaving it where it is shown."""
    constraint = stick_constraint(hole)
    if constraint is None:
        return
    shown = _shown_at(hole)
    hole.constraints.remove(constraint)
    if not _location_is_keyed(hole):
        hole.location = _location_for(hole, shown)


def _shown_at(hole) -> Vector:
    """Where the hole stands in the world, constraints included."""
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    return hole.evaluated_get(depsgraph).matrix_world.translation.copy()


def _location_for(hole, world: Vector) -> Vector:
    """The location that puts an unconstrained hole at a point in the world."""
    if hole.parent is None:
        return world
    frame = hole.parent.matrix_world @ hole.matrix_parent_inverse
    return frame.inverted_safe() @ world


def settle(hole) -> bool:
    """Make a stuck hole's own location the one it is shown at.

    Dragged off to the side, a stuck hole slides round the membrane while the
    location underneath goes wherever the mouse went. Left out there, the next
    drag has that much further to come before the hole moves at all.
    Returns whether the location changed.
    """
    if not is_stuck(hole):
        return False
    location = _location_for(hole, _shown_at(hole))
    moved = (location - hole.location).length > SETTLE_TOLERANCE
    if moved:
        hole.location = location
    hole[SETTLED_KEY] = tuple(hole.location)
    return moved


def _was_moved(hole) -> bool:
    """Whether the hole's own location has changed since it was settled.

    Not whether it is shown elsewhere: a membrane that deforms takes the hole
    with it, and settling it then would leave it there when the membrane comes
    back.
    """
    return tuple(hole.get(SETTLED_KEY, ())) != tuple(hole.location)


def _location_is_keyed(hole) -> bool:
    from ..utils.animation import get_fcurves_from_action
    animation = hole.animation_data
    if animation is None:
        return False
    if any(d.data_path == "location" for d in animation.drivers):
        return True
    if animation.action is None:
        return False
    return any(curve.data_path == "location"
               for curve in get_fcurves_from_action(animation.action, animation))


def settle_moved_holes() -> None:
    """Settle every stuck hole the user has moved.

    One with keys on its location is left to them: a value off its own curve is
    an edit the user has yet to key, and they made none.
    """
    for hole in [o for o in bpy.data.objects if is_hole(o)]:
        if is_stuck(hole) and _was_moved(hole) and not _location_is_keyed(hole):
            settle(hole)


# ---------------------------------------------------------------------------
# Keeping the rows and the node tree in step with the holes there are
# ---------------------------------------------------------------------------

def add_outliner_rows(context, root, parent_row, selection_states) -> None:
    """A row for each hole, under its membrane's."""
    scene = context.scene
    parent_id, indent = parent_row.item_id, parent_row.indent_level + 1
    for hole in holes_of(root):
        row = scene.outliner_items.add()
        row.item_type = ROW_TYPE
        row.item_id = f"membrane_hole_{hole[UID_KEY]}"
        row.parent_id = parent_id
        row.name = hole.name
        row.object_name = hole.name
        row.indent_level = indent
        row.icon = ROW_ICON
        try:
            row.is_visible = not hole.hide_get(view_layer=context.view_layer)
        except (ReferenceError, RuntimeError):
            row.is_visible = True
        row.is_selected = selection_states.get(row.item_id, False)
        row.tooltip = f"Hole in {root.name}"


def prepare_outliner_rows() -> None:
    """Give every hole its id before any row is made from one."""
    taken = set()
    for root in bpy.data.objects:
        if root.get("pb_is_membrane", False):
            _ensure_uids(holes_of(root), taken)


def refresh_outliner(context=None) -> None:
    try:
        from ..utils.scene_manager import build_outliner_hierarchy
        build_outliner_hierarchy(context or bpy.context)
    except Exception:
        pass


def sync_holes() -> None:
    """Catch up with holes made, duplicated or deleted outside the add-on."""
    scene = getattr(bpy.context, "scene", None)
    if scene is None:
        return
    from . import membrane_operators as ops

    prepare_outliner_rows()
    listed = {row.item_id: row.object_name for row in scene.outliner_items
              if row.item_type == ROW_TYPE}
    present = {}
    for root in [o for o in bpy.data.objects if o.get("pb_is_membrane", False)]:
        holes = holes_of(root)
        present.update((f"membrane_hole_{h[UID_KEY]}", h.name) for h in holes)
        if "|".join(h.name for h in holes) != root.get("pb_mem_holes", ""):
            ops._resync_hole_cache(root)
            ops._rebuild_hole_assignments(root)
    if listed != present:
        refresh_outliner()


_object_counts = {}  # by scene: two windows can show two of them


def _deferred_hole_sync():
    try:
        sync_holes()
    except Exception:
        pass
    return None  # one-shot


def _is_transforming() -> bool:
    manager = getattr(bpy.context, "window_manager", None)
    return any(op.bl_idname.startswith("TRANSFORM_OT")
               for window in getattr(manager, "windows", ())
               for op in getattr(window, "modal_operators", ()))


def _deferred_hole_settle():
    try:
        if _is_transforming():
            return 0.1  # the drag owns the location until it is let go
        settle_moved_holes()
    except Exception:
        pass
    return None  # one-shot


@persistent
def _on_hole_depsgraph_update(scene, depsgraph):
    try:
        # The scene's, not the file's: a deleted hole stays in the file until
        # its membrane lets go of it.
        count = len(scene.objects)
        previous = _object_counts.get(scene.session_uid)
        _object_counts[scene.session_uid] = count
        if previous not in (None, count) and not bpy.app.timers.is_registered(_deferred_hole_sync):
            bpy.app.timers.register(_deferred_hole_sync, first_interval=0.0)
        moved = any(update.is_updated_transform
                    and isinstance(update.id, bpy.types.Object)
                    and is_hole(update.id) for update in depsgraph.updates)
        if moved and not bpy.app.timers.is_registered(_deferred_hole_settle):
            bpy.app.timers.register(_deferred_hole_settle, first_interval=0.0)
    except Exception:
        pass


@persistent
def _on_hole_load_post(_dummy):
    _object_counts.clear()


# ---------------------------------------------------------------------------
# What the dialogs bind to
# ---------------------------------------------------------------------------

def _get_radius(self):
    return abs(self.scale[0]) * NM_PER_BU


def _set_radius(self, value):
    self.scale = (value / NM_PER_BU,) * 3


def _set_stick(self, value):
    if is_hole(self):
        (stick if value else let_go)(self)


def draw_hole_settings(layout, hole) -> None:
    layout.prop(hole, "name", text="Name")
    layout.prop(hole, "pb_hole_radius")
    layout.prop(hole, "pb_hole_stick")
    layout.label(
        text=("Move it in the viewport: it slides over the membrane." if is_stuck(hole)
              else "Move it off the membrane and the hole closes."),
        icon='INFO')


# What an open dialog puts back if it is cancelled. Kept here: Blender may hand
# the operator a fresh instance between invoke and cancel.
_before = {}


class PROTEINBLENDER_OT_edit_membrane_hole(Operator):
    """Rename and resize this hole, and choose whether it sticks to the membrane"""

    bl_idname = "proteinblender.edit_membrane_hole"
    bl_label = "Edit Hole"
    bl_options = {'REGISTER', 'UNDO'}

    hole_uid: StringProperty(
        name="Hole", description="The hole to edit",
        default="", options={'HIDDEN', 'SKIP_SAVE'})

    def invoke(self, context, event):
        from ..utils.blender_utils import ensure_object_mode

        hole = hole_by_uid(self.hole_uid)
        if hole is None:
            self.report({'ERROR'}, "Could not find the hole to edit")
            return {'CANCELLED'}
        ensure_object_mode()
        _select_only(context, hole)
        _before.clear()
        _before.update(name=hole.name, scale=tuple(hole.scale),
                       location=tuple(hole.location), stuck=is_stuck(hole))
        return context.window_manager.invoke_props_dialog(self, width=340)

    def check(self, context):
        return True

    def draw(self, context):
        hole = hole_by_uid(self.hole_uid)
        if hole is None:
            self.layout.label(text="This hole is gone", icon='ERROR')
            return
        draw_hole_settings(self.layout, hole)

    def execute(self, context):
        _before.clear()
        if hole_by_uid(self.hole_uid) is None:
            self.report({'ERROR'}, "Could not find the hole to edit")
            return {'CANCELLED'}
        # Its row carries its name.
        refresh_outliner(context)
        return {'FINISHED'}

    def cancel(self, context):
        hole = hole_by_uid(self.hole_uid)
        if hole is not None and _before:
            hole.pb_hole_stick = _before['stuck']
            hole.name = _before['name']
            hole.scale = _before['scale']
            hole.location = _before['location']
            refresh_outliner(context)
        _before.clear()


def _select_only(context, obj) -> None:
    try:
        bpy.ops.object.select_all(action='DESELECT')
        obj.select_set(True)
        context.view_layer.objects.active = obj
    except RuntimeError:
        pass  # hidden, or not in this view layer


CLASSES = (PROTEINBLENDER_OT_edit_membrane_hole,)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Object.pb_hole_radius = bpy.props.FloatProperty(
        name="Radius (nm)",
        description="How far the hole reaches from its center, in nanometers. "
                    "0 closes it",
        get=_get_radius, set=_set_radius,
        min=0.0, soft_max=50.0, step=10, precision=2, options=set())
    bpy.types.Object.pb_hole_stick = bpy.props.BoolProperty(
        name=STICK_NAME,
        description="Keep the hole on the surface of the membrane as it is moved, "
                    "keyframed, or as the membrane deforms. Turn off to move it anywhere",
        get=is_stuck, set=_set_stick, options=set())
    if _on_hole_depsgraph_update not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_on_hole_depsgraph_update)
    if _on_hole_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_hole_load_post)


def unregister():
    for handlers, function in ((bpy.app.handlers.depsgraph_update_post, _on_hole_depsgraph_update),
                               (bpy.app.handlers.load_post, _on_hole_load_post)):
        if function in handlers:
            handlers.remove(function)
    for function in (_deferred_hole_sync, _deferred_hole_settle):
        if bpy.app.timers.is_registered(function):
            bpy.app.timers.unregister(function)
    for name in ("pb_hole_radius", "pb_hole_stick"):
        if hasattr(bpy.types.Object, name):
            delattr(bpy.types.Object, name)
    for cls in reversed(CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
