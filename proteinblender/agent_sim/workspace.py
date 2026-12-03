"""The ``Agent Brains`` workspace: 3D Viewport + Properties over a wide Brain
Editor over a thin Timeline.

Layout (fractions of the window height / width)::

    +---------------------------+-----------+
    | 3D Viewport (70%)         | Properties|  44%
    +---------------------------+-----------+
    | Brain Editor (PBBrainTree, full width)|  45%
    +---------------------------------------+
    | Timeline (Dope Sheet)                 |  11%
    +---------------------------------------+

Every screen operator (``workspace.duplicate``, ``screen.area_split``,
``screen.area_close``) mutates the screen and invalidates captured ``Area``
handles; on Blender 5.2 a freshly split area is also ``0 x 0`` until the next
UI tick. So the build runs as a short timer-driven state machine: one screen
operation per tick, re-resolving the window, screen and areas from scratch on
every tick and identifying areas by geometry rather than by handle.

Nothing here runs in ``blender --background`` (no window event loop: UI
operators never complete there).
"""

import bpy

WORKSPACE_NAME = "Agent Brains"
PB_WORKSPACE_NAME = "Protein Blender"

TOP_FRACTION = 0.44
MIDDLE_FRACTION = 0.45
BOTTOM_FRACTION = 0.11
VIEWPORT_WIDTH_FRACTION = 0.70

CANONICAL_TYPES = ['DOPESHEET_EDITOR', 'NODE_EDITOR', 'PROPERTIES', 'VIEW_3D']

TICK = 0.02          # seconds between build steps
MAX_TICKS = 120      # give up rather than spin forever

CLOSE_WAIT_TICKS = 8  # UI ticks to wait for an area_close to take effect

# Pending builds keyed by ``window.as_pointer()`` - a second open in another
# window never abandons the first build, and windows are never recovered by
# a (mutable) list index. Holds only plain values, never RNA handles.
_BUILDS = {}


def _brain_tree_type():
    from .brain_tree import TREE_TYPE
    return TREE_TYPE


def _context_window(context):
    wm = context.window_manager
    window = getattr(context, "window", None)
    if window is not None:
        for w in wm.windows:
            if w == window:
                return w
    return wm.windows[0] if len(wm.windows) else None


def _window_by_pointer(pointer):
    wm = bpy.context.window_manager
    for w in wm.windows:
        if w.as_pointer() == pointer:
            return w
    return None


def _resolve(state):
    """(window, screen, status) for the build.

    status is 'OK', 'WAIT' (the workspace switch has not been applied by the
    event loop yet) or 'GONE' (window closed / user switched away).
    """
    window = _window_by_pointer(state.get("window_ptr", 0))
    if window is None:
        return None, None, 'GONE'
    if window.workspace is None or window.workspace.name != WORKSPACE_NAME:
        # A workspace switch is applied on the next event-loop pass.
        return None, None, ('WAIT' if state.get("ticks", 0) < 15 else 'GONE')
    return window, window.screen, 'OK'


def _sized(screen):
    return all(area.width > 1 and area.height > 1 for area in screen.areas)


def _is_timeline(area):
    space = area.spaces.active
    return (getattr(space, "mode", "") == 'TIMELINE'
            or getattr(area, "ui_type", "") == 'TIMELINE')


def _is_scene_properties(area):
    return getattr(area.spaces.active, "context", "") == 'SCENE'


def is_agent_brains_canonical(window, screen, strict=False):
    """True when ``screen`` holds exactly the four Agent Brains editors.

    With ``strict`` the Dope Sheet must also be the Timeline and Properties
    must show Scene Properties - the fast path requires that, because it
    skips ``_finish_editors``.
    """
    if window is None or screen is None:
        return False
    areas = list(screen.areas)
    if sorted(area.type for area in areas) != CANONICAL_TYPES:
        return False
    tree_type = _brain_tree_type()
    for area in areas:
        if area.width <= 1 or area.height <= 1:
            return False
        if area.type == 'NODE_EDITOR':
            space = area.spaces.active
            if getattr(space, "tree_type", "") != tree_type:
                return False
        elif strict and area.type == 'DOPESHEET_EDITOR' and not _is_timeline(area):
            return False
        elif strict and area.type == 'PROPERTIES' and not _is_scene_properties(area):
            return False
    return True


def _override(window, screen, area):
    return {"window": window, "screen": screen, "area": area}


def _largest(screen, area_type=None):
    areas = [a for a in screen.areas if area_type is None or a.type == area_type]
    return max(areas, key=lambda a: a.width * a.height, default=None)


def _set_type(window, screen, area, area_type, ui_type=None):
    with bpy.context.temp_override(**_override(window, screen, area)):
        if area.type != area_type:
            area.type = area_type
        if ui_type and area.ui_type != ui_type:
            area.ui_type = ui_type


def _split(window, screen, area, direction, factor):
    with bpy.context.temp_override(**_override(window, screen, area)):
        bpy.ops.screen.area_split(direction=direction, factor=factor)


def _assign_tree(window, screen, tree_name):
    tree_type = _brain_tree_type()
    tree = bpy.data.node_groups.get(tree_name) if tree_name else None
    for area in screen.areas:
        if area.type != 'NODE_EDITOR':
            continue
        if area.ui_type != tree_type:
            _set_type(window, screen, area, 'NODE_EDITOR', tree_type)
        space = area.spaces.active
        if tree is not None and tree.bl_idname == tree_type and space.node_tree != tree:
            space.node_tree = tree
        area.tag_redraw()


def _finish_editors(window, screen):
    for area in screen.areas:
        if area.type == 'PROPERTIES':
            try:
                area.spaces.active.context = 'SCENE'
            except (TypeError, AttributeError):
                pass
        elif area.type == 'DOPESHEET_EDITOR':
            try:
                if area.ui_type != 'TIMELINE':
                    _set_type(window, screen, area, 'DOPESHEET_EDITOR', 'TIMELINE')
            except TypeError:
                pass


def _step(state):
    """Run one build step. Returns True when the build is complete."""
    window, screen, status = _resolve(state)
    if status == 'WAIT':
        return False
    if window is None or screen is None:
        return True  # user switched away / window closed: abandon quietly
    if not _sized(screen):
        return False  # wait for the UI tick that gives new areas a size
    phase = state["phase"]
    tree_type = _brain_tree_type()

    if phase == "check":
        if is_agent_brains_canonical(window, screen):
            state["phase"] = "assign"
        else:
            state["phase"] = "reduce"
        return False

    if phase == "reduce":
        # Close one non-main area per tick until a single editor remains.
        # A close may only be applied on a later UI tick, so verify that the
        # previous close actually took effect before closing again - and
        # never fall through to splitting a still-populated screen.
        closing_from = state.get("closing_from")
        if closing_from is not None:
            if len(screen.areas) >= closing_from:
                state["close_wait"] = state.get("close_wait", 0) + 1
                if state["close_wait"] < CLOSE_WAIT_TICKS:
                    return False
                print("ProteinBlender: Agent Brains layout could not close an area; "
                      "leaving the layout as it is")
                return True
            state.pop("closing_from", None)
            state.pop("close_wait", None)
        if len(screen.areas) <= 1:
            state["phase"] = "split_bottom"
            return False
        keep = _largest(screen, 'VIEW_3D') or _largest(screen)
        target = next((a for a in screen.areas if a != keep), None)
        if target is None:
            return True
        before = len(screen.areas)
        with bpy.context.temp_override(**_override(window, screen, target)):
            if not bpy.ops.screen.area_close.poll():
                print("ProteinBlender: Agent Brains layout cannot close an area here; "
                      "leaving the layout as it is")
                return True
            bpy.ops.screen.area_close()
        state["closing_from"] = before
        state["close_wait"] = 0
        return False

    if phase == "split_bottom":
        # Single full area -> 89% (top) / 11% (bottom timeline).
        if len(screen.areas) != 1:
            state["phase"] = "reduce"
            return False
        main = _largest(screen)
        _set_type(window, screen, main, 'VIEW_3D')
        _split(window, screen, main, 'HORIZONTAL', BOTTOM_FRACTION)
        state["phase"] = "type_bottom"
        return False

    if phase == "type_bottom":
        bottom = min(screen.areas, key=lambda a: a.y)
        _set_type(window, screen, bottom, 'DOPESHEET_EDITOR', 'TIMELINE')
        state["phase"] = "split_middle"
        return False

    if phase == "split_middle":
        upper = max(screen.areas, key=lambda a: a.y)
        # Split the upper 89% so its lower part is 45% of the whole window.
        factor = MIDDLE_FRACTION / (MIDDLE_FRACTION + TOP_FRACTION)
        _split(window, screen, upper, 'HORIZONTAL', factor)
        state["phase"] = "type_middle"
        return False

    if phase == "type_middle":
        bottom = min(screen.areas, key=lambda a: a.y)
        rest = sorted((a for a in screen.areas if a != bottom), key=lambda a: a.y)
        if len(rest) < 2:
            retries = int(state.get("middle_retries", 0))
            if retries < 3:
                state["middle_retries"] = retries + 1
                state["phase"] = "split_middle"
                return False
            return True
        middle, top = rest[0], rest[-1]
        _set_type(window, screen, middle, 'NODE_EDITOR', tree_type)
        _set_type(window, screen, top, 'VIEW_3D')
        state["phase"] = "split_top"
        return False

    if phase == "split_top":
        top = max(screen.areas, key=lambda a: a.y)
        _split(window, screen, top, 'VERTICAL', VIEWPORT_WIDTH_FRACTION)
        state["phase"] = "type_top"
        return False

    if phase == "type_top":
        top_y = max(a.y for a in screen.areas)
        tops = sorted((a for a in screen.areas if abs(a.y - top_y) <= 2), key=lambda a: a.x)
        if len(tops) >= 2:
            _set_type(window, screen, tops[0], 'VIEW_3D')
            _set_type(window, screen, tops[-1], 'PROPERTIES')
        state["phase"] = "assign"
        return False

    if phase == "assign":
        _finish_editors(window, screen)
        _assign_tree(window, screen, state.get("tree"))
        return True

    return True


def _tick():
    if not _BUILDS:
        return None
    for pointer in list(_BUILDS):
        state = _BUILDS.get(pointer)
        if state is None:
            continue
        state["ticks"] = state.get("ticks", 0) + 1
        try:
            done = _step(state)
        except Exception as exc:
            print(f"ProteinBlender: Agent Brains layout step '{state.get('phase')}' failed: {exc}")
            done = True
        if done or state["ticks"] >= MAX_TICKS:
            _BUILDS.pop(pointer, None)
    return TICK if _BUILDS else None


def _start_build(window, tree_name, phase="check"):
    """Start (or restart) the build for ``window`` only."""
    pointer = window.as_pointer()
    _BUILDS[pointer] = {"window_ptr": pointer, "tree": tree_name, "phase": phase, "ticks": 0}
    if not bpy.app.timers.is_registered(_tick):
        bpy.app.timers.register(_tick, first_interval=TICK)


def pending_build_count():
    """Number of windows with an Agent Brains layout build in flight."""
    return len(_BUILDS)


def open_agent_brains_workspace(context, brain_tree=None):
    """Switch to (creating if needed) the Agent Brains workspace.

    Returns the workspace, or None in background mode. The layout is built /
    repaired over the next few UI ticks; ``brain_tree`` is shown in the Brain
    Editor once it exists.
    """
    if bpy.app.background:
        return None
    window = _context_window(context)
    if window is None:
        return None
    tree_name = brain_tree.name if brain_tree is not None else ""

    workspace = bpy.data.workspaces.get(WORKSPACE_NAME)
    if workspace is None:
        before = set(bpy.data.workspaces.keys())
        with context.temp_override(window=window):
            bpy.ops.workspace.duplicate()
        created = [name for name in bpy.data.workspaces.keys() if name not in before]
        if not created:
            return None
        workspace = bpy.data.workspaces[created[0]]
        workspace.name = WORKSPACE_NAME
        if window.workspace != workspace:
            window.workspace = workspace
        try:
            with context.temp_override(window=window):
                bpy.ops.workspace.reorder_to_back()
        except RuntimeError:
            pass
    elif window.workspace != workspace:
        window.workspace = workspace

    # Fast path: already laid out and visible - just show the tree now. Only
    # when the Dope Sheet really is the Timeline and Properties shows Scene
    # Properties (the fast path skips _finish_editors), and no build for this
    # window is still in flight.
    screen = window.screen
    if (window.as_pointer() not in _BUILDS
            and window.workspace == workspace
            and is_agent_brains_canonical(window, screen, strict=True)):
        _assign_tree(window, screen, tree_name)
        return workspace
    _start_build(window, tree_name)
    return workspace


def return_to_protein_blender_workspace(context):
    """Switch the window back to the Protein Blender workspace."""
    wm = context.window_manager
    window = getattr(context, "window", None) or (wm.windows[0] if len(wm.windows) else None)
    if window is None:
        return None
    workspace = bpy.data.workspaces.get(PB_WORKSPACE_NAME)
    if workspace is None:
        workspace = next((ws for ws in bpy.data.workspaces if ws.name != WORKSPACE_NAME), None)
    if workspace is not None and window.workspace != workspace:
        window.workspace = workspace
    return workspace


CLASSES = ()


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    _BUILDS.clear()
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    for cls in reversed(CLASSES):
        if getattr(cls, "is_registered", False):
            bpy.utils.unregister_class(cls)
