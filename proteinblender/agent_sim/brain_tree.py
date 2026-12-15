"""The ``PBBrainTree`` node editor: an agent's decision tree.

Eight node types (Pose, Wait, Check Proximity & Orientation, Check Chance,
Bind, React, Release, Back To) wired with ``PBFlowSocket`` flow sockets.
``compile_brain_tree`` turns a tree into the bpy-free ``spec.BrainSpec`` the
engine runs; ``validate_brain_tree`` reports plain-word problems.

NOTE: no postponed (future) annotations here - Blender reads the
property annotations on the node/socket/tree classes at registration time.
"""

from functools import lru_cache
import json
import math
import time
import uuid

import bpy
from bpy.props import (
    BoolProperty,
    EnumProperty,
    FloatProperty,
    IntProperty,
    StringProperty,
)
from bpy.app.handlers import persistent
from bpy.types import Menu, Node, NodeSocket, NodeTree, Operator, Panel

from . import spec
from ..core import pose_colors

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

# Draw-time caches: parsed JSON blobs (keyed by the text itself) and
# memoised expensive results (validation, bake signature).
_JSON_CACHE = {}
_JSON_CACHE_MAX = 16
_MEMO_CACHE = {}

# ID-property tag the bake puts on every simulated instance root.
KEY_SIM_CAST_UID = "pb_sim_cast_uid"


class BrainCompileError(ValueError):
    """A brain cannot be compiled without silently changing what it does."""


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


def _json_cached(text, default):
    """``_json`` for draw code: parses each distinct blob once.

    The returned object is shared - callers must treat it as read-only.
    """
    if not text:
        return default
    hit = _JSON_CACHE.get(text)
    if hit is None:
        try:
            hit = (True, json.loads(text))
        except (TypeError, ValueError):
            hit = (False, None)
        if len(_JSON_CACHE) >= _JSON_CACHE_MAX:
            _JSON_CACHE.clear()
        _JSON_CACHE[text] = hit
    return hit[1] if hit[0] else default


def _memo(key, compute, ttl=0.5):
    """``compute()`` cached under ``key`` for up to ``ttl`` seconds (no timers).

    Keys include the depsgraph generation and cheap fingerprints of the
    relevant trees / cast / poses, so edits invalidate immediately; ``ttl``
    additionally bounds staleness for indirect edits that do not fire a
    depsgraph update.
    """
    now = time.monotonic()
    hit = _MEMO_CACHE.get(key)
    if hit is not None and (ttl <= 0.0 or now - hit[0] < ttl):
        return hit[1]
    value = compute()
    if len(_MEMO_CACHE) > 256:
        _MEMO_CACHE.clear()
    _MEMO_CACHE[key] = (now, value)
    return value


# Bumped on every depsgraph update (any data edit, undo, load, frame change).
_GENERATION = [0]


@persistent
def _bump_generation(*_args):
    _GENERATION[0] += 1


def _tree_fingerprint(tree):
    """Cheap hash of every node/frame/link property that validation or compile reads."""
    if tree is None:
        return None
    parts = [tree.name, len(tree.nodes), len(tree.links)]
    for node in tree.nodes:
        parent = node.parent
        frame_seq = (int(node.get("pb_sequence_frames", 0) or 0)
                     if node.bl_idname == "NodeFrame" else 0)
        parts.append((
            node.name, node.bl_idname, bool(node.mute), node.label,
            round(node.location.x), round(node.location.y),
            parent.name if parent is not None else "",
            frame_seq,
            getattr(node, "node_id", ""), getattr(node, "pose_uid", ""),
            getattr(node, "color_uid", ""), getattr(node, "color_transition", ""),
            getattr(node, "color_unit", ""), getattr(node, "color_frames", 0),
            getattr(node, "color_seconds", 0.0),
            bool(getattr(node, "start_here", False)), int(getattr(node, "blend_frames", 0)),
            getattr(node, "wait_mode", ""),
            (node.wait_min_frames, node.wait_max_frames)
            if getattr(node, "wait_mode", "") == spec.WAIT_RANDOM
            else float(getattr(node, "wait_frames", 0.0)),
            getattr(node, "dock_pose_uid", ""), getattr(node, "partner_slot", ""),
            round(float(getattr(node, "capture_offset_nm", 0.0)), 4),
            round(float(getattr(node, "capture_rotation_deg", 0.0)), 4),
            bool(getattr(node, "two_fold_symmetry", False)),
            round(float(getattr(node, "chance_pct", 0.0)), 4),
            getattr(node, "settle_mode", ""), int(getattr(node, "settle_frames", 0)),
            round(float(getattr(node, "max_settle_nm", 0.0)), 4),
            round(float(getattr(node, "max_settle_deg", 0.0)), 4),
            getattr(node, "react_mode", ""), getattr(node, "input_cast_uids", ""),
            getattr(node, "output_cast_uids", ""), getattr(node, "split_groups_json", ""),
            bool(getattr(node, "release_all", True)),
            getattr(node, "target_node_id", ""),
        ))
    for link in tree.links:
        parts.append((link.from_node.name, link.from_socket.identifier,
                      link.to_node.name, link.to_socket.identifier,
                      bool(link.is_muted), bool(link.is_valid)))
    return hash(tuple(parts))


def _scene_sim_fingerprint(scene):
    """Cheap hash of cast, pose-library membership, box, and run settings."""
    s = _settings(scene)
    if s is None:
        return None
    cast_sig = tuple(
        (int(c.uid), c.name, c.puppet_id, int(c.count),
         round(float(c.mobility), 4), round(float(c.tumbling), 4),
         bool(getattr(c, "is_derived_product", False)),
         int(getattr(c, "source_cast_uid", 0)),
         getattr(c, "source_member_indices_json", ""),
         c.brain.name if c.brain is not None else "")
        for c in s.cast
    )
    pose_sig = tuple(
        (p.uid, p.name, p.puppet_ids, tuple(v.uid for v in p.color_variants))
        for p in getattr(scene, "pose_library", ())
    )
    box = s.box
    box_sig = (
        box.name if box is not None else "",
        tuple(round(float(v), 4) for row in box.matrix_world for v in row) if box is not None else (),
        tuple(round(float(v), 4) for v in s.box_size_nm),
        s.wall_mode, scene.render.fps, scene.render.fps_base,
        int(s.frame_start), int(s.frames), round(float(s.ns_per_frame), 6), int(s.seed),
        bool(s.skip_idle_wait), bool(s.hide_originals),
        bool(s.chemistry_clock_enabled), round(float(s.chemistry_ms_per_frame), 6),
    )
    return hash((cast_sig, pose_sig, box_sig))


def invalidate_draw_caches():
    """Forget memoised validation / signature results."""
    _MEMO_CACHE.clear()


def funnel_for_node(scene, node_id):
    """Post-bake funnel counts for ``node_id`` from ``funnel_json`` (or None)."""
    s = _settings(scene)
    if s is None or not s.funnel_json:
        return None
    data = _json_cached(s.funnel_json, {})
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
            if node.name in seen or node.mute:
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
            if node.name in seen or node.mute:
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
    """Nodes a token moves to from ``node`` using the executable graph.

    ``branch`` is 'PASS' or 'FAIL' for Proximity / Chance ('NEXT' returns []
    so an unwired Fail never falls through to Pass); 'NEXT' for every other
    node (a Pose returns all its racing triggers; Back To returns its active
    target Pose).
    """
    if tree is None or node is None or not _is_active_brain_node(node):
        return []
    nodes, edges = active_nodes_and_edges(tree)
    branches = edges.get(node.node_id)
    if branches is None:
        return []
    key = branch if branch in ("NEXT", "PASS", "FAIL") else "NEXT"
    return [nodes[nid] for nid in branches[key] if nid in nodes]


def upstream_nodes(node):
    if node is None or not len(node.inputs):
        return []
    return [n for n, _s in _socket_sources(node.inputs[0]) if not n.mute]


def pose_nodes(tree):
    return [n for n in tree.nodes if n.bl_idname == "PBNodePose"] if tree else []


BRANCHED_IDNAMES = {"PBNodeProximity", "PBNodeChance"}


def _is_active_brain_node(node):
    return isinstance(node, PBBrainNodeBase) and not node.mute and bool(node.node_id)


def active_nodes_and_edges(tree):
    """The executable graph of ``tree``, exactly as the compiler sees it.

    Returns ``(nodes, edges)``:

    * ``nodes``: ``{node_id: node}`` of every unmuted brain node, in the
      deterministic visual order (top-to-bottom, left-to-right, name). When
      two nodes share a ``node_id`` (a Shift+D not yet fixed up) the first in
      that order wins.
    * ``edges``: ``{node_id: {"NEXT": ids, "PASS": ids, "FAIL": ids}}`` with
      every key present for every node. Proximity / Chance nodes only fill
      PASS / FAIL (NEXT is always empty - an unwired Fail never falls through
      to Pass); every other node only fills NEXT. A Pose lists all its racing
      triggers; Wait / Bind / React / Release execute only ``NEXT[0]``. A
      Back To's NEXT is ``(target_id,)`` when its target is an active Pose.

    Muted links and muted reroutes are never followed (reroutes are walked
    through), and edges never point at muted or otherwise dropped nodes.
    The returned node references are only valid until the tree changes -
    never keep them across ``tree.nodes.new()``.
    """
    nodes = {}
    edges = {}
    if tree is None:
        return nodes, edges
    for node in _sort_nodes([n for n in tree.nodes if _is_active_brain_node(n)]):
        if node.node_id not in nodes:
            nodes[node.node_id] = node

    def targets(sock):
        out = []
        if sock is None:
            return out
        for tgt in _sort_nodes(_socket_targets(sock)):
            nid = tgt.node_id if _is_active_brain_node(tgt) else ""
            if nid and nid in nodes and nid not in out:
                out.append(nid)
        return tuple(out)

    for nid, node in nodes.items():
        branches = {"NEXT": (), "PASS": (), "FAIL": ()}
        idn = node.bl_idname
        if idn == "PBNodeBackTo":
            target = nodes.get(node.target_node_id) if node.target_node_id else None
            if target is not None and target.bl_idname == "PBNodePose":
                branches["NEXT"] = (node.target_node_id,)
        elif idn in BRANCHED_IDNAMES:
            branches["PASS"] = targets(_output(node, "Pass"))
            branches["FAIL"] = targets(_output(node, "Fail"))
        elif len(node.outputs):
            branches["NEXT"] = targets(node.outputs[0])
        edges[nid] = branches
    return nodes, edges


def _incoming(edges, include_back_to=True, nodes=None):
    """``{node_id: [source node_id, ...]}`` from an ``edges`` map."""
    inc = {nid: [] for nid in edges}
    for src, branches in edges.items():
        if not include_back_to and nodes is not None \
                and nodes[src].bl_idname == "PBNodeBackTo":
            continue
        for key in ("NEXT", "PASS", "FAIL"):
            for dst in branches[key]:
                if dst in inc and src not in inc[dst]:
                    inc[dst].append(src)
    return inc


def _start_from_graph(nodes, edges):
    poses = [n for n in nodes.values() if n.bl_idname == "PBNodePose"]
    if not poses:
        return None
    flagged = [n for n in poses if n.start_here]
    if flagged:
        return flagged[0]  # ``nodes`` is already in visual order
    inc = _incoming(edges, include_back_to=False, nodes=nodes)
    roots = [n for n in poses if not inc.get(n.node_id)]
    return (roots or poses)[0]


def resolve_start_node(tree):
    """The Pose node every copy starts in - the compiler's exact rule.

    Among unmuted Pose nodes: the first ticked Start Here (visual order), else
    the first with no incoming wire (Back To jumps do not count), else the
    first Pose. A muted Pose is never the start. None when there is no
    unmuted Pose node.
    """
    nodes, edges = active_nodes_and_edges(tree)
    return _start_from_graph(nodes, edges)


def resolve_dock_partner(scene, anchor_puppet_id, pose, explicit_slot=""):
    """The partner puppet id a dock checks against (single shared resolver).

    * ``explicit_slot`` (a puppet id chosen by the user, or a cast uid string
      when it is not already a puppet id) always wins; the validator reports
      it when it is not a partner in ``pose``. ``""`` or ``"AUTO"`` triggers
      automatic selection.
    * Otherwise, with a ``pose``: the first puppet of the pose (pose order)
      that is not the anchor and is a hand-added cast member; failing that,
      the first puppet of the pose that is not the anchor.
    * Without a pose (a dock not created yet): the first hand-added cast
      member (cast order) that is not the anchor.

    Returns ``""`` when nothing qualifies.
    """
    if isinstance(pose, str):
        pose = find_pose(scene, pose)
    s = _settings(scene)
    cast_puppets = []
    cast_by_uid = {}
    if s is not None:
        for item in s.cast:
            if getattr(item, "is_derived_product", False) or not item.puppet_id:
                continue
            cast_by_uid[int(item.uid)] = item.puppet_id
            if item.puppet_id not in cast_puppets:
                cast_puppets.append(item.puppet_id)
    pose_ids = pose_puppet_ids(pose) if pose is not None else []
    explicit = (explicit_slot or "").strip()
    if explicit and explicit != "AUTO":
        if explicit not in pose_ids and explicit not in cast_puppets and explicit.isdigit():
            mapped = cast_by_uid.get(int(explicit))
            if mapped:
                return mapped
        return explicit
    if pose is not None:
        others = [pid for pid in pose_ids if pid != anchor_puppet_id]
        for pid in others:
            if pid in cast_puppets:
                return pid
        return others[0] if others else ""
    for pid in cast_puppets:
        if pid != anchor_puppet_id:
            return pid
    return ""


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


def _reaches(tree, start_name, goal_name, max_steps=10000):
    """True when ``goal_name`` is reachable from ``start_name``.

    Follows every unmuted link (a muted wire never closes a cycle; an invalid
    one may be exactly the wire Blender flagged for closing it).
    Works on node names so no RNA reference outlives a tree edit.
    """
    stack = [start_name]
    seen = set()
    steps = 0
    while stack and steps < max_steps:
        steps += 1
        name = stack.pop()
        if name == goal_name:
            return True
        if name in seen:
            continue
        seen.add(name)
        node = tree.nodes.get(name)
        if node is None or getattr(node, "mute", False):
            continue
        for sock in node.outputs:
            for link in sock.links:
                # Blender flags the cycle-closing wire invalid, so validity
                # must not hide it: only muting takes a wire out of play.
                if not link.is_muted:
                    stack.append(link.to_node.name)
    return False


def _upstream_pose(tree, start_name, skip_from="", limit=200):
    """Name of the nearest Pose node at or upstream of ``start_name``.

    Breadth first over unmuted links; links coming from ``skip_from``
    into ``start_name`` (the wire being repaired) are ignored. Only Pose
    nodes with a ``node_id`` qualify (a Back To needs one to target).
    """
    queue = [start_name]
    seen = set()
    while queue and limit > 0:
        limit -= 1
        name = queue.pop(0)
        if name in seen:
            continue
        seen.add(name)
        cur = tree.nodes.get(name)
        if cur is None or getattr(cur, "mute", False):
            continue
        if cur.bl_idname == "PBNodePose" and getattr(cur, "node_id", ""):
            return name
        for sock in cur.inputs:
            for link in sock.links:
                if link.is_muted:
                    continue
                src = link.from_node.name
                if name == start_name and skip_from and src == skip_from:
                    continue
                queue.append(src)
    return ""


def _link_key(link):
    return (link.from_node.name, link.from_socket.identifier,
            link.to_node.name, link.to_socket.identifier)


def _node_x(node):
    loc = getattr(node, "location_absolute", None)
    if loc is None:
        loc = node.location
    return float(loc[0])


def _effective_from_x(node, limit=64):
    """X coordinate of the brain node feeding ``node`` (follows reroutes back)."""
    cur = node
    seen = set()
    while cur is not None and cur.bl_idname == "NodeReroute" and limit > 0:
        limit -= 1
        if cur.name in seen:
            break
        seen.add(cur.name)
        nxt = None
        for sock in cur.inputs:
            for link in sock.links:
                if not link.is_muted:
                    nxt = link.from_node
                    break
            if nxt is not None:
                break
        if nxt is None:
            break
        cur = nxt
    return _node_x(cur)


def _effective_to_x(node, limit=64):
    """X coordinate of the brain node ``node`` leads into (follows reroutes)."""
    cur = node
    seen = set()
    while cur is not None and cur.bl_idname == "NodeReroute" and limit > 0:
        limit -= 1
        if cur.name in seen:
            break
        seen.add(cur.name)
        nxt = None
        for sock in cur.outputs:
            for link in sock.links:
                if not link.is_muted:
                    nxt = link.to_node
                    break
            if nxt is not None:
                break
        if nxt is None:
            break
        cur = nxt
    return _node_x(cur)


def _find_closing_link(tree, skipped):
    """An unmuted link that closes a cycle.

    Prefers, in order: a wire drawn backwards (right to left, looking past
    reroutes), one landing on a Pose node, one Blender itself flagged invalid;
    ties keep link order.
    """
    found = None
    best = -1
    for link in tree.links:
        if link.is_muted:
            continue
        key = _link_key(link)
        if key in skipped:
            continue
        src_name, dst_name = key[0], key[2]
        if src_name == dst_name or _reaches(tree, dst_name, src_name):
            score = 0
            if _effective_from_x(link.from_node) > _effective_to_x(link.to_node):
                score += 4
            if link.to_node.bl_idname == "PBNodePose":
                score += 2
            if not link.is_valid:
                score += 1
            if score > best:
                best = score
                found = (link, key)
    return found


def fix_tree(tree):
    """Deferred tree hygiene: unique node ids, cycles -> Back To, colours.

    A cycle-closing wire is replaced by a Back To node only once a valid
    target Pose node is confirmed; otherwise the wire is left alone. Muted
    wires never count as closing a cycle. Node references are never held
    across ``tree.nodes.new()`` - everything is re-resolved by name.
    """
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
    skipped = set()
    for _ in range(64):
        found = _find_closing_link(tree, skipped)
        if found is None:
            break
        link, key = found
        from_name, from_ident, to_name, _to_ident = key
        from_node = link.from_node
        to_node = link.to_node
        src_ok = (from_node.bl_idname == "NodeReroute"
                  or (isinstance(from_node, PBBrainNodeBase)
                      and from_node.bl_idname != "PBNodeBackTo"))
        if (to_node.bl_idname == "PBNodePose"
                and not getattr(to_node, "mute", False)
                and getattr(to_node, "node_id", "")):
            target_name = to_name
        else:
            target_name = _upstream_pose(tree, to_name, skip_from=from_name)
        target = tree.nodes.get(target_name) if target_name else None
        target_id = getattr(target, "node_id", "") if target is not None else ""
        if not src_ok or not target_id:
            skipped.add(key)  # no valid replacement: keep the wire as it is
            continue
        from_index = 0
        for i, sock in enumerate(from_node.outputs):
            if sock.identifier == from_ident:
                from_index = i
                break
        abs_loc = getattr(from_node, "location_absolute", None) or from_node.location
        location = (float(abs_loc[0]) + float(from_node.width) + 60.0,
                    float(abs_loc[1]) - 60.0 * from_index)
        # Every check passed: now (and only now) replace the wire.
        tree.links.remove(link)
        changed = True
        back = tree.nodes.new("PBNodeBackTo")
        back_name = back.name
        back = tree.nodes.get(back_name)
        src = tree.nodes.get(from_name)
        if back is None:
            continue
        back.target_node_id = target_id
        back.location = location
        if src is None or from_index >= len(src.outputs) or not len(back.inputs):
            continue
        tree.links.new(src.outputs[from_index], back.inputs[0])

    apply_node_colors(tree)
    if changed:
        invalidate_draw_caches()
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
    # An enum getter can run again while Blender is drawing the items it
    # just requested. Replacing an equal list would free its label strings.
    previous = _ENUM_CACHE.get(key)
    if previous == items:
        return previous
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
    items = [("AUTO", "Partner: automatic",
              "First cast member in the dock that is not this agent", 'AUTO', 0)]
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


def _pose_node_label(node, pose):
    """Two nodes may use the same conformation with different colors."""
    name = node.label or (pose.name if pose is not None else node.name)
    variant = pose_colors.variant(pose, node.color_uid)
    if variant:
        return f"{name} · {variant.name}"
    if node.color_uid == pose_colors.CAPTURED:
        return f"{name} · Captured"
    return name


def _target_items(self, context):
    items = [("NONE", "Choose a Pose node\u2026", "", 'QUESTION', 0)]
    scene = _scene(context)
    for node in _sort_nodes(pose_nodes(self.id_data)):
        pose = find_pose(scene, node.pose_uid)
        label = _pose_node_label(node, pose)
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


def _pose_update(self, context):
    if (self.color_uid not in {pose_colors.KEEP, pose_colors.CAPTURED}
            and not pose_colors.variant(find_pose(_scene(context), self.pose_uid), self.color_uid)):
        self.color_uid = pose_colors.KEEP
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
    """The partner puppet id a Proximity node checks against.

    Thin wrapper over ``resolve_dock_partner`` (the single resolver).
    """
    pose = pose if pose is not None else find_pose(scene, node.dock_pose_uid)
    tree_cast = cast_for_tree(scene, node.id_data)
    own = tree_cast.puppet_id if tree_cast is not None else ""
    return resolve_dock_partner(scene, own, pose, node.partner_slot)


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


class PBNodePose(pose_colors.ColorTiming, PBBrainNodeBase, Node):
    """Enter a pose and start its Wait timers as the blend begins"""

    bl_idname = "PBNodePose"
    bl_label = "Pose"
    bl_icon = 'ARMATURE_DATA'
    bl_width_default = 230

    node_id: StringProperty(default="")
    pose_uid: StringProperty(name="Pose", default="", update=_pose_update)
    # Existing Brains have no color instructions. Their frozen copies should
    # retain all original materials, including per-element and custom shaders.
    color_uid: StringProperty(default=pose_colors.KEEP, update=_redraw_update)
    color_choice: EnumProperty(
        name="Color", description="Color to switch to when entering this node",
        items=pose_colors.choice_items, get=pose_colors.choice_get, set=pose_colors.choice_set)
    pose_choice: EnumProperty(
        name="Pose", description="Saved pose this node rests in",
        items=_pose_choice_items, get=_pose_choice_get, set=_pose_choice_set)
    start_here: BoolProperty(
        name="Start Here", description="Every copy starts in this pose",
        default=False, update=_start_here_update)
    blend_frames: IntProperty(
        name="Blend Time", description="Frames to blend into this pose. Outgoing Wait timers run during the blend",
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
        return _pose_node_label(self, pose) if pose is not None else "Pose"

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
        if pose is not None and (pose.color_variants or any(t.has_color for t in pose.transforms)):
            colors = layout.column(align=True)
            row = colors.row(align=True)
            pose_colors.draw_choice(row, pose, self)
            add = row.operator("proteinblender.save_pose_color", text="", icon='ADD')
            add.pose_index = next(i for i, p in enumerate(scene.pose_library) if p.uid == self.pose_uid)
            add.tree_name = self.id_data.name
            add.node_id = self.node_id
            if self.color_uid != pose_colors.KEEP:
                pose_colors.draw_timing(colors, self)
        share = exit_share_text(self)
        if share:
            layout.label(text=share, icon='FORCE_HARMONIC')
        self._follow_badge(layout)


def _wait_min_update(self, context):
    if self.wait_min_frames > self.wait_max_frames:
        self.wait_max_frames = self.wait_min_frames
    tag_brain_redraw()


def _wait_max_update(self, context):
    if self.wait_max_frames < self.wait_min_frames:
        self.wait_min_frames = self.wait_max_frames
    tag_brain_redraw()


class PBNodeWait(PBBrainNodeBase, Node):
    """Start a timer on entering a pose and follow Then when it finishes"""

    bl_idname = "PBNodeWait"
    bl_label = "Wait"
    bl_icon = 'TIME'
    bl_width_default = 190

    node_id: StringProperty(default="")
    wait_mode: EnumProperty(
        name="Mode",
        items=[
            ("", "Timing", "", 4),
            (spec.WAIT_RANDOM, "Random",
             "Each copy picks a new delay on each visit. Every whole frame from minimum to maximum is equally likely", 2),
            (spec.WAIT_FIXED, "Fixed", "Wait exactly this many frames on every visit", 1),
            ("", "Advanced", "", 3),
            (spec.WAIT_HALF_LIFE, "Exponential",
             "Half the delays last longer than the median. There is no maximum", 0),
        ],
        # Older files can omit the mode entirely. Preserve their default and
        # stored enum numbers, and set Random explicitly only on creation.
        default=spec.WAIT_HALF_LIFE, update=_redraw_update)
    wait_frames: FloatProperty(
        name="Frames", description="Time from entering the pose. Exact for Fixed, median for Exponential",
        default=40.0, min=0.0, max=1000000.0)
    wait_min_frames: IntProperty(
        name="Minimum Frames", description="Earliest this timer can finish after entering the pose, inclusive",
        default=1, min=1, max=1000000, update=_wait_min_update)
    wait_max_frames: IntProperty(
        name="Maximum Frames", description="Latest this timer can finish after entering the pose, inclusive",
        default=40, min=1, max=1000000, update=_wait_max_update)

    def init(self, context):
        self.node_id = _new_node_id()
        self.wait_mode = spec.WAIT_RANDOM
        self._flow_in()
        self._flow_out("Then")

    def draw_label(self):
        return self.label or "Wait"

    def draw_buttons(self, context, layout):
        layout.prop(self, "wait_mode", text="")
        s = _settings(_scene(context))
        scale = s.chemistry_ms_per_frame if s is not None and s.chemistry_clock_enabled else 0
        if self.wait_mode == spec.WAIT_RANDOM:
            col = layout.column(align=True)
            col.prop(self, "wait_min_frames", text="Min Frames")
            col.prop(self, "wait_max_frames", text="Max Frames")
            if scale:
                lo, hi = self.wait_min_frames * scale, self.wait_max_frames * scale
                layout.label(text=f"{lo:.3g}\u2013{hi:.3g} ms", icon='INFO')
        else:
            exponential = self.wait_mode == spec.WAIT_HALF_LIFE
            label = "Median Frames" if self.width >= 175 else "Median"
            layout.prop(self, "wait_frames", text=label if exponential else "Frames")
            if exponential and self.wait_frames > 0:
                layout.label(text="50% take longer")
            if scale and self.wait_frames > 0:
                ms = self.wait_frames * scale
                layout.label(text=f"{ms:.3g} ms", icon='INFO')
                if exponential:
                    rate = LN2 / (ms / 1000.0)
                    layout.label(text=f"k \u2248 {rate:.3g} s\u207b\u00b9")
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
                col.label(text="Equivalent waits", icon='INFO')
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
            groups = _json_cached(self.split_groups_json, [])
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
        name = _pose_node_label(target, pose)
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


@lru_cache(maxsize=128)
def _wait_shares(clocks):
    """First-finish probabilities for (mode, minimum, maximum) timers in frames.

    Fixed timers have a single possible finish time, possibly fractional.
    Exponential timers use their median and can never tie a discrete timer.
    Cache only numbers and strings so redraws never retain Blender data.
    """
    rates = [LN2 / max(lo, 1e-9) if mode == spec.WAIT_HALF_LIFE else 0.0
             for mode, lo, hi in clocks]
    rate = sum(rates)
    discrete = [(i, lo, hi) for i, (mode, lo, hi) in enumerate(clocks)
                if mode != spec.WAIT_HALF_LIFE]
    shares = [0.0] * len(clocks)
    if discrete:
        first = min(lo for _, lo, hi in discrete)
        last = min(hi for _, lo, hi in discrete)
        # Keep drawing responsive even for million-frame ranges or large graphs.
        if first > last or (last - first + 1) * len(discrete) ** 3 > 100_000:
            return ()
        # Only the final deadline can be fractional (the first Fixed timer).
        for step in range(math.ceil(last - first) + 1):
            t = min(first + step, last)
            chances = {}
            for i, lo, hi in discrete:
                if t < lo:
                    continue
                # Unconditional chances of finishing now and strictly later.
                mass = 1.0 / (hi - lo + 1)
                now = mass if lo == hi or t == int(t) else 0.0
                later = (hi - math.floor(t)) * mass if lo != hi else 0.0
                chances[i] = now, later
            for i, (now, _) in chances.items():
                if not now:
                    continue
                # With k other timers tied for first place, each wins 1/(k+1).
                ties = [1.0]
                for j, (same, later) in chances.items():
                    if j == i:
                        continue
                    ties.append(0.0)
                    for k in range(len(ties) - 1, 0, -1):
                        ties[k] = later * ties[k] + same * ties[k - 1]
                    ties[0] *= later
                shares[i] += math.exp(-rate * t) * now * sum(p / (k + 1) for k, p in enumerate(ties))
    if rate:
        # Whenever a continuous clock wins, its identity is proportional to its rate.
        remaining = max(0.0, 1.0 - sum(shares))
        for i, r in enumerate(rates):
            shares[i] += remaining * r / rate
    return tuple(shares)


def exit_share_text(pose_node):
    """'Unbind 25%, Commit 75%' when 2+ Wait wires race out of a Pose."""
    children = next_nodes(pose_node.id_data, pose_node)
    waits = [n for n in children if n.bl_idname == "PBNodeWait"]
    if len(waits) < 2:
        return ""
    shares = _wait_shares(tuple(
        (w.wait_mode, w.wait_min_frames, w.wait_max_frames) if w.wait_mode == spec.WAIT_RANDOM
        else (w.wait_mode, w.wait_frames, w.wait_frames) for w in waits))
    extra = " (+ encounters)" if any(n.bl_idname == "PBNodeProximity" for n in children) else ""
    if not shares:
        return "First timer wins" + extra
    return ", ".join(f"{_branch_name(w)} {100.0 * p:.0f}%" for w, p in zip(waits, shares)) + extra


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
        if cur.mute and cur.name != node.name:
            continue  # a muted node never runs, so nothing flows through it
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
                if other.bl_idname == "PBNodeBackTo" and not other.mute \
                        and other.target_node_id == cur.node_id:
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
            groups = _json_cached(node.split_groups_json, [])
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
    pose_uids = [p.uid for p in _single_puppet_poses(scene, cast_item.puppet_id)]

    def add(idname, x):
        # Return only the name: never hold node refs across nodes.new().
        node = tree.nodes.new(idname)
        node.location = (x, 0.0)
        return node.name

    if not pose_uids:
        name = add("PBNodePose", 0.0)
        tree.nodes[name].start_here = True
        return tree
    first = add("PBNodePose", 0.0)
    tree.nodes[first].pose_uid = pose_uids[0]
    tree.nodes[first].start_here = True
    if len(pose_uids) < 2:
        return tree
    wait_a = add("PBNodeWait", 300.0)
    second = add("PBNodePose", 560.0)
    wait_b = add("PBNodeWait", 860.0)
    back = add("PBNodeBackTo", 1120.0)
    nodes = tree.nodes
    nodes[second].pose_uid = pose_uids[1]
    nodes[second].start_here = False
    nodes[first].start_here = True
    nodes[back].target_node_id = nodes[first].node_id
    chain = (first, wait_a, second, wait_b, back)
    for a, b in zip(chain, chain[1:]):
        tree.links.new(nodes[a].outputs[0], nodes[b].inputs[0])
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
    """Backward-compatible alias of ``resolve_start_node``."""
    return resolve_start_node(tree)


def _uid_tokens(text):
    return [t.strip() for t in (text or "").replace(";", ",").split(",") if t.strip()]


def _parse_split_groups(text):
    """``(groups, error)`` from a React node's ``split_groups_json``."""
    if not (text or "").strip():
        return (), ""
    bad = "its Cut / Partition data is unreadable - redo Cut / Partition"
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return (), bad
    if not isinstance(data, list):
        return (), bad
    groups = []
    for group in data:
        if not isinstance(group, (list, tuple)):
            return (), bad
        if not all(isinstance(i, int) and not isinstance(i, bool) for i in group):
            return (), bad
        groups.append(tuple(int(i) for i in group))
    return tuple(groups), ""


def _live_puppet_member_count(scene, puppet_id):
    """Number of articulated members currently on ``puppet_id`` (None if unavailable)."""
    if scene is None or not puppet_id:
        return None
    try:
        from . import geometry
        ctx = type("_SceneCtx", (), {"scene": scene})()
        members, _o2m, _owners = geometry.resolve_puppet_drawables(ctx, puppet_id)
        return len(members) if members else None
    except Exception:
        return None


def react_stoichiometry_problems(scene, node):
    """Plain-word problems with a React node's inputs, products and cut.

    Every input / output cast uid must exist, the consumed molecule must be
    known, and a Split must cut exactly one molecule into one product per
    disjoint, non-empty member group (each product a piece of that molecule).
    """
    problems = []
    label = _label(node)
    s = _settings(scene)
    by_uid = {int(item.uid): item for item in s.cast} if s is not None else {}
    for field, word in (("input_cast_uids", "inputs"), ("output_cast_uids", "products")):
        text = getattr(node, field, "")
        if len(_uid_tokens(text)) != len(_uids(text)):
            problems.append(f"React '{label}': its {word} list is unreadable")
    in_uids = _uids(node.input_cast_uids)
    out_uids = _uids(node.output_cast_uids)
    if any(u not in by_uid for u in in_uids):
        problems.append(f"React '{label}' consumes a cast member that was removed")
    if any(u not in by_uid for u in out_uids):
        problems.append(f"React '{label}' creates a product that was removed - redo its products")
    effective_in = list(in_uids)
    if not effective_in:
        held = held_partner_cast(scene, node)
        if held is None:
            problems.append(
                f"React '{label}' has nothing to consume - put Check Proximity and Bind "
                f"before it, or choose its inputs")
        else:
            effective_in = [int(held.uid)]

    if node.react_mode == spec.REACT_SPLIT:
        if len(effective_in) > 1:
            problems.append(f"React '{label}': Split cuts exactly one molecule")
        substrate = effective_in[0] if len(effective_in) == 1 else None
        substrate_item = by_uid.get(substrate) if substrate is not None else None
        if substrate_item is not None and getattr(substrate_item, "is_derived_product", False):
            problems.append(f"React '{label}': cannot split a derived reaction product")
        groups, err = _parse_split_groups(node.split_groups_json)
        if err:
            problems.append(f"React '{label}': {err}")
        elif not groups:
            problems.append(f"React '{label}' needs Cut / Partition")
        else:
            flat = [i for g in groups for i in g]
            if len(groups) < 2:
                problems.append(f"React '{label}': Split needs at least two products")
            if any(not g for g in groups):
                problems.append(f"React '{label}': a product of the cut has no pieces")
            if any(i < 0 for i in flat):
                problems.append(f"React '{label}': its Cut / Partition data is unreadable "
                                f"- redo Cut / Partition")
            elif len(set(flat)) != len(flat):
                problems.append(f"React '{label}': a piece belongs to two products - redo Cut / Partition")
            elif flat and set(flat) != set(range(len(flat))):
                problems.append(
                    f"React '{label}': cut leaves out substrate piece(s) - redo Cut / Partition")
            elif substrate_item is not None and substrate_item.puppet_id \
                    and not getattr(substrate_item, "is_derived_product", False):
                n_live = _live_puppet_member_count(scene, substrate_item.puppet_id)
                if n_live is not None and set(flat) != set(range(n_live)):
                    problems.append(
                        f"React '{label}': cut covers {len(set(flat))} piece(s) but "
                        f"'{substrate_item.name}' now has {n_live} - redo Cut / Partition")
            if len(out_uids) != len(groups):
                problems.append(
                    f"React '{label}' cuts into {len(groups)} pieces but lists "
                    f"{len(out_uids)} products - redo Cut / Partition")
            if len(set(out_uids)) != len(out_uids):
                problems.append(f"React '{label}' lists the same product twice - redo Cut / Partition")
            for uid, group in zip(out_uids, groups):
                item = by_uid.get(uid)
                if item is None:
                    continue
                if not item.is_derived_product or (
                        substrate is not None and int(item.source_cast_uid) != int(substrate)):
                    problems.append(
                        f"React '{label}': product '{item.name}' is not a piece of the cut "
                        f"molecule - redo Cut / Partition")
                    continue
                members = _json(item.source_member_indices_json, None)
                if isinstance(members, list) and members \
                        and all(isinstance(i, int) and not isinstance(i, bool) for i in members) \
                        and sorted(members) != sorted(group):
                    problems.append(
                        f"React '{label}': product '{item.name}' no longer matches the cut "
                        f"- redo Cut / Partition")
    else:
        if not out_uids:
            problems.append(f"React '{label}' has no product chosen")
    return problems


def compile_brain_tree(scene, cast_item, cast_index_map, pose_index_map, docks_out):
    """Compile ``cast_item.brain`` into a ``spec.BrainSpec`` (None = passive).

    * ``cast_index_map``: {cast uid: type index in SimConfig.cast}
    * ``pose_index_map``: {pose uid: pose index} for this cast. Referenced
      uids missing from it are appended (index = len), so the caller can build
      ``CastSpec.pose_uids`` from it afterwards. A dict keyed by cast uid of
      such dicts is accepted too.
    * ``docks_out``: receives a plain-dict dock request per Proximity node,
      keyed by ``dock_id = "<pose_uid>:<anchor_type>:<partner_type>:<partner_slot>"``
      (an opaque string key), for geometry to turn into a ``spec.DockSpec``.

    Only the executable graph (``active_nodes_and_edges``) is compiled: muted
    nodes and links are dropped and no edge points at a dropped node. Raises
    ``BrainCompileError`` instead of silently changing a reaction's
    stoichiometry (missing cast uids, unresolved input, broken cut).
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

    active, edges = active_nodes_and_edges(tree)
    incoming = _incoming(edges)
    errors = []

    def first(ids):
        return ids[0] if ids else ""

    nodes = {}
    for nid, node in active.items():
        kind = KIND_BY_IDNAME[node.bl_idname]
        label = node.label or node.name
        out = edges[nid]
        kw = {"node_id": nid, "kind": kind, "label": label}
        idn = node.bl_idname
        if idn == "PBNodePose":
            kw["outputs"] = tuple(out["NEXT"])
            kw["pose_uid"] = node.pose_uid
            kw["pose_index"] = _pose_index(pose_index_map, cast_item.uid, node.pose_uid)
            kw["blend_frames"] = int(node.blend_frames)
            if node.color_uid != pose_colors.KEEP:
                kw["color_uid"] = node.color_uid
                kw["color_frames"] = pose_colors.duration_frames(scene, node)
            frame = node.parent
            if frame is not None and frame.bl_idname == "NodeFrame":
                kw["sequence_group"] = frame.name
                kw["sequence_total_frames"] = int(frame.get("pb_sequence_frames", 0) or 0)
        elif idn == "PBNodeWait":
            kw["outputs"] = tuple(out["NEXT"][:1])
            kw["wait_mode"] = node.wait_mode
            if node.wait_mode == spec.WAIT_RANDOM:
                kw["wait_min_frames"] = node.wait_min_frames
                kw["wait_max_frames"] = node.wait_max_frames
            else:
                kw["wait_frames"] = float(node.wait_frames)
        elif idn == "PBNodeProximity":
            kw["outputs"] = (first(out["PASS"]), first(out["FAIL"]))
            pose = find_pose(scene, node.dock_pose_uid)
            slot = resolve_dock_partner(scene, cast_item.puppet_id, pose, node.partner_slot)
            partner_type = int(puppet_to_type.get(slot, -1))
            dock_id = (f"{node.dock_pose_uid}:{own_type}:{partner_type}:{slot}"
                       if node.dock_pose_uid else "")
            kw["dock_id"] = dock_id
            if dock_id and dock_id not in docks_out:
                docks_out[dock_id] = {
                    "pose_uid": node.dock_pose_uid,
                    "anchor_type": own_type,
                    "partner_type": partner_type,
                    "partner_slot": slot,
                    "capture_offset_nm": float(node.capture_offset_nm),
                    "capture_rotation_deg": float(node.capture_rotation_deg),
                    "two_fold_symmetry": bool(node.two_fold_symmetry),
                }
        elif idn == "PBNodeChance":
            kw["outputs"] = (first(out["PASS"]), first(out["FAIL"]))
            kw["chance"] = float(node.chance_pct) / 100.0
            kw["use_contact_hazard"] = bool(
                any(active[u].bl_idname == "PBNodeProximity" for u in incoming.get(nid, ()))
                and any(active[d].bl_idname == "PBNodeBind" for d in out["PASS"]))
        elif idn == "PBNodeBind":
            kw["outputs"] = tuple(out["NEXT"][:1])
            kw["settle_mode"] = node.settle_mode
            kw["settle_frames"] = int(node.settle_frames)
            kw["max_settle_nm"] = float(node.max_settle_nm)
            kw["max_settle_deg"] = float(node.max_settle_deg)
        elif idn == "PBNodeReact":
            kw["outputs"] = tuple(out["NEXT"][:1])
            for problem in react_stoichiometry_problems(scene, node):
                errors.append(problem)
            in_uids = _uids(node.input_cast_uids)
            if not in_uids:
                held = held_partner_cast(scene, node)
                in_uids = [int(held.uid)] if held is not None else []
            out_uids = _uids(node.output_cast_uids)
            missing = sorted({u for u in in_uids + out_uids if u not in cast_index_map})
            if missing:
                errors.append(f"React '{label}' references cast members that are not "
                              f"in the simulation (ids {', '.join(str(u) for u in missing)})")
            groups, _err = _parse_split_groups(node.split_groups_json)
            kw["react"] = spec.ReactSpec(
                mode=node.react_mode,
                input_types=tuple(int(cast_index_map[u]) for u in in_uids if u in cast_index_map),
                output_types=tuple(int(cast_index_map[u]) for u in out_uids if u in cast_index_map),
                split_member_groups=groups if node.react_mode == spec.REACT_SPLIT else (),
            )
        elif idn == "PBNodeRelease":
            kw["outputs"] = tuple(out["NEXT"][:1])
            kw["release_all"] = bool(node.release_all)
        elif idn == "PBNodeBackTo":
            kw["outputs"] = ()
            kw["target_node_id"] = first(out["NEXT"])
        nodes[nid] = spec.NodeSpec(**kw)

    if errors:
        raise BrainCompileError(
            f"{cast_item.name}: " + "; ".join(dict.fromkeys(errors)))

    start = _start_from_graph(active, edges)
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
    """Plain-word problems with ``cast_item``'s brain (empty list = fine).

    Checks the executable graph the compiler runs (``active_nodes_and_edges``).
    Messages carry NO cast-name prefix: the caller (readiness) adds it once.
    """
    tree = cast_item.brain
    if tree is None:
        return []
    problems = []
    name = cast_item.name
    own = cast_item.puppet_id
    s = _settings(scene)
    cast_puppets = ({item.puppet_id for item in s.cast if not item.is_derived_product}
                    if s is not None else set())
    poses = pose_nodes(tree)
    if not poses:
        return ["the brain has no Pose node"]
    nodes, edges = active_nodes_and_edges(tree)
    active_poses = [n for n in nodes.values() if n.bl_idname == "PBNodePose"]
    if not active_poses:
        return ["every Pose node is muted"]
    starts = [n for n in active_poses if n.start_here]
    if len(starts) > 1:
        problems.append("more than one Pose is ticked Start Here")
    muted_starts = [n for n in _sort_nodes(poses) if n.start_here and n.mute]
    if muted_starts and not starts:
        start = _start_from_graph(nodes, edges)
        problems.append(f"Start Pose '{_label(muted_starts[0])}' is muted - copies would "
                        f"start in '{_label(start)}' instead")

    incoming = _incoming(edges)
    for nid, node in nodes.items():
        idn = node.bl_idname
        label = _label(node)
        ups = [nodes[u] for u in incoming.get(nid, ())]
        out = edges[nid]
        if idn != "PBNodePose" and not ups:
            problems.append(f"'{label}' is not connected to anything before it")
        if idn == "PBNodePose":
            pose = find_pose(scene, node.pose_uid)
            if not node.pose_uid:
                problems.append(f"Pose node '{label}' has no pose chosen")
            elif pose is None:
                problems.append(f"Pose node '{label}' uses a pose that was deleted")
            elif own and own not in pose_puppet_ids(pose):
                problems.append(f"pose '{pose.name}' does not include {name}")
            elif (node.color_uid not in {pose_colors.KEEP, pose_colors.CAPTURED}
                  and not pose_colors.variant(pose, node.color_uid)):
                problems.append(f"Choose a color again on '{label}' (saved color missing)")
        elif idn == "PBNodeWait":
            if ups and not any(u.bl_idname == "PBNodePose" for u in ups):
                problems.append(f"Wait '{label}' must come straight after a Pose")
            if node.wait_mode == spec.WAIT_RANDOM:
                if not 1 <= node.wait_min_frames <= node.wait_max_frames:
                    problems.append(f"Wait '{label}' needs a valid range starting at one frame or more")
            elif node.wait_frames <= 0:
                problems.append(f"Wait '{label}' has zero time")
            if not out["NEXT"]:
                problems.append(f"Wait '{label}' leads nowhere")
        elif idn == "PBNodeProximity":
            pose = find_pose(scene, node.dock_pose_uid)
            if not node.dock_pose_uid:
                problems.append(f"'{label}' needs a dock (Edit Dock in 3D\u2026)")
            elif pose is None:
                problems.append(f"'{label}' uses a dock pose that was deleted")
            else:
                ids = pose_puppet_ids(pose)
                slot = resolve_dock_partner(scene, own, pose, node.partner_slot)
                if own and own not in ids:
                    problems.append(f"dock '{pose.name}' does not include {name}")
                if not slot:
                    problems.append(f"dock '{pose.name}' has no partner besides {name}")
                elif slot == own:
                    problems.append(f"'{label}' picks {name} as its own partner")
                elif slot not in ids:
                    problems.append(
                        f"partner {puppet_display_name(scene, slot)} is not in dock "
                        f"'{pose.name}' - choose the partner again")
                elif slot not in cast_puppets:
                    problems.append(
                        f"partner {puppet_display_name(scene, slot)} of dock "
                        f"'{pose.name}' is not in the simulation cast")
            if ups and not any(u.bl_idname == "PBNodePose" for u in ups):
                problems.append(f"'{label}' must come straight after a Pose")
            if not out["PASS"]:
                problems.append(f"'{label}' Pass leads nowhere")
        elif idn == "PBNodeBind":
            if held_partner_cast(scene, node) is None and not _has_upstream(node, "PBNodeProximity"):
                problems.append(f"Bind '{label}' has no Check Proximity before it")
            downs = out["NEXT"]
            if not downs or nodes[downs[0]].bl_idname != "PBNodePose":
                problems.append(f"Bind '{label}' should lead into a Pose holding the partner")
        elif idn == "PBNodeReact":
            problems.extend(react_stoichiometry_problems(scene, node))
        elif idn == "PBNodeBackTo":
            target = find_node_by_id(tree, node.target_node_id)
            if target is None:
                problems.append(f"Back To '{label}' has no target Pose")
            elif target.bl_idname != "PBNodePose":
                problems.append(f"Back To '{label}' targets a node that is not a Pose")
            elif target.mute:
                problems.append(f"Back To '{label}' jumps to a muted Pose")
    problems.extend(_instant_loops(nodes, edges))
    return list(dict.fromkeys(problems))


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


def _instant_successors(nodes, edges, pose_id):
    """Pose node ids reachable from ``pose_id`` in zero time (no Wait / Proximity)."""
    out = set()
    stack = list(edges[pose_id]["NEXT"])
    seen = set()
    while stack:
        nid = stack.pop()
        if nid in seen or nid not in nodes:
            continue
        seen.add(nid)
        idn = nodes[nid].bl_idname
        if idn in TRIGGER_IDNAMES:
            continue
        if idn == "PBNodePose":
            out.add(nid)
            continue
        branches = edges[nid]
        stack.extend(branches["NEXT"])
        stack.extend(branches["PASS"])
        stack.extend(branches["FAIL"])
    return out


def _instant_loops(nodes, edges):
    zero = {nid: n for nid, n in nodes.items()
            if n.bl_idname == "PBNodePose" and n.blend_frames == 0}
    graph = {nid: {m for m in _instant_successors(nodes, edges, nid) if m in zero} for nid in zero}
    problems = []
    for start in graph:
        stack = list(graph[start])
        seen = set()
        while stack:
            cur = stack.pop()
            if cur == start:
                problems.append(f"'{_label(zero[start])}' loops back instantly - add a Wait or Blend Time")
                break
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(graph.get(cur, ()))
    return problems


def cached_validation(scene, cast_item):
    """``validate_brain_tree`` for draw code, memoised; never raises."""
    if scene is None or cast_item is None:
        return []
    tree = cast_item.brain
    key = ("validate", scene.name, int(cast_item.uid), _GENERATION[0],
           _scene_sim_fingerprint(scene), _tree_fingerprint(tree))

    def compute():
        try:
            return validate_brain_tree(scene, cast_item)
        except Exception as exc:
            return [f"brain validation error ({exc})"]
    return _memo(key, compute, ttl=0.5)


STALE_NONE = "NONE"        # nothing baked yet
STALE_CURRENT = "CURRENT"  # bake matches the scene
STALE_STALE = "STALE"      # scene changed since the bake
STALE_UNKNOWN = "UNKNOWN"  # signature could not be computed


def bake_stale_state(scene):
    """Bake staleness for draw code (memoised): one of the ``STALE_*`` values.

    A failure computing the signature is reported as ``STALE_UNKNOWN``, never
    as current.
    """
    s = _settings(scene)
    if s is None or not s.signature:
        return STALE_NONE
    stored = s.signature

    def compute():
        try:
            from . import bake
            current = bake.compute_signature(scene)
        except Exception:
            return STALE_UNKNOWN
        if not current or str(current).startswith("__ERROR__"):
            return STALE_UNKNOWN
        return STALE_CURRENT if current == stored else STALE_STALE
    key = ("stale", scene.name, stored, _GENERATION[0], _scene_sim_fingerprint(scene),
           tuple(_tree_fingerprint(item.brain) for item in s.cast))
    return _memo(key, compute, ttl=0.5)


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
    data = _json_cached(s.node_timeline_json, {})
    return data.get("agents", data) if isinstance(data, dict) else {}


# --- Follow Agent: only simulated instance roots can be followed ------------
def _sim_tag(obj):
    try:
        return obj.get(KEY_SIM_CAST_UID) if obj is not None else None
    except Exception:
        return None


def is_follow_root(obj):
    """True for a tagged instance root (tagged, and no tagged ancestor)."""
    if _sim_tag(obj) is None:
        return False
    parent = obj.parent
    depth = 0
    while parent is not None and depth < 64:
        if _sim_tag(parent) is not None:
            return False
        parent = parent.parent
        depth += 1
    return True


def follow_root(obj):
    """The tagged instance root owning ``obj`` (itself or an ancestor), or None.

    Selecting any member / pivot / piece of a simulated copy maps to the
    copy's root, which is what the node timeline is keyed by.
    """
    root = None
    cur = obj
    depth = 0
    while cur is not None and depth < 64:
        if _sim_tag(cur) is not None:
            root = cur
        cur = cur.parent
        depth += 1
    return root


def follow_roots(scene):
    """Followable instance roots of the current bake (sorted by cast, copy)."""
    s = _settings(scene)
    coll = getattr(s, "output_collection", None) if s is not None else None
    if coll is None:
        return []
    roots = [obj for obj in coll.all_objects if is_follow_root(obj)]

    def key(obj):
        try:
            idx = int(obj.get("pb_sim_instance_idx", 0) or 0)
        except (TypeError, ValueError):
            idx = 0
        return (int(_sim_tag(obj) or 0), idx, obj.name)
    return sorted(roots, key=key)


def _follow_entry(scene, name):
    """Timeline entry for ``name``, mapping a child object name to its root."""
    timeline = _timeline(scene)
    entry = timeline.get(name)
    if isinstance(entry, dict):
        return entry
    root = follow_root(bpy.data.objects.get(name)) if name else None
    if root is not None and root.name != name:
        entry = timeline.get(root.name)
        if isinstance(entry, dict):
            return entry
    return None


def follow_agent_update(self, context):
    """``update=`` hook for ``follow_agent_name``: map child->root and refresh/clear highlight."""
    scene = getattr(context, "scene", None) if context is not None else None
    if scene is None:
        scene = getattr(self, "id_data", None)
    name = getattr(self, "follow_agent_name", "") or ""
    if name:
        obj = bpy.data.objects.get(name)
        root = follow_root(obj) if obj is not None else None
        if root is not None and root.name != name:
            self.follow_agent_name = root.name
            return
    if scene is None:
        return
    try:
        highlight_followed_node(scene, scene.frame_current)
    except Exception:
        pass


def followed_node_id(scene, frame):
    """(cast_uid, node_id) of the followed agent at ``frame`` (or (0, ''))."""
    s = _settings(scene)
    if s is None or not s.follow_agent_name:
        return 0, ""
    entry = _follow_entry(scene, s.follow_agent_name)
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
    """Light up the followed agent's active node in its brain tree.

    With no followed agent every previous highlight is cleared. Does nothing
    while a render job runs (no ID writes during render).
    """
    s = _settings(scene)
    if s is None:
        return
    try:
        if bpy.app.is_job_running('RENDER'):
            return
    except Exception:
        pass
    cast_uid, node_id = followed_node_id(scene, frame)
    tree_to_uid = {}
    for item in s.cast:
        if item.brain is not None:
            tree_to_uid[item.brain.name] = int(item.uid)
    changed = False
    for tree in bpy.data.node_groups:
        if tree.bl_idname != TREE_TYPE:
            continue
        uid = tree_to_uid.get(tree.name, 0)
        want = node_id if (cast_uid and uid == cast_uid) else ""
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
    data = _json_cached(s.event_log_json, [])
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
        derived = False
        for item in s.cast:
            if getattr(item, "is_derived_product", False):
                # Reaction products are passive: bake discards any brain.
                row = layout.row()
                row.enabled = False
                row.label(text=f"{item.name} (reaction product)", icon='EXPERIMENTAL')
                derived = True
                continue
            text = item.name if item.brain is not None else f"{item.name} (diffuse only)"
            layout.operator("pb_sim.edit_brain", text=text,
                            icon='NODETREE' if item.brain is not None else 'FORCE_TURBULENCE').cast_uid = item.uid
        if derived:
            layout.separator()
            layout.label(text="Reaction products have no brain: they drift passively", icon='INFO')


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
        if getattr(cast, "is_derived_product", False):
            layout.label(text="Reaction product (passive, no brain)", icon='EXPERIMENTAL')
        else:
            problems = cached_validation(scene, cast)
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
    stale = bake_stale_state(scene)
    if stale == STALE_STALE:
        warn = layout.row()
        warn.alert = True
        warn.label(text="Bake out of date", icon='ERROR')
    elif stale == STALE_UNKNOWN:
        warn = layout.row()
        warn.alert = True
        warn.label(text="Bake state unknown", icon='QUESTION')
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

        # Reaction products are passive: they never run a brain.
        if getattr(cast, "is_derived_product", False):
            box = layout.box()
            box.label(text=f"{cast.name} is a reaction product", icon='EXPERIMENTAL')
            box.label(text="Products have no brain: they drift passively")
            return

        # Problems
        problems = cached_validation(scene, cast)
        if problems:
            box = layout.box()
            box.alert = True
            for text in problems[:8]:
                box.label(text=text, icon='ERROR')
            if len(problems) > 8:
                box.label(text=f"\u2026and {len(problems) - 8} more")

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
            log = _json_cached(s.test_puppet_log_json, [])
            if isinstance(log, list) and log:
                col = box.column(align=True)
                col.scale_y = 0.8
                for line in log[-5:]:
                    col.label(text=str(line))

        # Follow Agent & events (after a bake)
        if s.output_collection is not None or s.event_log_json:
            box = layout.box()
            box.label(text="Follow Agent", icon='HIDE_OFF')
            row = box.row(align=True)
            op = row.operator("pb_sim.follow_agent",
                              text=s.follow_agent_name or "Choose a copy\u2026", icon='VIEWZOOM')
            op.action = 'PICK'
            if s.follow_agent_name:
                row.operator("pb_sim.follow_agent", text="", icon='X').action = 'CLEAR'
            if s.output_collection is not None:
                box.operator("pb_sim.follow_agent", text="Follow Selected Copy",
                             icon='EYEDROPPER').action = 'SELECTED'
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


def _follow_agent_items(self, context):
    scene = _scene(context)
    s = _settings(scene)
    names = {}
    if s is not None:
        names = {int(item.uid): item.name for item in s.cast}
    items = [("NONE", "Nobody", "Stop following", 'X', 0)]
    for obj in follow_roots(scene):
        cast_name = names.get(int(_sim_tag(obj) or 0), "?")
        items.append((obj.name, obj.name, f"Simulated copy of {cast_name}",
                      'OUTLINER_OB_EMPTY', len(items)))
    return _cache(("follow",), items)


class PB_OT_brain_follow_agent(Operator):
    """Choose the simulated copy whose active brain node lights up while scrubbing"""

    bl_idname = "pb_sim.follow_agent"
    bl_label = "Follow Agent"
    bl_options = {'REGISTER', 'UNDO'}
    bl_property = "agent"

    action: EnumProperty(
        name="Action",
        items=[
            ('PICK', "Pick", "Search the simulated copies"),
            ('SELECTED', "Selected", "Follow the copy owning the active object"),
            ('CLEAR', "Clear", "Stop following and clear the highlight"),
        ],
        default='PICK')
    agent: EnumProperty(name="Agent", items=_follow_agent_items)

    def invoke(self, context, event):
        if self.action == 'PICK':
            context.window_manager.invoke_search_popup(self)
            return {'RUNNING_MODAL'}
        return self.execute(context)

    def execute(self, context):
        scene = context.scene
        s = _settings(scene)
        if s is None:
            return {'CANCELLED'}
        name = ""
        if self.action == 'SELECTED':
            root = follow_root(getattr(context, "active_object", None))
            if root is None:
                self.report({'WARNING'}, "Select a simulated copy (or any part of one) first")
                return {'CANCELLED'}
            name = root.name
        elif self.action == 'PICK':
            choice = self.agent
            if choice and choice != "NONE":
                root = follow_root(bpy.data.objects.get(choice))
                if root is None:
                    self.report({'WARNING'}, f"'{choice}' is not a simulated copy")
                    return {'CANCELLED'}
                name = root.name
        s.follow_agent_name = name
        highlight_followed_node(scene, scene.frame_current)
        tag_brain_redraw()
        return {'FINISHED'}


CLASSES = (
    PBFlowSocket,
    PBBrainTree,
    *NODE_CLASSES,
    PB_MT_brain_agent_select,
    PB_OT_brain_follow_agent,
    PB_PT_brain_inspector,
)


def register():
    done = []
    try:
        for cls in CLASSES:
            bpy.utils.register_class(cls)
            done.append(cls)
    except Exception:
        for cls in reversed(done):  # never leave a half-registered module
            try:
                bpy.utils.unregister_class(cls)
            except Exception:
                pass
        raise
    if hasattr(bpy.types, "NODE_MT_add"):
        bpy.types.NODE_MT_add.append(_draw_add_menu)
    bpy.types.NODE_HT_header.append(_draw_header)
    if _bump_generation not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_bump_generation)


def unregister():
    for handler in list(bpy.app.handlers.depsgraph_update_post):
        if handler == _bump_generation or getattr(handler, "__name__", "") == "_bump_generation":
            try:
                bpy.app.handlers.depsgraph_update_post.remove(handler)
            except ValueError:
                pass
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
    _JSON_CACHE.clear()
    _MEMO_CACHE.clear()
