"""Scene-level properties for ProteinBlender Agent Simulation.

``scene.pb_agent_sim`` (``PB_AgentSimSettings``) holds the experiment: the
Simulation Box empty, the cast of agent types, run settings and the results of
the last bake. ``scene.pb_dock_edit`` (``PB_DockEditState``) holds the state of
the transactional Dock Edit Mode.

The Simulation Box is a Cube empty with ``empty_display_size = 1.0`` so its
``scale`` *is* its half-extent in Blender units. One Blender unit is 10 nm, so
the box spans ``20 * scale`` nm on each axis and ``scale = box_size_nm / 20``.
That keeps ``G / R / S`` (including non-uniform X/Y/Z scaling) on the empty and
the X/Y/Z (nm) fields in the panel in sync both ways.

NOTE: no postponed (future) annotations here - Blender reads the
property annotations at class registration time.
"""

import bpy
from bpy.app.handlers import persistent
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    FloatVectorProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)
from bpy.types import PropertyGroup

# nm spanned by one unit of empty scale (cube empty of display size 1 spans
# -1..1 Blender units, and 1 Blender unit is 10 nm).
NM_PER_SCALE = 20.0

# Re-entrancy guard: writing box_size_nm from the box must not write the box
# back (and vice versa).
_SYNCING = {"active": False}


# ---------------------------------------------------------------------------
# Update callbacks
# ---------------------------------------------------------------------------
def _box_size_update(self, context):
    if _SYNCING["active"]:
        return
    scene = getattr(context, "scene", None) or _scene_of(self)
    if scene is None:
        return
    if self.box_uniform:
        _make_uniform(self, scene)
    sync_box_from_props(scene)


def _box_uniform_update(self, context):
    if not self.box_uniform:
        return
    scene = getattr(context, "scene", None) or _scene_of(self)
    if scene is None:
        return
    _make_uniform(self, scene)
    sync_box_from_props(scene)


def _make_uniform(s, scene):
    """Spread the component the user just changed to all three axes."""
    size = tuple(s.box_size_nm)
    previous = None
    box = s.box
    if box is not None:
        previous = tuple(box_world_size_nm(box))
    value = size[0]
    if previous is not None:
        diffs = [abs(size[i] - previous[i]) for i in range(3)]
        changed = max(range(3), key=lambda i: diffs[i])
        if diffs[changed] > 1e-6:
            value = size[changed]
        else:
            value = max(size)
    if all(abs(v - value) < 1e-9 for v in size):
        return
    _SYNCING["active"] = True
    try:
        s.box_size_nm = (value, value, value)
    finally:
        _SYNCING["active"] = False


def _dock_param_update(prop_name):
    def update(self, context):
        try:
            from . import docking
        except Exception:
            return
        callback = getattr(docking, "on_dock_param_changed", None)
        if callback is None:
            return
        try:
            callback(context, prop_name)
        except Exception as exc:  # never let a live preview break the UI
            print(f"ProteinBlender: dock preview update failed: {exc}")
    return update


def _follow_agent_update(self, context):
    if _SYNCING["active"]:
        return
    try:
        from . import brain_tree
    except Exception:
        return
    fn = getattr(brain_tree, "follow_agent_update", None)
    if fn is None:
        return
    _SYNCING["active"] = True
    try:
        fn(self, context)
    except Exception as exc:
        print(f"ProteinBlender: follow agent update failed: {exc}")
    finally:
        _SYNCING["active"] = False


def _scene_of(struct):
    owner = getattr(struct, "id_data", None)
    if isinstance(owner, bpy.types.Scene):
        return owner
    return None


# ---------------------------------------------------------------------------
# Property groups
# ---------------------------------------------------------------------------
class PB_AgentCastItem(PropertyGroup):
    """One agent type: a puppet, how many copies, how it moves and its brain."""

    uid: IntProperty(name="UID", default=0)
    name: StringProperty(name="Name", default="Agent")
    puppet_id: StringProperty(name="Puppet ID", default="")
    count: IntProperty(
        name="Count", description="How many copies start in the box",
        default=1, min=0, max=200)
    mobility: FloatProperty(
        name="Speed",
        description="Diffusion speed multiplier (1 = natural for its size, 0 = anchored)",
        default=1.0, min=0.0, max=20.0)
    tumbling: FloatProperty(
        name="Tumbling", description="Rotational diffusion multiplier",
        default=1.0, min=0.0, max=5.0)
    brain: PointerProperty(
        name="Brain", description="Decision tree driving this agent type",
        type=bpy.types.NodeTree)
    is_derived_product: BoolProperty(
        name="Reaction Product",
        description="Created by a React (Split) node rather than added by hand",
        default=False)
    source_cast_uid: IntProperty(name="Source Cast", default=0)
    source_member_indices_json: StringProperty(name="Source Members", default="")


class PB_DockEditState(PropertyGroup):
    """State of the transactional Dock Edit Mode (see docking.py)."""

    active: BoolProperty(name="Active", default=False)
    pose_uid: StringProperty(name="Dock Pose", default="")
    anchor_puppet_id: StringProperty(name="Anchor", default="")
    partner_puppet_id: StringProperty(name="Partner", default="")
    move_mode: EnumProperty(
        name="Move",
        description="What clicking a molecule selects while editing the dock",
        items=[
            ('WHOLE', "Whole Protein", "Move the whole puppet as one rigid body"),
            ('PART', "One Part", "Move one chain or domain of the puppet"),
        ],
        default='WHOLE',
        update=_dock_param_update("move_mode"))
    lock_partner: BoolProperty(
        name="Lock Partner",
        description="Keep the partner fixed relative to the anchor while editing",
        default=False,
        update=_dock_param_update("lock_partner"))
    twist_deg: FloatProperty(
        name="Twist", description="Spin the partner about the contact normal",
        default=0.0, min=-180.0, max=180.0, subtype='NONE',
        update=_dock_param_update("twist_deg"))
    gap_nm: FloatProperty(
        name="Gap (nm)", description="Distance between the two contact surfaces",
        default=0.25, min=0.0, max=5.0,
        update=_dock_param_update("gap_nm"))
    snapshot_json: StringProperty(default="")
    hidden_json: StringProperty(default="")
    muted_actions_json: StringProperty(default="")
    had_auto_key: BoolProperty(default=False)
    previewing_worst_case: BoolProperty(default=False)
    live_offset_nm: FloatProperty(default=0.0)
    live_rot_deg: FloatProperty(default=0.0)
    live_clashes: IntProperty(default=0)
    live_passes: BoolProperty(default=False)
    live_status: StringProperty(default="")
    # -- Persistent transaction journal (undo / reload safe) ----------------
    # Everything Dock Edit needs to roll back on Cancel, after an exception,
    # after Ctrl+Z or after reopening the file lives here, never in Python
    # module globals (which neither undo nor save/reload track).
    worst_case_backup_json: StringProperty(
        default="",
        description="Partner transforms before Preview Worst Case moved them")
    created_pose_uid: StringProperty(
        default="",
        description="Pose created by entering Dock Edit (removed again on Cancel)")
    prev_node_pose_uid: StringProperty(
        default="",
        description="The edited node's dock pose UID before Dock Edit started")
    prev_node_partner_slot: StringProperty(
        default="",
        description="The edited node's partner slot before Dock Edit started")
    prev_tree_name: StringProperty(
        default="", description="Brain tree holding the node being edited")
    prev_node_name: StringProperty(
        default="", description="Name of the node being edited")
    prev_selection_json: StringProperty(
        default="", description="Selection and active object before Dock Edit")
    prev_view_layer_name: StringProperty(
        default="", description="View layer Dock Edit was entered from")
    prev_gizmo_move: BoolProperty(
        default=False, description="Viewport Move gizmo state before Dock Edit")
    prev_gizmo_rotate: BoolProperty(
        default=False, description="Viewport Rotate gizmo state before Dock Edit")
    pose_backup_json: StringProperty(
        default="",
        description="Library pose contents before Dock Edit overwrote them")
    f2f_anchor_local_json: StringProperty(
        default="",
        description="Face to Face pick on the anchor (anchor-local point + normal)")
    f2f_partner_local_json: StringProperty(
        default="",
        description="Face to Face pick on the partner (partner-local point + normal)")
    f2f_base_partner_json: StringProperty(
        default="",
        description="Partner matrix Twist / Gap are measured from (absolute, not incremental)")


class PB_AgentSimSettings(PropertyGroup):
    """The whole experiment: box, cast, run settings and last bake results."""

    last_uid: IntProperty(default=0)
    created: BoolProperty(default=False)
    box: PointerProperty(name="Simulation Box", type=bpy.types.Object)
    box_size_nm: FloatVectorProperty(
        name="Box Size (nm)", description="Box size along X, Y and Z in nanometres",
        size=3, default=(24.0, 24.0, 24.0), min=2.0, max=500.0,
        subtype='XYZ', update=_box_size_update)
    box_uniform: BoolProperty(
        name="Uniform Cube", description="Keep all three box sides equal",
        default=False, update=_box_uniform_update)
    wall_mode: EnumProperty(
        name="Walls",
        items=[
            ('BOUNCE', "Bounce", "Agents bounce off the box walls"),
            ('WRAP', "Wrap", "Agents leaving one side re-enter on the other"),
        ],
        default='BOUNCE')
    cast: CollectionProperty(type=PB_AgentCastItem)
    cast_index: IntProperty(default=0, min=0)
    frame_start: IntProperty(name="Start Frame", default=1, min=0)
    frames: IntProperty(name="Frames", default=250, min=2, max=20000)
    ns_per_frame: FloatProperty(
        name="ns / Frame", description="Simulated nanoseconds per animation frame",
        default=0.5, min=0.01, max=100.0)
    seed: IntProperty(name="Seed", default=1, min=0)
    skip_idle_wait: BoolProperty(
        name="Skip Idle Wait",
        description="Run the same random walk unseen until just before the first encounter",
        default=False)
    hide_originals: BoolProperty(
        name="Hide Originals",
        description="Hide the template puppets while the simulated copies are shown",
        default=True)
    chemistry_clock_enabled: BoolProperty(
        name="Chemistry Clock",
        description="Declare how much chemical time one frame stands for (rates in 1/s)",
        default=False)
    chemistry_ms_per_frame: FloatProperty(
        name="ms / Frame", default=1.0, min=0.001, max=10000.0)
    output_collection: PointerProperty(type=bpy.types.Collection)
    preview_collection: PointerProperty(type=bpy.types.Collection)
    hidden_originals_json: StringProperty(default="")
    signature: StringProperty(default="")
    summary: StringProperty(default="")
    event_log_json: StringProperty(default="")
    funnel_json: StringProperty(default="")
    node_timeline_json: StringProperty(default="")
    follow_agent_name: StringProperty(
        name="Follow Agent",
        description="Simulated copy whose active brain node lights up while scrubbing",
        default="",
        update=_follow_agent_update)
    active_event_index: IntProperty(default=0)
    warnings_json: StringProperty(default="")
    placement_summary: StringProperty(default="")
    placement_ok: BoolProperty(default=True)
    test_puppet_active: BoolProperty(default=False)
    test_puppet_node_id: StringProperty(default="")
    test_puppet_cast_uid: IntProperty(default=0)
    test_puppet_log_json: StringProperty(default="")
    outliner_expanded: BoolProperty(
        name="Show Simulation in Outliner",
        description="Expand the Simulation row in the PB Outliner",
        default=True)


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------
def settings(scene):
    """The scene's ``PB_AgentSimSettings``."""
    return scene.pb_agent_sim


def dock_edit(scene):
    """The scene's ``PB_DockEditState``."""
    return scene.pb_dock_edit


def new_uid(scene):
    """A fresh positive integer uid for a cast item (unique within the scene)."""
    s = settings(scene)
    used = {item.uid for item in s.cast}
    uid = max(s.last_uid, max(used, default=0)) + 1
    s.last_uid = uid
    return uid


def cast_by_uid(scene, uid):
    """The cast item with ``uid``, or None."""
    if not uid:
        return None
    for item in settings(scene).cast:
        if item.uid == uid:
            return item
    return None


_MIN_SCALE = 1e-6


def _parent_axis_factors(box):
    """How much the parent chain stretches each local box axis.

    ``world_axis_len[i] = |local_scale[i]| * factor[i]``. Derived from the
    evaluated ``matrix_world`` divided by the box's own local scale, so it
    folds in parent scale, ``matrix_parent_inverse`` and (approximately)
    shear. An unparented box always yields ``(1, 1, 1)``.
    """
    if getattr(box, "parent", None) is None:
        return [1.0, 1.0, 1.0]
    try:
        mw = box.matrix_world
        factors = []
        for i in range(3):
            local = abs(box.scale[i])
            axis_len = mw.col[i].to_3d().length
            if local > _MIN_SCALE and axis_len > 1e-12:
                factors.append(axis_len / local)
            else:
                factors.append(1.0)
        return factors
    except Exception:
        return [1.0, 1.0, 1.0]


def box_world_size_nm(box):
    """Box edge lengths (nm) along its own axes, measured in world space.

    Uses the world-space axis lengths of ``matrix_world`` so a parented,
    scaled box reports the size that is actually drawn (Codex P0-19).
    """
    if box is None:
        return None
    display = 1.0
    if box.type == 'EMPTY':
        display = abs(box.empty_display_size) or 1.0
    factors = _parent_axis_factors(box)
    return [abs(box.scale[i]) * factors[i] * display * NM_PER_SCALE for i in range(3)]


def sync_box_from_props(scene, factors=None):
    """Write ``box_size_nm`` onto the box empty.

    Local scale = world target / parent stretch, so a box parented to a
    scaled object still spans exactly ``box_size_nm`` in world space.
    """
    s = settings(scene)
    box = s.box
    if box is None:
        return
    if factors is None:
        factors = _parent_axis_factors(box)
    if box.type == 'EMPTY':
        if box.empty_display_type != 'CUBE':
            box.empty_display_type = 'CUBE'
        if abs(box.empty_display_size - 1.0) > 1e-9:
            box.empty_display_size = 1.0
    target = []
    for i in range(3):
        factor = factors[i] if factors[i] > _MIN_SCALE else 1.0
        value = (s.box_size_nm[i] / NM_PER_SCALE) / factor
        target.append(min(1e6, max(_MIN_SCALE, value)))
    if any(abs(abs(box.scale[i]) - target[i]) > 1e-7 for i in range(3)):
        _SYNCING["active"] = True
        try:
            box.scale = target
        finally:
            _SYNCING["active"] = False


def sync_props_from_box(scene):
    """Read the box empty's scale back into ``box_size_nm`` (after G/R/S).

    A display size other than 1.0 (the user changed it) is folded into the
    scale so the visible cube and the nm fields always agree.
    """
    s = settings(scene)
    box = s.box
    if box is None:
        return
    # Measure in world space BEFORE folding the display size into the scale:
    # matrix_world is only re-evaluated by the next depsgraph update, so
    # measuring afterwards would divide a new scale by a stale matrix.
    world = box_world_size_nm(box) or [abs(v) * NM_PER_SCALE for v in box.scale]
    factors = _parent_axis_factors(box)
    if box.type == 'EMPTY' and abs(box.empty_display_size - 1.0) > 1e-9:
        factor = box.empty_display_size
        _SYNCING["active"] = True
        try:
            box.empty_display_size = 1.0
            box.scale = [v * factor for v in box.scale]
        finally:
            _SYNCING["active"] = False
    size = [min(500.0, max(2.0, v)) for v in world]
    clamped = any(abs(size[i] - world[i]) > 1e-5 for i in range(3))
    if s.box_uniform and any(abs(size[i] - size[0]) > 1e-6 for i in range(3)):
        current = tuple(s.box_size_nm)
        diffs = [abs(size[i] - current[i]) for i in range(3)]
        value = size[max(range(3), key=lambda i: diffs[i])]
        size = [value, value, value]
    if any(abs(size[i] - s.box_size_nm[i]) > 1e-5 for i in range(3)):
        _SYNCING["active"] = True
        try:
            s.box_size_nm = size
        finally:
            _SYNCING["active"] = False
    if s.box_uniform or clamped:
        # Write the (uniform / clamped) size back so the drawn box is exactly
        # the box the simulation will use.
        sync_box_from_props(scene, factors=factors)


def _is_box_or_ancestor(obj, box):
    cur = box
    seen = set()
    while cur is not None:
        ptr = cur.as_pointer()
        if ptr in seen:
            break
        seen.add(ptr)
        if obj == cur:
            return True
        cur = getattr(cur, "parent", None)
    return False


@persistent
def _depsgraph_box_sync(scene, depsgraph=None):
    """Keep the nm fields in step when the user scales the box (or its parent)."""
    if _SYNCING["active"]:
        return
    try:
        s = scene.pb_agent_sim
    except AttributeError:
        return
    if not s.created or s.box is None:
        return
    box = s.box
    if depsgraph is not None:
        touched = False
        for update in depsgraph.updates:
            uid = update.id
            if isinstance(uid, bpy.types.Object) and update.is_updated_transform and _is_box_or_ancestor(uid.original, box):
                touched = True
                break
        if not touched:
            return
    size = box_world_size_nm(box) or [abs(v) * NM_PER_SCALE for v in box.scale]
    if (all(abs(size[i] - s.box_size_nm[i]) < 1e-4 for i in range(3))
            and abs(box.empty_display_size - 1.0) < 1e-9):
        return
    try:
        sync_props_from_box(scene)
    except Exception as exc:
        print(f"ProteinBlender: box sync failed: {exc}")


CLASSES = (
    PB_AgentCastItem,
    PB_DockEditState,
    PB_AgentSimSettings,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.pb_agent_sim = PointerProperty(type=PB_AgentSimSettings)
    bpy.types.Scene.pb_dock_edit = PointerProperty(type=PB_DockEditState)
    if _depsgraph_box_sync not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_depsgraph_box_sync)


def unregister():
    if _depsgraph_box_sync in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_depsgraph_box_sync)
    for attr in ("pb_dock_edit", "pb_agent_sim"):
        if hasattr(bpy.types.Scene, attr):
            delattr(bpy.types.Scene, attr)
    for cls in reversed(CLASSES):
        if getattr(cls, "is_registered", False):
            bpy.utils.unregister_class(cls)
