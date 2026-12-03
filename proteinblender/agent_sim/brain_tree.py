"""The ``PBBrainTree`` node editor: an agent's decision tree.

Eight node types (Pose, Wait, Check Proximity & Orientation, Check Chance,
Bind, React, Release, Back To) wired with ``PBFlowSocket`` flow sockets.
``compile_brain_tree`` turns a tree into the bpy-free ``spec.BrainSpec`` the
engine runs; ``validate_brain_tree`` reports plain-word problems.

NOTE: no postponed (future) annotations here - Blender reads the
property annotations on the node/socket/tree classes at registration time.
"""

import json
import math
import uuid

import bpy
from bpy.props import (
    BoolProperty,
    EnumProperty,
    FloatProperty,
    IntProperty,
    StringProperty,
)
from bpy.types import Menu, Node, NodeSocket, NodeTree, Panel

from . import spec

TREE_TYPE = "PBBrainTree"
SOCKET_TYPE = "PBFlowSocket"

LN2 = math.log(2.0)

# Socket colours (RGBA)
COLOR_PASS = (0.25, 0.80, 0.30, 1.0)
COLOR_FAIL = (0.90, 0.25, 0.22, 1.0)
COLOR_FLOW = (0.35, 0.60, 0.95, 1.0)

# Follow Agent highlight colour (node header tint)
COLOR_FOLLOW = (0.95, 0.75, 0.15)

# Palette used to colour-match Back To nodes with their target Pose node.
PAIR_PALETTE = (
    (0.55, 0.30, 0.65),
    (0.25, 0.50, 0.65),
    (0.65, 0.45, 0.20),
    (0.30, 0.55, 0.35),
    (0.65, 0.30, 0.35),
    (0.40, 0.40, 0.70),
    (0.55, 0.55, 0.25),
    (0.25, 0.55, 0.55),
)

# ID-property keys (user props, not RNA props, so they survive Blender 5's
# split between system and user properties).
KEY_CAST_UID = "pb_cast_uid"
KEY_FOLLOW = "pb_follow_node_id"
KEY_COLORED = "_pb_colored"

# Dynamic EnumProperty items must stay referenced from Python or Blender may
# read freed strings; keep the last list per (enum, owner) here.
_ENUM_CACHE = {}

# Trees waiting for their deferred cycle -> Back To conversion.
_PENDING_FIX = set()


# ---------------------------------------------------------------------------
# Small helpers (scene / pose lookup)
# ---------------------------------------------------------------------------
def _new_node_id():
    return uuid.uuid4().hex[:10]


def _scene(context=None):
    scene = getattr(context, "scene", None) if context is not None else None
    if scene is None:
        scene = getattr(bpy.context, "scene", None)
    return scene


def _settings(scene):
    return getattr(scene, "pb_agent_sim", None) if scene is not None else None


def find_pose(scene, pose_uid):
    """The ``ScenePose`` with ``uid``, or None."""
    if scene is None or not pose_uid:
        return None
    for pose in getattr(scene, "pose_library", ()):
        if pose.uid == pose_uid:
            return pose
    return None


def pose_icon(pose):
    """Icon id of a pose's packed thumbnail (0 when none). Read-only."""
    if pose is None:
        return 0
    img = getattr(pose, "thumbnail", None)
    if img is None:
        return 0
    preview = img.preview
    if preview is None:
        return 0
    return preview.icon_id


def pose_puppet_ids(pose):
    if pose is None:
        return []
    return [p for p in pose.puppet_ids.split(",") if p]


def pose_puppet_names(pose):
    if pose is None:
        return []
    names = [n for n in pose.puppet_names.split(",") if n]
    ids = pose_puppet_ids(pose)
    if len(names) != len(ids):
        return ids
    return names


def puppet_display_name(scene, puppet_id):
    for item in getattr(scene, "outliner_items", ()):
        if getattr(item, "item_id", None) == puppet_id:
            return item.name
    return puppet_id


def cast_for_tree(scene, tree):
    """The cast item whose brain is ``tree`` (or None)."""
    s = _settings(scene)
    if s is None or tree is None:
        return None
    for item in s.cast:
        if item.brain is not None and item.brain == tree:
            return item
    uid = tree.get(KEY_CAST_UID, 0) if hasattr(tree, "get") else 0
    if uid:
        for item in s.cast:
            if item.uid == uid:
                return item
    return None


def _json(text, default):
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def funnel_for_node(scene, node_id):
    """Post-bake funnel counts for ``node_id`` from ``funnel_json`` (or None)."""
    s = _settings(scene)
    if s is None or not s.funnel_json:
        return None
    data = _json(s.funnel_json, {})
    if not isinstance(data, dict):
        return None
    if node_id in data and isinstance(data[node_id], dict):
        return data[node_id]
    for value in data.values():  # tolerate per-cast nesting
        if isinstance(value, dict) and isinstance(value.get(node_id), dict):
            return value[node_id]
    return None


def funnel_text(counts):
    if not counts:
        return ""
    parts = []
    for key, word in (("contacts", "contacts"), ("oriented", "oriented"),
                      ("bound", "bound")):
        if key in counts:
            parts.append(f"{int(counts[key])} {word}")
    text = " \u2192 ".join(parts)
    extra = []
    if counts.get("blocked"):
        extra.append(f"{int(counts['blocked'])} settle blocked by clash")
    if counts.get("failed_chance"):
        extra.append(f"{int(counts['failed_chance'])} failed chance")
    if extra:
        text = (text + "; " if text else "") + ", ".join(extra)
    return text


def tag_brain_redraw():
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return
    for window in wm.windows:
        screen = window.screen
        if screen is None:
            continue
        for area in screen.areas:
            if area.type == 'NODE_EDITOR':
                area.tag_redraw()


# ---------------------------------------------------------------------------
# Graph helpers
# ---------------------------------------------------------------------------
def find_node_by_id(tree, node_id):
    if tree is None or not node_id:
        return None
    for node in tree.nodes:
        if getattr(node, "node_id", "") == node_id:
            return node
    return None


def _socket_targets(socket, _seen=None):
    """Brain nodes reached from an output socket (following reroutes)."""
    out = []
    seen = _seen if _seen is not None else set()
    for link in socket.links:
        if not link.is_valid or link.is_muted:
            continue
        node = link.to_node
        if node.bl_idname == "NodeReroute":
            if node.name in seen:
                continue
            seen.add(node.name)
            for sock in node.outputs:
                out.extend(_socket_targets(sock, seen))
        elif isinstance(node, PBBrainNodeBase):
            out.append(node)
    return out


def _socket_sources(socket, _seen=None):
    """Brain (node, from_socket) pairs feeding an input socket."""
    out = []
    seen = _seen if _seen is not None else set()
    for link in socket.links:
        if not link.is_valid or link.is_muted:
            continue
        node = link.from_node
        if node.bl_idname == "NodeReroute":
            if node.name in seen:
                continue
            seen.add(node.name)
            for sock in node.inputs:
                out.extend(_socket_sources(sock, seen))
        elif isinstance(node, PBBrainNodeBase):
            out.append((node, link.from_socket))
    return out


def _output(node, name):
    for sock in node.outputs:
        if sock.name == name:
            return sock
    return None


def _sort_nodes(nodes):
    # Top-to-bottom, then left-to-right: a deterministic, visual order.
    return sorted(nodes, key=lambda n: (-n.location.y, n.location.x, n.name))


def next_nodes(tree, node, branch="NEXT"):
    """Nodes a token moves to from ``node``.

    ``branch`` is 'PASS' or 'FAIL' for Proximity / Chance, anything else for
    the single flow output of other nodes (a Pose returns all its racing
    triggers). A Back To node resolves to its target Pose.
    """
    if node is None:
        return []
    if node.bl_idname == "PBNodeBackTo":
        target = find_node_by_id(tree, node.target_node_id)
        return [target] if target is not None else []
    if node.bl_idname in {"PBNodeProximity", "PBNodeChance"}:
        sock = _output(node, "Fail" if branch == "FAIL" else "Pass")
    else:
        sock = node.outputs[0] if len(node.outputs) else None
    if sock is None:
        return []
    return _sort_nodes(_socket_targets(sock))


def upstream_nodes(node):
    if node is None or not len(node.inputs):
        return []
    return [n for n, _s in _socket_sources(node.inputs[0])]


def pose_nodes(tree):
    return [n for n in tree.nodes if n.bl_idname == "PBNodePose"] if tree else []


def _pair_color(node_id):
    if not node_id:
        return PAIR_PALETTE[0]
    return PAIR_PALETTE[sum(ord(c) for c in node_id) % len(PAIR_PALETTE)]


# ---------------------------------------------------------------------------
# Socket
# ---------------------------------------------------------------------------
class PBFlowSocket(NodeSocket):
    """Flow of an agent's attention from one step to the next."""

    bl_idname = SOCKET_TYPE
    bl_label = "Flow"

    def draw(self, context, layout, node, text):
        if self.is_output and self.name == "Fail" and not self.is_linked:
            layout.label(text="Fail (stays, keeps waiting)")
        else:
            layout.label(text=text)

    def draw_color(self, context, node):
        if self.name == "Pass":
            return COLOR_PASS
        if self.name == "Fail":
            return COLOR_FAIL
        return COLOR_FLOW

    @classmethod
    def draw_color_simple(cls):
        return COLOR_FLOW


# ---------------------------------------------------------------------------
# Tree
# ---------------------------------------------------------------------------
class PBBrainTree(NodeTree):
    """What one agent type does: rest in poses, wait, check, bind, react"""

    bl_idname = TREE_TYPE
    bl_label = "Brain Editor"
    bl_icon = 'NODETREE'

    def update(self):
        # Never edit the tree inside update(): defer to a one-shot timer.
        name = self.name
        if name in _PENDING_FIX:
            return
        _PENDING_FIX.add(name)

        def run():
            _PENDING_FIX.discard(name)
            tree = bpy.data.node_groups.get(name)
            if tree is not None and tree.bl_idname == TREE_TYPE:
                try:
                    fix_tree(tree)
                except Exception as exc:
                    print(f"ProteinBlender: brain tree fix-up failed: {exc}")
            return None

        try:
            bpy.app.timers.register(run, first_interval=0.0)
        except Exception:
            _PENDING_FIX.discard(name)


def _reaches(start, goal, max_steps=10000):
    """True when ``goal`` is reachable from ``start`` following valid links."""
    stack = [start]
    seen = set()
    steps = 0
    while stack and steps < max_steps:
        steps += 1
        node = stack.pop()
        if node == goal:
            return True
        if node.name in seen:
            continue
        seen.add(node.name)
        for sock in node.outputs:
            for link in sock.links:
                stack.append(link.to_node)
    return False


def _upstream_pose(node, limit=200):
    """Nearest Pose node at or upstream of ``node`` (breadth first)."""
    queue = [node]
    seen = set()
    while queue and limit > 0:
        limit -= 1
        cur = queue.pop(0)
        if cur.name in seen:
            continue
        seen.add(cur.name)
        if cur.bl_idname == "PBNodePose":
            return cur
        for sock in cur.inputs:
            for link in sock.links:
                queue.append(link.from_node)
    return None


def fix_tree(tree):
    """Deferred tree hygiene: unique node ids, cycles -> Back To, colours."""
    changed = False
    seen_ids = set()
    for node in tree.nodes:
        if not isinstance(node, PBBrainNodeBase):
            continue
        if not node.node_id or node.node_id in seen_ids:
            node.node_id = _new_node_id()
            changed = True
        seen_ids.add(node.node_id)

    # Convert backward (cycle-closing) wires into Back To nodes.
    for _ in range(64):
        cyclic = None
        for link in tree.links:
            src, dst = link.from_node, link.to_node
            if src == dst or _reaches(dst, src):
                cyclic = link
                # Prefer a wire landing straight on a Pose node.
                if dst.bl_idname == "PBNodePose":
                    break
        if cyclic is None:
            break
        from_socket = cyclic.from_socket
        from_node = cyclic.from_node
        target = cyclic.to_node
        if target.bl_idname != "PBNodePose":
            target = _upstream_pose(target)
        target_id = getattr(target, "node_id", "") if target is not None else ""
        tree.links.remove(cyclic)
        changed = True
        if from_node.bl_idname == "NodeReroute" or not isinstance(from_node, PBBrainNodeBase):
            continue
        back = tree.nodes.new("PBNodeBackTo")
        offset = 0
        for i, sock in enumerate(from_node.outputs):
            if sock == from_socket:
                offset = i
        back.location = (from_node.location.x + from_node.width + 60.0,
                         from_node.location.y - 60.0 * offset)
        if target_id:
            back.target_node_id = target_id
        tree.links.new(from_socket, back.inputs[0])

    apply_node_colors(tree)
    if changed:
        tag_brain_redraw()


def apply_node_colors(tree):
    """Colour Back To nodes like their target Pose, and the followed node."""
    follow_id = tree.get(KEY_FOLLOW, "") if hasattr(tree, "get") else ""
    pair = {}
    for node in tree.nodes:
        if node.bl_idname == "PBNodeBackTo" and node.target_node_id:
            pair[node.target_node_id] = _pair_color(node.target_node_id)
    for node in tree.nodes:
        if not isinstance(node, PBBrainNodeBase):
            continue
        color = None
        if follow_id and node.node_id == follow_id:
            color = COLOR_FOLLOW
        elif node.bl_idname == "PBNodeBackTo" and node.target_node_id:
            color = pair.get(node.target_node_id)
        elif node.bl_idname == "PBNodePose" and node.node_id in pair:
            color = pair[node.node_id]
        if color is not None:
            if not node.use_custom_color or tuple(round(c, 4) for c in node.color) != tuple(round(c, 4) for c in color):
                node.use_custom_color = True
                node.color = color
            if not node.get(KEY_COLORED):
                node[KEY_COLORED] = 1
        elif node.get(KEY_COLORED):
            node.use_custom_color = False
            del node[KEY_COLORED]


# ---------------------------------------------------------------------------
# Dynamic enums (pose pickers, partner slot, Back To target)
# ---------------------------------------------------------------------------
def _cache(key, items):
    _ENUM_CACHE[key] = items
    return items


def _pose_items(context, multi_only=False, key="pose"):
    scene = _scene(context)
    items = [("NONE", "Choose a pose\u2026", "No pose chosen", 'QUESTION', 0)]
    for i, pose in enumerate(getattr(scene, "pose_library", ()) if scene else ()):
        if not pose.uid:
            continue
        if multi_only and len(pose_puppet_ids(pose)) < 2:
            continue
        icon = pose_icon(pose)
        desc = ", ".join(pose_puppet_names(pose)) or pose.name
        items.append((pose.uid, pose.name, desc, icon if icon else 'ARMATURE_DATA', len(items)))
    return _cache(key, items)


def _enum_index(items, value):
    for item in items:
        if item[0] == value:
            return item[4]
    return 0


def _pose_choice_items(self, context):
    return _pose_items(context, False, ("pose", self.id_data.name, self.name))


def _pose_choice_get(self):
    items = _pose_items(None, False, ("pose", self.id_data.name, self.name))
    return _enum_index(items, self.pose_uid)


def _pose_choice_set(self, value):
    items = _pose_items(None, False, ("pose", self.id_data.name, self.name))
    for item in items:
        if item[4] == value:
            self.pose_uid = "" if item[0] == "NONE" else item[0]
            return


def _dock_choice_items(self, context):
    return _pose_items(context, True, ("dock", self.id_data.name, self.name))


def _dock_choice_get(self):
    items = _pose_items(None, True, ("dock", self.id_data.name, self.name))
    return _enum_index(items, self.dock_pose_uid)


def _dock_choice_set(self, value):
    items = _pose_items(None, True, ("dock", self.id_data.name, self.name))
    for item in items:
        if item[4] == value:
            self.dock_pose_uid = "" if item[0] == "NONE" else item[0]
            self.partner_slot = ""
            return


def _partner_items(self, context):
    scene = _scene(context)
    pose = find_pose(scene, self.dock_pose_uid)
    tree_cast = cast_for_tree(scene, self.id_data)
    own = tree_cast.puppet_id if tree_cast is not None else ""
    items = [("AUTO", "Partner: automatic", "First puppet in the dock that is not this agent", 'AUTO', 0)]
    for pid, pname in zip(pose_puppet_ids(pose), pose_puppet_names(pose)):
        if pid == own:
            continue
        items.append((pid, pname, f"Partner slot {pname}", 'LINKED', len(items)))
    return _cache(("partner", self.id_data.name, self.name), items)


def _partner_get(self):
    items = _ENUM_CACHE.get(("partner", self.id_data.name, self.name)) or _partner_items(self, None)
    return _enum_index(items, self.partner_slot or "AUTO")


def _partner_set(self, value):
    items = _ENUM_CACHE.get(("partner", self.id_data.name, self.name)) or _partner_items(self, None)
    for item in items:
        if item[4] == value:
            self.partner_slot = "" if item[0] == "AUTO" else item[0]
            return


def _target_items(self, context):
    items = [("NONE", "Choose a Pose node\u2026", "", 'QUESTION', 0)]
    scene = _scene(context)
    for node in _sort_nodes(pose_nodes(self.id_data)):
        pose = find_pose(scene, node.pose_uid)
        label = node.label or (pose.name if pose is not None else node.name)
        icon = pose_icon(pose)
        items.append((node.node_id, label, f"Jump back to {label}", icon if icon else 'ARMATURE_DATA', len(items)))
    return _cache(("target", self.id_data.name, self.name), items)


def _target_get(self):
    items = _target_items(self, None)
    return _enum_index(items, self.target_node_id)


def _target_set(self, value):
    items = _target_items(self, None)
    for item in items:
        if item[4] == value:
            self.target_node_id = "" if item[0] == "NONE" else item[0]
            return


def _redraw_update(self, context):
    tag_brain_redraw()


def _colors_update(self, context):
    try:
        apply_node_colors(self.id_data)
    except Exception:
        pass


def _start_here_update(self, context):
    if not self.start_here:
        return
    for node in pose_nodes(self.id_data):
        if node != self and node.start_here:
            node.start_here = False


# --- Proximity tolerances live on the dock pose's partner entry -------------
def _partner_entry(node):
    """The partner controller ``PuppetTransform`` of the node's dock pose."""
    scene = _scene()
    pose = find_pose(scene, node.dock_pose_uid)
    if pose is None:
        return None
    slot = resolve_partner_slot(scene, node, pose)
    if not slot:
        return None
    fallback = None
    for entry in pose.transforms:
        if entry.puppet_id != slot:
            continue
        if getattr(entry, "has_anchor_relative", False):
            return entry
        if getattr(entry, "is_controller", False):
            fallback = entry
    if fallback is not None and hasattr(fallback, "capture_offset_nm"):
        return fallback
    return None


def _tol_get(attr, key, default):
    def get(self):
        entry = _partner_entry(self)
        if entry is not None and hasattr(entry, attr):
            return getattr(entry, attr)
        return self.get(key, default)
    return get


def _tol_set(attr, key):
    def set_(self, value):
        self[key] = value
        entry = _partner_entry(self)
        if entry is not None and hasattr(entry, attr):
            if getattr(entry, attr) != value:
                setattr(entry, attr, value)
    return set_


TOLERANCE_PRESETS = {
    'TIGHT': (0.3, 25.0),
    'NORMAL': (0.55, 45.0),
    'LOOSE': (0.9, 70.0),
}


def _preset_get(self):
    off, rot = self.capture_offset_nm, self.capture_rotation_deg
    for i, (key, (o, r)) in enumerate(TOLERANCE_PRESETS.items()):
        if abs(off - o) < 1e-3 and abs(rot - r) < 1e-2:
            return i
    return 3


def _preset_set(self, value):
    keys = list(TOLERANCE_PRESETS.keys())
    if 0 <= value < len(keys):
        off, rot = TOLERANCE_PRESETS[keys[value]]
        self.capture_offset_nm = off
        self.capture_rotation_deg = rot


def resolve_partner_slot(scene, node, pose=None):
    """The partner puppet id a Proximity node checks against."""
    if node.partner_slot:
        return node.partner_slot
    pose = pose if pose is not None else find_pose(scene, node.dock_pose_uid)
    tree_cast = cast_for_tree(scene, node.id_data)
    own = tree_cast.puppet_id if tree_cast is not None else ""
    for pid in pose_puppet_ids(pose):
        if pid != own:
            return pid
    return ""


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------
class PBBrainNodeBase:
    """Mixin shared by every brain node."""

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == TREE_TYPE

    def _flow_in(self):
        sock = self.inputs.new(SOCKET_TYPE, "In")
        sock.link_limit = 4095
        return sock

    def _flow_out(self, name):
        return self.outputs.new(SOCKET_TYPE, name)

    def copy(self, node):
        # Keep node_id: whole-tree copies must keep Back To targets intact.
        # A Shift+D duplicate inside one tree gets a fresh id from fix_tree().
        pass

    def _funnel(self, layout, context):
        text = funnel_text(funnel_for_node(_scene(context), self.node_id))
        if text:
            row = layout.row()
            row.scale_y = 0.8
            row.label(text=text, icon='SORTSIZE')

    def _follow_badge(self, layout):
        tree = self.id_data
        if tree.get(KEY_FOLLOW, "") == self.node_id and self.node_id:
            layout.label(text="Followed agent is here", icon='HIDE_OFF')

    def _node_buttons(self, layout, op_id, text, icon):
        op = layout.operator(op_id, text=text, icon=icon)
        op.tree_name = self.id_data.name
        op.node_name = self.name
        return op


class PBNodePose(PBBrainNodeBase, Node):
    """A resting conformation: blends in, then holds while its triggers race"""

    bl_idname = "PBNodePose"
    bl_label = "Pose"
    bl_icon = 'ARMATURE_DATA'
    bl_width_default = 230

    node_id: StringProperty(default="")
    pose_uid: StringProperty(name="Pose", default="", update=_redraw_update)
    pose_choice: EnumProperty(
        name="Pose", description="Saved pose this node rests in",
        items=_pose_choice_items, get=_pose_choice_get, set=_pose_choice_set)
    start_here: BoolProperty(
        name="Start Here", description="Every copy starts in this pose",
        default=False, update=_start_here_update)
    blend_frames: IntProperty(
        name="Blend Time", description="Frames taken to blend into this pose",
        default=10, min=0, max=500)

    def init(self, context):
        self.node_id = _new_node_id()
        self._flow_in()
        self._flow_out("Next")
        if not any(n.start_here for n in pose_nodes(self.id_data) if n != self):
            self.start_here = True

    def draw_label(self):
        if self.label:
            return self.label
        pose = find_pose(_scene(), self.pose_uid)
        return pose.name if pose is not None else "Pose"

    def draw_buttons(self, context, layout):
        scene = _scene(context)
        pose = find_pose(scene, self.pose_uid)
        col = layout.column(align=True)
        if self.pose_uid and pose is None:
            col.alert = True
            col.label(text="Missing pose (deleted)", icon='ERROR')
            col.alert = False
        col.template_icon_view(self, "pose_choice", show_labels=True, scale=6.0, scale_popup=5.0)
        if pose is not None:
            chips = layout.row(align=True)
            chips.scale_y = 0.8
            for name in pose_puppet_names(pose)[:4]:
                chips.label(text=name, icon='OUTLINER_OB_ARMATURE')
        row = layout.row(align=True)
        row.prop(self, "start_here", toggle=True, icon='PLAY' if self.start_here else 'BLANK1')
        row.prop(self, "blend_frames", text="Blend")
        share = exit_share_text(self)
        if share:
            layout.label(text=share, icon='FORCE_HARMONIC')
        self._follow_badge(layout)


class PBNodeWait(PBBrainNodeBase, Node):
    """A dwell: half-life (random, exponential) or a fixed number of frames"""

    bl_idname = "PBNodeWait"
    bl_label = "Wait"
    bl_icon = 'TIME'

    node_id: StringProperty(default="")
    wait_mode: EnumProperty(
        name="Mode",
        items=[
            (spec.WAIT_HALF_LIFE, "Half-life", "Random dwell; half of the copies leave by this time"),
            (spec.WAIT_FIXED, "Fixed", "Always exactly this many frames"),
        ],
        default=spec.WAIT_HALF_LIFE, update=_redraw_update)
    wait_frames: FloatProperty(
        name="Frames", description="Half-life or fixed duration, in frames",
        default=40.0, min=0.0, max=1000000.0)

    def init(self, context):
        self.node_id = _new_node_id()
        self._flow_in()
        self._flow_out("Then")

    def draw_label(self):
        return self.label or "Wait"

    def draw_buttons(self, context, layout):
        layout.prop(self, "wait_mode", expand=True)
        layout.prop(self, "wait_frames", text="Half-life (frames)" if self.wait_mode == spec.WAIT_HALF_LIFE else "Frames")
        s = _settings(_scene(context))
        if s is not None and s.chemistry_clock_enabled and self.wait_frames > 0:
            ms = self.wait_frames * s.chemistry_ms_per_frame
            if self.wait_mode == spec.WAIT_HALF_LIFE:
                rate = LN2 / (ms / 1000.0)
                layout.label(text=f"t\u00bd {ms:.3g} ms \u2248 k {rate:.3g} s\u207b\u00b9", icon='INFO')
            else:
                layout.label(text=f"{ms:.3g} ms", icon='INFO')
        self._follow_badge(layout)


class PBNodeProximity(PBBrainNodeBase, Node):
    """Passes when a partner touches in the docked orientation"""

    bl_idname = "PBNodeProximity"
    bl_label = "Check Proximity & Orientation"
    bl_icon = 'ORIENTATION_GIMBAL'
    bl_width_default = 250

    node_id: StringProperty(default="")
    dock_pose_uid: StringProperty(name="Dock Pose", default="", update=_redraw_update)
    dock_choice: EnumProperty(
        name="Dock", description="Complex pose holding the docked pair",
        items=_dock_choice_items, get=_dock_choice_get, set=_dock_choice_set)
    partner_slot: StringProperty(name="Partner Slot", default="")
    partner_choice: EnumProperty(
        name="Partner", items=_partner_items, get=_partner_get, set=_partner_set)
    capture_offset_nm: FloatProperty(
        name="Offset (nm)", description="How far from the docked position still counts",
        min=0.05, max=10.0,
        get=_tol_get("capture_offset_nm", "_pb_cap_off", 0.55),
        set=_tol_set("capture_offset_nm", "_pb_cap_off"))
    capture_rotation_deg: FloatProperty(
        name="Rotation (\u00b0)", description="How far from the docked orientation still counts (incl. twist)",
        min=5.0, max=180.0,
        get=_tol_get("capture_rotation_deg", "_pb_cap_rot", 45.0),
        set=_tol_set("capture_rotation_deg", "_pb_cap_rot"))
    two_fold_symmetry: BoolProperty(
        name="2-fold Symmetry", description="Partner fits either way round (palindromic DNA)",
        get=_tol_get("two_fold_symmetry", "_pb_two_fold", False),
        set=_tol_set("two_fold_symmetry", "_pb_two_fold"))
    tolerance_preset: EnumProperty(
        name="Tolerance",
        items=[
            ('TIGHT', "Tight", "0.3 nm, 25\u00b0"),
            ('NORMAL', "Normal", "0.55 nm, 45\u00b0"),
            ('LOOSE', "Loose", "0.9 nm, 70\u00b0"),
            ('CUSTOM', "Custom", "Set offset and rotation by hand"),
        ],
        get=_preset_get, set=_preset_set)

    def init(self, context):
        self.node_id = _new_node_id()
        self._flow_in()
        self._flow_out("Pass")
        self._flow_out("Fail")

    def draw_label(self):
        return self.label or "Check Proximity & Orientation"

    def draw_buttons(self, context, layout):
        scene = _scene(context)
        pose = find_pose(scene, self.dock_pose_uid)
        col = layout.column(align=True)
        if self.dock_pose_uid and pose is None:
            col.alert = True
            col.label(text="Dock pose was deleted", icon='ERROR')
            col.alert = False
        if pose is None:
            col.label(text="No dock pose yet", icon='INFO')
            if any(len(pose_puppet_ids(p)) > 1 for p in getattr(scene, "pose_library", ())):
                col.prop(self, "dock_choice", text="")
        else:
            col.template_icon_view(self, "dock_choice", show_labels=True, scale=6.0, scale_popup=5.0)
            col.prop(self, "partner_choice", text="")
        self._node_buttons(layout, "pb_sim.dock_enter",
                           "Edit Dock in 3D\u2026" if pose is not None else "Create Dock in 3D\u2026",
                           'VIEW3D')
        if pose is not None:
            layout.prop(self, "tolerance_preset", expand=True)
            sub = layout.column(align=True)
            sub.prop(self, "capture_offset_nm")
            sub.prop(self, "capture_rotation_deg")
            sub.prop(self, "two_fold_symmetry")
        self._funnel(layout, context)
        self._follow_badge(layout)


class PBNodeChance(PBBrainNodeBase, Node):
    """Instant branch roll: Pass with this probability, otherwise Fail"""

    bl_idname = "PBNodeChance"
    bl_label = "Check Chance"
    bl_icon = 'MOD_NOISE'

    node_id: StringProperty(default="")
    chance_pct: FloatProperty(
        name="Chance %", description="Probability of taking the Pass branch",
        default=65.0, min=0.0, max=100.0, subtype='PERCENTAGE')

    def init(self, context):
        self.node_id = _new_node_id()
        self._flow_in()
        self._flow_out("Pass")
        self._flow_out("Fail")

    def draw_label(self):
        return self.label or "Check Chance"

    def draw_buttons(self, context, layout):
        layout.prop(self, "chance_pct", slider=True)
        p = self.chance_pct / 100.0
        for src in upstream_nodes(self):
            if src.bl_idname == "PBNodeWait" and src.wait_mode == spec.WAIT_HALF_LIFE:
                h = src.wait_frames
                col = layout.column(align=True)
                col.scale_y = 0.8
                col.label(text="Same as two racing half-lives:", icon='INFO')
                pass_h = f"{h / p:.3g}" if p > 0 else "never"
                fail_h = f"{h / (1.0 - p):.3g}" if p < 1 else "never"
                col.label(text=f"Pass {pass_h} fr, Fail {fail_h} fr")
                break
        self._funnel(layout, context)
        self._follow_badge(layout)


class PBNodeBind(PBBrainNodeBase, Node):
    """Claims the partner found by Check Proximity and settles it into the dock"""

    bl_idname = "PBNodeBind"
    bl_label = "Bind"
    bl_icon = 'LINKED'

    node_id: StringProperty(default="")
    settle_mode: EnumProperty(
        name="Settle",
        items=[
            (spec.SETTLE_AUTO, "Auto", "Glide into the dock at a capped physical speed"),
            (spec.SETTLE_FRAMES, "Frames", "Glide into the dock over a set number of frames"),
            (spec.SETTLE_HOLD, "Hold at Contact", "Stay where contact happened"),
        ],
        default=spec.SETTLE_AUTO, update=_redraw_update)
    settle_frames: IntProperty(name="Settle Frames", default=6, min=1, max=500)
    max_settle_nm: FloatProperty(
        name="Max Glide (nm)", description="Largest distance the settle may move the partner",
        default=1.0, min=0.0, max=10.0)
    max_settle_deg: FloatProperty(
        name="Max Turn (\u00b0)", description="Largest rotation the settle may apply",
        default=65.0, min=0.0, max=180.0)

    def init(self, context):
        self.node_id = _new_node_id()
        self._flow_in()
        self._flow_out("Then")

    def draw_label(self):
        return self.label or "Bind"

    def draw_buttons(self, context, layout):
        layout.prop(self, "settle_mode", text="")
        if self.settle_mode == spec.SETTLE_FRAMES:
            layout.prop(self, "settle_frames")
        if self.settle_mode != spec.SETTLE_HOLD:
            col = layout.column(align=True)
            col.prop(self, "max_settle_nm")
            col.prop(self, "max_settle_deg")
        self._follow_badge(layout)


class PBNodeReact(PBBrainNodeBase, Node):
    """Chemistry: split the held partner into products, or swap it for another molecule"""

    bl_idname = "PBNodeReact"
    bl_label = "React"
    bl_icon = 'EXPERIMENTAL'
    bl_width_default = 230

    node_id: StringProperty(default="")
    react_mode: EnumProperty(
        name="Mode",
        items=[
            (spec.REACT_SPLIT, "Split", "Cut the held molecule into product pieces"),
            (spec.REACT_SWAP, "Swap", "Replace the held molecule(s) with a different one"),
        ],
        default=spec.REACT_SPLIT, update=_redraw_update)
    input_cast_uids: StringProperty(
        name="Inputs", description="Comma-separated cast uids consumed (empty = held partner)", default="")
    output_cast_uids: StringProperty(
        name="Outputs", description="Comma-separated cast uids created", default="")
    split_groups_json: StringProperty(
        name="Split Groups", description="JSON list of member-index lists, one per product", default="")

    def init(self, context):
        self.node_id = _new_node_id()
        self._flow_in()
        self._flow_out("Then")

    def draw_label(self):
        return self.label or "React"

    def draw_buttons(self, context, layout):
        scene = _scene(context)
        layout.prop(self, "react_mode", expand=True)
        box = layout.box()
        box.label(text=react_equation(scene, self), icon='EXPERIMENTAL')
        if self.react_mode == spec.REACT_SPLIT:
            groups = _json(self.split_groups_json, [])
            if groups:
                box.label(text=f"{len(groups)} products defined", icon='CHECKMARK')
            else:
                box.label(text="Products not defined yet", icon='ERROR')
            self._node_buttons(layout, "pb_sim.react_cut_partition", "Cut / Partition\u2026", 'SCULPTMODE_HLT')
        else:
            layout.prop(self, "output_cast_uids", text="Products")
        self._follow_badge(layout)


class PBNodeRelease(PBBrainNodeBase, Node):
    """Lets go of the bound partner(s) where they are"""

    bl_idname = "PBNodeRelease"
    bl_label = "Release"
    bl_icon = 'UNLINKED'

    node_id: StringProperty(default="")
    release_all: BoolProperty(name="Release All", default=True)
    overlap_flagged: BoolProperty(default=False)
    overlap_note: StringProperty(default="")

    def init(self, context):
        self.node_id = _new_node_id()
        self._flow_in()
        self._flow_out("Then")

    def draw_label(self):
        return self.label or "Release"

    def draw_buttons(self, context, layout):
        layout.label(text="Frees bound partners in place", icon='INFO')
        if self.overlap_flagged:
            col = layout.column(align=True)
            col.alert = True
            col.label(text=self.overlap_note or "Product starts inside enzyme", icon='ERROR')
            col.alert = False
            self._node_buttons(layout, "pb_sim.pose_from_structure", "New Pose from This", 'ADD')
        self._follow_badge(layout)


class PBNodeBackTo(PBBrainNodeBase, Node):
    """Jump back to an earlier Pose node (no wire spaghetti, no cycles)"""

    bl_idname = "PBNodeBackTo"
    bl_label = "Back To"
    bl_icon = 'LOOP_BACK'
    bl_width_default = 190

    node_id: StringProperty(default="")
    target_node_id: StringProperty(name="Target", default="", update=_colors_update)
    target_choice: EnumProperty(
        name="Back To", items=_target_items, get=_target_get, set=_target_set)

    def init(self, context):
        self.node_id = _new_node_id()
        self._flow_in()

    def draw_label(self):
        target = find_node_by_id(self.id_data, self.target_node_id)
        if target is None:
            return "Back To \u2026"
        pose = find_pose(_scene(), target.pose_uid)
        name = target.label or (pose.name if pose is not None else target.name)
        return f"Back To {name}"

    def draw_buttons(self, context, layout):
        scene = _scene(context)
        target = find_node_by_id(self.id_data, self.target_node_id)
        if self.target_node_id and target is None:
            layout.alert = True
            layout.label(text="Target Pose node is gone", icon='ERROR')
            layout.alert = False
        row = layout.row(align=True)
        if target is not None:
            icon = pose_icon(find_pose(scene, target.pose_uid))
            if icon:
                row.template_icon(icon_value=icon, scale=2.5)
        sub = row.column(align=True)
        sub.prop(self, "target_choice", text="")
        if target is not None:
            op = sub.operator("pb_sim.jump_to_node", text="Jump", icon='VIEWZOOM')
            op.tree_name = self.id_data.name
            op.node_id = self.target_node_id
        self._follow_badge(layout)


NODE_CLASSES = (
    PBNodePose,
    PBNodeWait,
    PBNodeProximity,
    PBNodeChance,
    PBNodeBind,
    PBNodeReact,
    PBNodeRelease,
    PBNodeBackTo,
)

KIND_BY_IDNAME = {
    "PBNodePose": spec.NODE_POSE,
    "PBNodeWait": spec.NODE_WAIT,
    "PBNodeProximity": spec.NODE_PROXIMITY,
    "PBNodeChance": spec.NODE_CHANCE,
    "PBNodeBind": spec.NODE_BIND,
    "PBNodeReact": spec.NODE_REACT,
    "PBNodeRelease": spec.NODE_RELEASE,
    "PBNodeBackTo": spec.NODE_BACK_TO,
}

TRIGGER_IDNAMES = {"PBNodeWait", "PBNodeProximity"}


# ---------------------------------------------------------------------------
# Readouts used by node drawing
# ---------------------------------------------------------------------------
def _branch_name(wait):
    """Short name of a racing Wait branch: its label, else where it leads."""
    if wait.label:
        return wait.label
    downs = next_nodes(wait.id_data, wait)
    if downs:
        down = downs[0]
        if down.label:
            return down.label
        if down.bl_idname == "PBNodePose":
            pose = find_pose(_scene(), down.pose_uid)
            if pose is not None:
                return pose.name
        if down.bl_idname == "PBNodeBackTo":
            return down.draw_label()
        return down.bl_label
    return wait.name


def exit_share_text(pose_node):
    """'Unbind 25%, Commit 75%' when 2+ Wait wires race out of a Pose."""
    children = next_nodes(pose_node.id_data, pose_node)
    waits = [n for n in children if n.bl_idname == "PBNodeWait"]
    if len(waits) < 2:
        return ""
    fixed = [w for w in waits if w.wait_mode == spec.WAIT_FIXED]
    names = [_branch_name(w) for w in waits]
    if fixed:
        shortest = min(fixed, key=lambda w: w.wait_frames)
        others = [w for w in waits if w.wait_mode == spec.WAIT_HALF_LIFE]
        if not others:
            return f"{names[waits.index(shortest)]} always wins"
        # Probability each half-life wait fires before the fixed timer.
        total = sum(LN2 / max(w.wait_frames, 1e-9) for w in others)
        p_any = 1.0 - math.exp(-total * shortest.wait_frames)
        parts = [f"{names[waits.index(w)]} {100.0 * p_any * (LN2 / max(w.wait_frames, 1e-9)) / total:.0f}%"
                 for w in others]
        parts.append(f"{names[waits.index(shortest)]} {100.0 * (1.0 - p_any):.0f}%")
        return ", ".join(parts)
    rates = [LN2 / max(w.wait_frames, 1e-9) for w in waits]
    total = sum(rates)
    extra = " (+ encounters)" if any(n.bl_idname == "PBNodeProximity" for n in children) else ""
    return ", ".join(f"{name} {100.0 * r / total:.0f}%" for name, r in zip(names, rates)) + extra


def _cast_name(scene, uid):
    s = _settings(scene)
    if s is None:
        return "?"
    for item in s.cast:
        if item.uid == uid:
            return item.name
    return "?"


def _uids(text):
    out = []
    for part in (text or "").replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.append(int(part))
    return out


def held_partner_cast(scene, node, limit=64):
    """Cast item of the partner held when ``node`` runs (via upstream Proximity)."""
    queue = [node]
    seen = set()
    while queue and limit > 0:
        limit -= 1
        cur = queue.pop(0)
        if cur.name in seen:
            continue
        seen.add(cur.name)
        if cur.bl_idname == "PBNodeProximity":
            slot = resolve_partner_slot(scene, cur)
            s = _settings(scene)
            if s is not None and slot:
                for item in s.cast:
                    if item.puppet_id == slot and not item.is_derived_product:
                        return item
            return None
        queue.extend(upstream_nodes(cur))
        # Through Back To: any Back To targeting a Pose upstream joins here.
        if cur.bl_idname == "PBNodePose":
            for other in cur.id_data.nodes:
                if other.bl_idname == "PBNodeBackTo" and other.target_node_id == cur.node_id:
                    queue.append(other)
    return None


def react_equation(scene, node):
    inputs = [_cast_name(scene, u) for u in _uids(node.input_cast_uids)]
    if not inputs:
        held = held_partner_cast(scene, node)
        inputs = [held.name] if held is not None else ["S"]
    outputs = [_cast_name(scene, u) for u in _uids(node.output_cast_uids)]
    if not outputs:
        if node.react_mode == spec.REACT_SPLIT:
            groups = _json(node.split_groups_json, [])
            outputs = [f"P{i + 1}" for i in range(max(2, len(groups)))]
        else:
            outputs = ["P"]
    return f"{' + '.join(inputs)} \u2192 {' + '.join(outputs)}"


# ---------------------------------------------------------------------------
# Public API: create / compile / validate / active tree / follow highlight
# ---------------------------------------------------------------------------
def _single_puppet_poses(scene, puppet_id):
    out = []
    for pose in getattr(scene, "pose_library", ()):
        if pose.uid and pose_puppet_ids(pose) == [puppet_id]:
            out.append(pose)
    return out


def create_default_brain(scene, cast_item, populate_poses=True):
    """Make (and assign) a starter brain for ``cast_item``.

    With 2+ single-puppet poses of the cast's puppet the starter is a two-state
    swap (A -> Wait -> B -> Wait -> Back To A); with one pose it is a single
    resting Pose node.
    """
    tree = bpy.data.node_groups.new(f"{cast_item.name} Brain", TREE_TYPE)
    tree[KEY_CAST_UID] = int(cast_item.uid)
    cast_item.brain = tree
    if not populate_poses:
        return tree
    poses = _single_puppet_poses(scene, cast_item.puppet_id)
    if not poses:
        node = tree.nodes.new("PBNodePose")
        node.location = (0.0, 0.0)
        node.start_here = True
        return tree
    first = tree.nodes.new("PBNodePose")
    first.location = (0.0, 0.0)
    first.pose_uid = poses[0].uid
    first.start_here = True
    if len(poses) < 2:
        return tree
    wait_a = tree.nodes.new("PBNodeWait")
    wait_a.location = (300.0, 0.0)
    second = tree.nodes.new("PBNodePose")
    second.location = (560.0, 0.0)
    second.pose_uid = poses[1].uid
    second.start_here = False
    wait_b = tree.nodes.new("PBNodeWait")
    wait_b.location = (860.0, 0.0)
    back = tree.nodes.new("PBNodeBackTo")
    back.location = (1120.0, 0.0)
    back.target_node_id = first.node_id
    tree.links.new(first.outputs[0], wait_a.inputs[0])
    tree.links.new(wait_a.outputs[0], second.inputs[0])
    tree.links.new(second.outputs[0], wait_b.inputs[0])
    tree.links.new(wait_b.outputs[0], back.inputs[0])
    apply_node_colors(tree)
    return tree


def _pose_index(pose_index_map, cast_uid, pose_uid):
    """Index of ``pose_uid`` in the cast's pose list, appending when new."""
    if not pose_uid:
        return -1
    target = pose_index_map
    nested = pose_index_map.get(cast_uid) if isinstance(pose_index_map, dict) else None
    if isinstance(nested, dict):
        target = nested
    if pose_uid not in target:
        target[pose_uid] = len(target)
    return int(target[pose_uid])


def start_pose_node(tree):
    poses = pose_nodes(tree)
    if not poses:
        return None
    flagged = [n for n in poses if n.start_here]
    if flagged:
        return _sort_nodes(flagged)[0]
    roots = [n for n in poses if not upstream_nodes(n)]
    return _sort_nodes(roots or poses)[0]


def compile_brain_tree(scene, cast_item, cast_index_map, pose_index_map, docks_out):
    """Compile ``cast_item.brain`` into a ``spec.BrainSpec`` (None = passive).

    * ``cast_index_map``: {cast uid: type index in SimConfig.cast}
    * ``pose_index_map``: {pose uid: pose index} for this cast. Referenced
      uids missing from it are appended (index = len), so the caller can build
      ``CastSpec.pose_uids`` from it afterwards. A dict keyed by cast uid of
      such dicts is accepted too.
    * ``docks_out``: receives a plain-dict dock request per Proximity node,
      keyed by ``dock_id = "<pose_uid>:<partner_slot>"``, for geometry to turn
      into a ``spec.DockSpec``.
    """
    tree = cast_item.brain
    if tree is None:
        return None
    own_type = int(cast_index_map.get(cast_item.uid, -1))
    puppet_to_type = {}
    s = _settings(scene)
    if s is not None:
        for item in s.cast:
            if item.is_derived_product or item.uid not in cast_index_map:
                continue
            puppet_to_type.setdefault(item.puppet_id, int(cast_index_map[item.uid]))

    def ids(nodes):
        return tuple(n.node_id for n in nodes)

    def first_id(nodes):
        return nodes[0].node_id if nodes else ""

    nodes = {}
    for node in tree.nodes:
        if not isinstance(node, PBBrainNodeBase) or node.mute:
            continue
        kind = KIND_BY_IDNAME[node.bl_idname]
        label = node.label or node.name
        kw = {"node_id": node.node_id, "kind": kind, "label": label}
        idn = node.bl_idname
        if idn == "PBNodePose":
            kw["outputs"] = ids(next_nodes(tree, node))
            kw["pose_uid"] = node.pose_uid
            kw["pose_index"] = _pose_index(pose_index_map, cast_item.uid, node.pose_uid)
            kw["blend_frames"] = int(node.blend_frames)
            frame = node.parent
            if frame is not None and frame.bl_idname == "NodeFrame":
                kw["sequence_group"] = frame.name
                kw["sequence_total_frames"] = int(frame.get("pb_sequence_frames", 0) or 0)
        elif idn == "PBNodeWait":
            kw["outputs"] = (first_id(next_nodes(tree, node)),) if next_nodes(tree, node) else ()
            kw["wait_mode"] = node.wait_mode
            kw["wait_frames"] = float(node.wait_frames)
        elif idn == "PBNodeProximity":
            kw["outputs"] = (first_id(next_nodes(tree, node, "PASS")),
                             first_id(next_nodes(tree, node, "FAIL")))
            slot = resolve_partner_slot(scene, node)
            dock_id = f"{node.dock_pose_uid}:{slot}" if node.dock_pose_uid else ""
            kw["dock_id"] = dock_id
            if dock_id and dock_id not in docks_out:
                docks_out[dock_id] = {
                    "pose_uid": node.dock_pose_uid,
                    "anchor_type": own_type,
                    "partner_type": puppet_to_type.get(slot, -1),
                    "partner_slot": slot,
                    "capture_offset_nm": float(node.capture_offset_nm),
                    "capture_rotation_deg": float(node.capture_rotation_deg),
                    "two_fold_symmetry": bool(node.two_fold_symmetry),
                }
        elif idn == "PBNodeChance":
            kw["outputs"] = (first_id(next_nodes(tree, node, "PASS")),
                             first_id(next_nodes(tree, node, "FAIL")))
            kw["chance"] = float(node.chance_pct) / 100.0
            ups = upstream_nodes(node)
            downs = next_nodes(tree, node, "PASS")
            kw["use_contact_hazard"] = bool(
                any(u.bl_idname == "PBNodeProximity" for u in ups)
                and any(d.bl_idname == "PBNodeBind" for d in downs))
        elif idn == "PBNodeBind":
            kw["outputs"] = (first_id(next_nodes(tree, node)),) if next_nodes(tree, node) else ()
            kw["settle_mode"] = node.settle_mode
            kw["settle_frames"] = int(node.settle_frames)
            kw["max_settle_nm"] = float(node.max_settle_nm)
            kw["max_settle_deg"] = float(node.max_settle_deg)
        elif idn == "PBNodeReact":
            kw["outputs"] = (first_id(next_nodes(tree, node)),) if next_nodes(tree, node) else ()
            in_uids = _uids(node.input_cast_uids)
            if not in_uids:
                held = held_partner_cast(scene, node)
                in_uids = [held.uid] if held is not None else []
            out_uids = _uids(node.output_cast_uids)
            groups = _json(node.split_groups_json, [])
            groups = tuple(tuple(int(i) for i in g) for g in groups if isinstance(g, (list, tuple)))
            kw["react"] = spec.ReactSpec(
                mode=node.react_mode,
                input_types=tuple(int(cast_index_map[u]) for u in in_uids if u in cast_index_map),
                output_types=tuple(int(cast_index_map[u]) for u in out_uids if u in cast_index_map),
                split_member_groups=groups if node.react_mode == spec.REACT_SPLIT else (),
            )
        elif idn == "PBNodeRelease":
            kw["outputs"] = (first_id(next_nodes(tree, node)),) if next_nodes(tree, node) else ()
            kw["release_all"] = bool(node.release_all)
        elif idn == "PBNodeBackTo":
            kw["outputs"] = ()
            kw["target_node_id"] = node.target_node_id
        nodes[node.node_id] = spec.NodeSpec(**kw)

    start = start_pose_node(tree)
    start_id = start.node_id if start is not None and start.node_id in nodes else ""
    if start_id:
        nodes[start_id] = _replace(nodes[start_id], is_start=True)
    return spec.BrainSpec(name=tree.name, start_node_id=start_id, nodes=nodes)


def _replace(node_spec, **changes):
    import dataclasses
    return dataclasses.replace(node_spec, **changes)


def _label(node):
    return node.label or node.bl_label


def validate_brain_tree(scene, cast_item):
    """Plain-word problems with ``cast_item``'s brain (empty list = fine)."""
    tree = cast_item.brain
    if tree is None:
        return []
    problems = []
    name = cast_item.name
    s = _settings(scene)
    cast_puppets = {item.puppet_id for item in s.cast} if s is not None else set()
    poses = pose_nodes(tree)
    if not poses:
        return [f"{name}: the brain has no Pose node"]
    starts = [n for n in poses if n.start_here]
    if len(starts) > 1:
        problems.append(f"{name}: more than one Pose is ticked Start Here")

    for node in tree.nodes:
        if not isinstance(node, PBBrainNodeBase) or node.mute:
            continue
        idn = node.bl_idname
        label = _label(node)
        ups = upstream_nodes(node)
        if idn != "PBNodePose" and not ups:
            problems.append(f"{name}: '{label}' is not connected to anything before it")
        if idn == "PBNodePose":
            pose = find_pose(scene, node.pose_uid)
            if not node.pose_uid:
                problems.append(f"{name}: Pose node '{label}' has no pose chosen")
            elif pose is None:
                problems.append(f"{name}: Pose node '{label}' uses a pose that was deleted")
            elif cast_item.puppet_id and cast_item.puppet_id not in pose_puppet_ids(pose):
                problems.append(f"{name}: pose '{pose.name}' does not include {name}")
        elif idn == "PBNodeWait":
            if not any(u.bl_idname == "PBNodePose" for u in ups) and ups:
                problems.append(f"{name}: Wait '{label}' must come straight after a Pose")
            if node.wait_frames <= 0:
                problems.append(f"{name}: Wait '{label}' has zero time")
            if not next_nodes(tree, node):
                problems.append(f"{name}: Wait '{label}' leads nowhere")
        elif idn == "PBNodeProximity":
            pose = find_pose(scene, node.dock_pose_uid)
            if not node.dock_pose_uid:
                problems.append(f"{name}: '{label}' needs a dock (Edit Dock in 3D\u2026)")
            elif pose is None:
                problems.append(f"{name}: '{label}' uses a dock pose that was deleted")
            else:
                slot = resolve_partner_slot(scene, node, pose)
                if not slot:
                    problems.append(f"{name}: dock '{pose.name}' has no partner besides {name}")
                elif slot not in cast_puppets:
                    problems.append(
                        f"{name}: partner {puppet_display_name(scene, slot)} of dock "
                        f"'{pose.name}' is not in the simulation cast")
            if ups and not any(u.bl_idname == "PBNodePose" for u in ups):
                problems.append(f"{name}: '{label}' must come straight after a Pose")
            if not next_nodes(tree, node, "PASS"):
                problems.append(f"{name}: '{label}' Pass leads nowhere")
        elif idn == "PBNodeBind":
            if held_partner_cast(scene, node) is None and not _has_upstream(node, "PBNodeProximity"):
                problems.append(f"{name}: Bind '{label}' has no Check Proximity before it")
            downs = next_nodes(tree, node)
            if not downs or downs[0].bl_idname != "PBNodePose":
                problems.append(f"{name}: Bind '{label}' should lead into a Pose holding the partner")
        elif idn == "PBNodeReact":
            if node.react_mode == spec.REACT_SPLIT and not _json(node.split_groups_json, []):
                problems.append(f"{name}: React '{label}' needs Cut / Partition")
            if node.react_mode == spec.REACT_SWAP and not _uids(node.output_cast_uids):
                problems.append(f"{name}: React '{label}' has no product chosen")
        elif idn == "PBNodeBackTo":
            target = find_node_by_id(tree, node.target_node_id)
            if target is None:
                problems.append(f"{name}: Back To '{label}' has no target Pose")
    problems.extend(_instant_loops(scene, tree, name))
    return problems


def _has_upstream(node, idname, limit=64):
    queue = list(upstream_nodes(node))
    seen = set()
    while queue and limit > 0:
        limit -= 1
        cur = queue.pop(0)
        if cur.name in seen:
            continue
        seen.add(cur.name)
        if cur.bl_idname == idname:
            return True
        queue.extend(upstream_nodes(cur))
    return False


def _instant_successors(tree, pose):
    """Pose nodes reachable from ``pose`` in zero time (no Wait / Proximity)."""
    out = set()
    stack = list(next_nodes(tree, pose))
    seen = set()
    while stack:
        node = stack.pop()
        if node.name in seen:
            continue
        seen.add(node.name)
        if node.bl_idname in TRIGGER_IDNAMES:
            continue
        if node.bl_idname == "PBNodePose":
            out.add(node.name)
            continue
        if node.bl_idname in {"PBNodeProximity", "PBNodeChance"}:
            stack.extend(next_nodes(tree, node, "PASS"))
            stack.extend(next_nodes(tree, node, "FAIL"))
        else:
            stack.extend(next_nodes(tree, node))
    return out


def _instant_loops(scene, tree, name):
    zero = {n.name: n for n in pose_nodes(tree) if n.blend_frames == 0}
    graph = {n: {m for m in _instant_successors(tree, zero[n]) if m in zero} for n in zero}
    problems = []
    for start in graph:
        stack = list(graph[start])
        seen = set()
        while stack:
            cur = stack.pop()
            if cur == start:
                problems.append(f"{name}: '{_label(zero[start])}' loops back instantly - add a Wait or Blend Time")
                break
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(graph.get(cur, ()))
    return problems


def get_active_brain_tree(context):
    """The brain tree being edited in this Node Editor, else the active cast's."""
    space = getattr(context, "space_data", None)
    if space is not None and getattr(space, "type", "") == 'NODE_EDITOR' \
            and getattr(space, "tree_type", "") == TREE_TYPE:
        tree = space.edit_tree or space.node_tree
        if tree is not None:
            return tree
    s = _settings(getattr(context, "scene", None))
    if s is None or not len(s.cast):
        return None
    index = min(max(s.cast_index, 0), len(s.cast) - 1)
    return s.cast[index].brain


def _timeline(scene):
    s = _settings(scene)
    if s is None or not s.node_timeline_json:
        return {}
    data = _json(s.node_timeline_json, {})
    return data.get("agents", data) if isinstance(data, dict) else {}


def followed_node_id(scene, frame):
    """(cast_uid, node_id) of the followed agent at ``frame`` (or (0, ''))."""
    s = _settings(scene)
    if s is None or not s.follow_agent_name:
        return 0, ""
    entry = _timeline(scene).get(s.follow_agent_name)
    if not isinstance(entry, dict):
        return 0, ""
    cast_uid = int(entry.get("cast_uid", 0) or 0)
    runs = entry.get("runs")
    node_id = ""
    if isinstance(runs, list):
        for run in runs:
            if not isinstance(run, (list, tuple)) or len(run) < 2:
                continue
            if run[0] <= frame:
                node_id = run[1] or ""
            else:
                break
    else:
        per_frame = entry.get("nodes")
        if isinstance(per_frame, list) and per_frame:
            i = min(max(int(frame) - s.frame_start, 0), len(per_frame) - 1)
            node_id = per_frame[i] or ""
    return cast_uid, node_id


def highlight_followed_node(scene, frame):
    """Light up the followed agent's active node in its brain tree."""
    s = _settings(scene)
    if s is None:
        return
    cast_uid, node_id = followed_node_id(scene, frame)
    changed = False
    for item in s.cast:
        tree = item.brain
        if tree is None:
            continue
        want = node_id if item.uid == cast_uid else ""
        if tree.get(KEY_FOLLOW, "") != want:
            tree[KEY_FOLLOW] = want
            apply_node_colors(tree)
            changed = True
    if changed:
        tag_brain_redraw()


def events(scene):
    s = _settings(scene)
    if s is None or not s.event_log_json:
        return []
    data = _json(s.event_log_json, [])
    if isinstance(data, dict):
        data = data.get("events", [])
    return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []


def event_text(event):
    if not event:
        return ""
    if event.get("text"):
        return str(event["text"])
    who = event.get("agent_name") or f"Agent {event.get('agent', '?')}"
    reason = event.get("reason") or str(event.get("kind", "")).replace("_", " ").lower()
    return f"Frame {event.get('frame', '?')}: {who} {reason}"


# ---------------------------------------------------------------------------
# Add menu, header, N-panel
# ---------------------------------------------------------------------------
ADD_MENU = (
    ("States", (("PBNodePose", "Pose", 'ARMATURE_DATA'),)),
    ("Triggers", (("PBNodeWait", "Wait", 'TIME'),
                  ("PBNodeProximity", "Check Proximity & Orientation", 'ORIENTATION_GIMBAL'))),
    ("Decisions", (("PBNodeChance", "Check Chance", 'MOD_NOISE'),)),
    ("Actions", (("PBNodeBind", "Bind", 'LINKED'),
                 ("PBNodeReact", "React", 'EXPERIMENTAL'),
                 ("PBNodeRelease", "Release", 'UNLINKED'))),
    ("Flow", (("PBNodeBackTo", "Back To", 'LOOP_BACK'),)),
)


def _in_brain_editor(context):
    space = getattr(context, "space_data", None)
    return space is not None and getattr(space, "tree_type", "") == TREE_TYPE


def _draw_add_menu(self, context):
    if not _in_brain_editor(context):
        return
    layout = self.layout
    for i, (heading, entries) in enumerate(ADD_MENU):
        if i:
            layout.separator()
        for idname, label, icon in entries:
            op = layout.operator("node.add_node", text=label, icon=icon)
            op.type = idname
            op.use_transform = True


class PB_MT_brain_agent_select(Menu):
    bl_idname = "PB_MT_brain_agent_select"
    bl_label = "Agent"

    def draw(self, context):
        layout = self.layout
        s = _settings(context.scene)
        if s is None or not len(s.cast):
            layout.label(text="No agents yet")
            return
        for item in s.cast:
            text = item.name if item.brain is not None else f"{item.name} (diffuse only)"
            layout.operator("pb_sim.edit_brain", text=text,
                            icon='NODETREE' if item.brain is not None else 'FORCE_BROWNIAN').cast_uid = item.uid


def _draw_header(self, context):
    if not _in_brain_editor(context):
        return
    layout = self.layout
    scene = context.scene
    s = _settings(scene)
    if s is None:
        return
    tree = get_active_brain_tree(context)
    cast = cast_for_tree(scene, tree)
    layout.separator()
    layout.menu("PB_MT_brain_agent_select",
                text=cast.name if cast is not None else "Choose Agent", icon='COMMUNITY')
    if cast is not None:
        try:
            problems = validate_brain_tree(scene, cast)
        except Exception as exc:
            problems = [str(exc)]
        sub = layout.row()
        if problems:
            sub.alert = True
            sub.label(text=f"{len(problems)} problem{'s' if len(problems) != 1 else ''}", icon='ERROR')
        else:
            sub.label(text="Ready", icon='CHECKMARK')
    evs = events(scene)
    if evs:
        index = min(max(s.active_event_index, 0), len(evs) - 1)
        row = layout.row(align=True)
        row.operator("pb_sim.event_nav", text="", icon='TRIA_LEFT').direction = 'PREV'
        row.label(text=event_text(evs[index])[:90])
        row.operator("pb_sim.event_nav", text="Next Event", icon='TRIA_RIGHT').direction = 'NEXT'
    layout.separator()
    row = layout.row(align=True)
    row.operator("pb_sim.simulate", text="Simulate", icon='PLAY')
    row.operator("pb_sim.return_to_pb_workspace", text="Protein Blender", icon='LOOP_BACK')


class PB_PT_brain_inspector(Panel):
    bl_idname = "PB_PT_brain_inspector"
    bl_label = "Brain"
    bl_space_type = 'NODE_EDITOR'
    bl_region_type = 'UI'
    bl_category = "Brain"

    @classmethod
    def poll(cls, context):
        return _in_brain_editor(context) and _settings(context.scene) is not None

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        s = _settings(scene)
        tree = get_active_brain_tree(context)
        cast = cast_for_tree(scene, tree)
        if cast is None:
            layout.label(text="Open a brain from the agent menu", icon='INFO')
            return

        # Problems
        problems = validate_brain_tree(scene, cast)
        if problems:
            box = layout.box()
            box.alert = True
            for text in problems[:8]:
                box.label(text=text.split(": ", 1)[-1], icon='ERROR')

        # Test on Puppet
        box = layout.box()
        box.label(text="Test on Puppet", icon='ARMATURE_DATA')
        testing = s.test_puppet_active and s.test_puppet_cast_uid == cast.uid
        if not testing:
            op = box.operator("pb_sim.test_on_puppet", text="Start Test", icon='PLAY')
            op.action = 'START'
            op.cast_uid = cast.uid
        else:
            node = find_node_by_id(tree, s.test_puppet_node_id)
            box.label(text=f"At: {_label(node) if node is not None else '?'}", icon='RIGHTARROW')
            row = box.row(align=True)
            if node is not None and node.bl_idname in {"PBNodeProximity", "PBNodeChance"}:
                op = row.operator("pb_sim.test_on_puppet", text="Pass", icon='CHECKMARK')
                op.action = 'PASS'
                op.cast_uid = cast.uid
                op = row.operator("pb_sim.test_on_puppet", text="Fail", icon='X')
                op.action = 'FAIL'
                op.cast_uid = cast.uid
            else:
                op = row.operator("pb_sim.test_on_puppet", text="Next", icon='TRIA_RIGHT')
                op.action = 'NEXT'
                op.cast_uid = cast.uid
            row = box.row(align=True)
            op = row.operator("pb_sim.test_on_puppet", text="Play Sequence", icon='PLAY')
            op.action = 'PLAY_SEQUENCE'
            op.cast_uid = cast.uid
            op = row.operator("pb_sim.test_on_puppet", text="Stop", icon='CANCEL')
            op.action = 'STOP'
            op.cast_uid = cast.uid
            log = _json(s.test_puppet_log_json, [])
            if isinstance(log, list) and log:
                col = box.column(align=True)
                col.scale_y = 0.8
                for line in log[-5:]:
                    col.label(text=str(line))

        # Follow Agent & events (after a bake)
        if s.output_collection is not None or s.event_log_json:
            box = layout.box()
            box.label(text="Follow Agent", icon='HIDE_OFF')
            if s.output_collection is not None:
                box.prop_search(s, "follow_agent_name", s.output_collection, "all_objects", text="")
            else:
                box.prop(s, "follow_agent_name", text="")
            evs = events(scene)
            if evs:
                index = min(max(s.active_event_index, 0), len(evs) - 1)
                row = box.row(align=True)
                row.operator("pb_sim.event_nav", text="Prev Event", icon='TRIA_LEFT').direction = 'PREV'
                row.operator("pb_sim.event_nav", text="Next Event", icon='TRIA_RIGHT').direction = 'NEXT'
                col = box.column(align=True)
                col.scale_y = 0.85
                text = event_text(evs[index])
                for i in range(0, len(text), 42):
                    col.label(text=text[i:i + 42])

        # Pose palette
        box = layout.box()
        box.label(text="Pose Palette", icon='ARMATURE_DATA')
        poses = [p for p in getattr(scene, "pose_library", ())
                 if p.uid and cast.puppet_id in pose_puppet_ids(p)]
        if not poses:
            box.label(text="No poses of this agent yet", icon='INFO')
        grid = box.grid_flow(row_major=True, columns=2, even_columns=True, align=True)
        for pose in poses:
            cell = grid.column(align=True)
            icon = pose_icon(pose)
            if icon:
                cell.template_icon(icon_value=icon, scale=4.0)
            op = cell.operator("pb_sim.add_pose_node", text=pose.name,
                               icon='ADD' if not icon else 'NONE')
            op.tree_name = tree.name
            op.pose_uid = pose.uid


CLASSES = (
    PBFlowSocket,
    PBBrainTree,
    *NODE_CLASSES,
    PB_MT_brain_agent_select,
    PB_PT_brain_inspector,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    if hasattr(bpy.types, "NODE_MT_add"):
        bpy.types.NODE_MT_add.append(_draw_add_menu)
    bpy.types.NODE_HT_header.append(_draw_header)


def unregister():
    try:
        bpy.types.NODE_HT_header.remove(_draw_header)
    except Exception:
        pass
    if hasattr(bpy.types, "NODE_MT_add"):
        try:
            bpy.types.NODE_MT_add.remove(_draw_add_menu)
        except Exception:
            pass
    for cls in reversed(CLASSES):
        if getattr(cls, "is_registered", False):
            bpy.utils.unregister_class(cls)
    _ENUM_CACHE.clear()
    _PENDING_FIX.clear()
