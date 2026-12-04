"""Animation panel: keyframe creation, navigation and deletion.

All keyframe state shown here is read directly from the actual F-Curves on the
keyframe targets (puppet controllers + DNA/RNA molecules) via
``get_keyframe_frames`` — there is no parallel keyframe list to drift out of
sync. Everything is reachable from this panel, so users never need Blender's
native timeline to manage ProteinBlender keyframes.
"""

import bpy
from bpy.types import Panel, PropertyGroup, UIList
from bpy.props import IntProperty, BoolProperty, CollectionProperty
from ..utils.animation import (
    delete_transform_keyframes,
    remove_color_keyframes,
)
from ..operators.keyframe_operators import (
    get_keyframe_targets,
    get_filtered_keyframe_targets,
    get_keyframe_frames,
    get_keyframe_animated_objects,
    get_puppet_member_objects,
    delete_keyframe_metadata,
    delete_lattice_deformation_keyframes,
)
# Imported from its defining module rather than laundered through
# keyframe_operators, which merely re-exported it.
from ..utils.brownian import remove_brownian_segments_touching


# ---------------------------------------------------------------------------
# Scrolling keyframe list — backed by a CollectionProperty so we can use
# template_list (the only native widget that gives us a fixed-row scroll
# region; a plain column() of boxes just expands as long as there are
# items, which gets ugly past ~10 keyframes).
# ---------------------------------------------------------------------------

class PROTEINBLENDER_KeyframeListItem(PropertyGroup):
    """One row in the keyframe scroll list. We mirror the computed frames
    list into this collection on each draw — the source of truth is still
    the F-Curves; this is a UI cache."""
    frame: IntProperty(default=-1)


class PROTEINBLENDER_UL_keyframes(UIList):
    """Scrolling list of ProteinBlender keyframes.

    template_list (which renders this UIList) caps the visible area at
    ``rows=N`` and scrolls beyond that. Each row shows the frame
    number + jump / edit / delete buttons — identical to the old
    per-frame ``row()`` layout, just inside a scrolling container.
    """

    def draw_item(self, context, layout, data, item, icon,
                  active_data, active_propname):
        if self.layout_type in {'DEFAULT', 'COMPACT'}:
            current = context.scene.frame_current
            is_cur = (item.frame == current)
            row = layout.row(align=True)
            jump_op = row.operator(
                "proteinblender.jump_to_keyframe",
                text=f"Frame {item.frame}",
                icon='KEYFRAME_HLT' if is_cur else 'KEYFRAME',
                depress=is_cur,
            )
            jump_op.frame = item.frame
            row.operator(
                "proteinblender.edit_keyframe", text="",
                icon='GREASEPENCIL',
            ).frame = item.frame
            row.operator(
                "proteinblender.delete_keyframe", text="",
                icon='X',
            ).frame = item.frame
        elif self.layout_type == 'GRID':
            layout.alignment = 'CENTER'
            layout.label(text=f"Frame {item.frame}")


# --- Deferred sync of the keyframe list collection ---
#
# Blender forbids mutating ID datablocks (including Scene CollectionProperty
# rows) during ``draw()`` — calling ``kf_list.clear()`` directly from the
# panel raises:
#     AttributeError: Writing to ID classes in this context is not allowed
# So when draw sees a mismatch between the live frames list and the
# collection, it stages the desired state in this module-level slot and
# registers a one-shot timer. The timer runs *outside* the draw context,
# applies the change safely, and tags the property areas for redraw so
# the user sees the new list within one tick.
#
# Idempotent: multiple draws with the same target frames just rewrite the
# pending state to the same value; ``is_registered`` keeps the timer
# single-fire.

_pending_kf_sync = {"frames": None, "scene_name": None}


def _apply_pending_kf_sync():
    name = _pending_kf_sync.get("scene_name")
    target = _pending_kf_sync.get("frames")
    _pending_kf_sync["scene_name"] = None
    _pending_kf_sync["frames"] = None
    if not name or target is None:
        return None
    scene = bpy.data.scenes.get(name)
    if scene is None:
        return None
    current = [it.frame for it in scene.pb_keyframe_list]
    if current == target:
        return None
    scene.pb_keyframe_list.clear()
    for f in target:
        scene.pb_keyframe_list.add().frame = f
    # Force the panel to redraw with the freshly populated list.
    if bpy.context and bpy.context.screen:
        for area in bpy.context.screen.areas:
            if area.type == 'PROPERTIES':
                area.tag_redraw()
    return None  # one-shot timer


def _sync_keyframe_collection(scene, frames):
    """If the collection diverges from *frames*, stage the new value and
    register a deferred apply. Safe to call from draw — no ID mutation
    happens here."""
    current = [it.frame for it in scene.pb_keyframe_list]
    if current == frames:
        return
    _pending_kf_sync["frames"] = list(frames)
    _pending_kf_sync["scene_name"] = scene.name
    if not bpy.app.timers.is_registered(_apply_pending_kf_sync):
        bpy.app.timers.register(
            _apply_pending_kf_sync, first_interval=0.0,
        )


class PROTEINBLENDER_PT_animation(Panel):
    """Animation panel: create, navigate and delete keyframes."""
    bl_label = "Animate Scene"
    bl_idname = "PROTEINBLENDER_PT_animation"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "scene"
    bl_options = {'HIDE_HEADER', 'HEADER_LAYOUT_EXPAND'}
    bl_order = 10  # Last of the addon's panels

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        current = scene.frame_current

        # Selection scoping is now opt-in via a toggle on the keyframe
        # list header. Default ON — same behaviour as before. When OFF,
        # the panel always shows every keyframe in the scene.
        filter_on = scene.pb_keyframe_filter_by_selection
        if filter_on:
            targets, n_selected = get_filtered_keyframe_targets(context)
        else:
            targets = get_keyframe_targets(context)
            n_selected = 0
        frames = get_keyframe_frames(context, targets=targets)

        main_box = layout.box()
        main_box.label(text="Animate Scene", icon='PLAY')
        main_box.separator()
        col = main_box.column(align=True)

        lighting = col.row()
        lighting.scale_y = 1.2
        lighting.operator("proteinblender.setup_lighting", icon='LIGHT_AREA')
        col.separator()

        # --- Keyframe tools:  |< prev  |  Create/Edit  |  next >|  ---
        tools = col.box().column(align=True)
        tools.label(text="Keyframe Tools", icon='KEYFRAME')
        tools.separator()

        nav = tools.row(align=True)
        nav.scale_y = 1.4

        prev_frames = [f for f in frames if f < current]
        next_frames = [f for f in frames if f > current]

        sub = nav.row(align=True)
        sub.enabled = bool(prev_frames)
        sub.operator("proteinblender.jump_to_keyframe", text="",
                     icon='PREV_KEYFRAME').frame = prev_frames[-1] if prev_frames else -1

        if current in frames:
            nav.operator("proteinblender.create_keyframe", text="Edit Keyframe", icon='KEYFRAME')
        else:
            nav.operator("proteinblender.create_keyframe", text="Create Keyframe", icon='KEYFRAME_HLT')

        sub = nav.row(align=True)
        sub.enabled = bool(next_frames)
        sub.operator("proteinblender.jump_to_keyframe", text="",
                     icon='NEXT_KEYFRAME').frame = next_frames[0] if next_frames else -1

        tools.separator()
        tools.label(text=f"Current Frame: {current}", icon='TIME')

        # --- Keyframe list: scrolling once past 10 entries ---
        tools.separator()
        list_box = tools.column(align=True)

        # Header: title on the left, "filter by selection" toggle on the
        # right. The toggle pinches to icon-only (FILTER) and depresses
        # when active so it reads as a stateful button.
        header_row = list_box.row(align=True)
        header_row.label(text=f"Keyframes ({len(frames)})", icon='KEYFRAME')
        header_row.prop(
            scene, "pb_keyframe_filter_by_selection",
            text="", icon='FILTER', toggle=True,
        )

        if filter_on and n_selected > 0:
            obj_word = "object" if n_selected == 1 else "objects"
            list_box.label(
                text=f"Filtered to {n_selected} selected {obj_word}",
                icon='RESTRICT_SELECT_OFF',
            )

        if frames:
            _sync_keyframe_collection(scene, frames)
            list_box.template_list(
                "PROTEINBLENDER_UL_keyframes", "pb_keyframes",
                scene, "pb_keyframe_list",
                scene, "pb_keyframe_list_index",
                rows=min(10, len(frames)),
                maxrows=10,
            )
        else:
            empty_msg = (
                "No keyframes for the selected object"
                if filter_on and n_selected > 0 else "No keyframes yet"
            )
            list_box.label(text=empty_msg, icon='INFO')

        layout.separator()


class PROTEINBLENDER_OT_jump_to_keyframe(bpy.types.Operator):
    """Move the playhead to this keyframe"""
    bl_idname = "proteinblender.jump_to_keyframe"
    bl_label = "Jump to Keyframe"

    frame: IntProperty(default=-1)

    def execute(self, context):
        if self.frame >= 0:
            context.scene.frame_set(self.frame)
        return {'FINISHED'}


class PROTEINBLENDER_OT_edit_keyframe(bpy.types.Operator):
    """Jump to this keyframe and open the keyframe editor for it"""
    bl_idname = "proteinblender.edit_keyframe"
    bl_label = "Edit Keyframe"
    bl_options = {'REGISTER', 'UNDO'}

    frame: IntProperty(default=-1)
    # Headless / automated-test escape hatch: skip the modal dialog and just
    # jump the playhead. Hidden + SKIP_SAVE so it never sticks across UI
    # invocations — only a deliberate scripted caller sets it.
    skip_dialog: BoolProperty(
        default=False, options={'HIDDEN', 'SKIP_SAVE'},
        description="Skip the modal dialog (used by MCP / automated tests)",
    )

    def execute(self, context):
        if self.frame < 0:
            return {'CANCELLED'}
        # Move the playhead first — the create_keyframe operator's invoke()
        # seeds its dialog from scene.frame_current and loads each puppet's
        # stored metadata for that frame, so it has to be set BEFORE we
        # invoke. Calling with 'INVOKE_DEFAULT' makes it pop its dialog
        # exactly like clicking the tools row's "Edit Keyframe" button.
        #
        # Only when the playhead is elsewhere: frame_set() replays the keys,
        # which overwrites every change not keyed yet. On the frame already
        # shown that wiped the very move the dialog was opened to key, and OK
        # then keyed the old position again.
        if context.scene.frame_current != self.frame:
            context.scene.frame_set(self.frame)
        if self.skip_dialog:
            return {'FINISHED'}
        return bpy.ops.proteinblender.create_keyframe('INVOKE_DEFAULT')


class PROTEINBLENDER_OT_delete_keyframe(bpy.types.Operator):
    """Delete every ProteinBlender keyframe at this frame — across all puppets
    and DNA/RNA molecules, including puppet domain pose/color keyframes"""
    bl_idname = "proteinblender.delete_keyframe"
    bl_label = "Delete Keyframe"
    bl_options = {'REGISTER', 'UNDO'}

    frame: IntProperty(default=-1)

    def execute(self, context):
        if self.frame < 0:
            return {'CANCELLED'}
        for _label, obj, kind, item_id in get_keyframe_targets(context):
            if kind == 'MORPHSET':
                from ..core.morphsets import delete_key
                delete_key(context, self.frame, item_id)
                continue
            objs = list(get_keyframe_animated_objects(obj, kind))  # molecule + DNA bend nodes, or membrane + holes
            if kind == 'PUPPET':
                objs += get_puppet_member_objects(context, item_id)
            # Tear down any Brownian segment anchored at this frame BEFORE
            # the transform-key sweep below: the user keyframe being deleted
            # is either a segment's start or its end, so the segment's bake
            # reference disappears either way. Without this the JITTER keys
            # would survive (the transform sweep skips them because they
            # don't sit on self.frame — JITTER keys are baked between the
            # endpoints, not on them). Brownian is puppet-only, so we only
            # call this for PUPPET targets.
            if kind == 'PUPPET':
                remove_brownian_segments_touching(obj, self.frame)
            for o in objs:
                delete_transform_keyframes(o, self.frame)
                remove_color_keyframes(o, self.frame)
            # Membrane lattice deformation keys live on the lattice DATA, not
            # any object transform — they need their own teardown call.
            if kind == 'MEMBRANE':
                delete_lattice_deformation_keyframes(obj, self.frame)
            # A filament's numbers are keyed on its object, beside the
            # transform, and go with it.
            if kind == 'FILAMENT':
                from ..core.filament_animation import delete_parameter_keyframes
                delete_parameter_keyframes(obj, self.frame)
            # A ligand group's color and size keys sit on its node tree.
            if kind == 'HETERO':
                from ..core.hetero_groups import delete_keyframes
                delete_keyframes(obj, self.frame)
            delete_keyframe_metadata(obj, self.frame)

        for area in context.screen.areas:
            if area.type in ('PROPERTIES', 'VIEW_3D', 'DOPESHEET_EDITOR', 'TIMELINE'):
                area.tag_redraw()
        self.report({'INFO'}, f"Deleted keyframe at frame {self.frame}")
        return {'FINISHED'}


# Class registration is owned by ``proteinblender.panels.__init__``'s
# central CLASSES list. This module only exposes a ``register_props`` /
# ``unregister_props`` pair (called from the same central place) for the
# scene-level keyframe-list state.

def register_props():
    bpy.types.Scene.pb_keyframe_list = CollectionProperty(
        type=PROTEINBLENDER_KeyframeListItem,
    )
    bpy.types.Scene.pb_keyframe_list_index = IntProperty(default=0)
    bpy.types.Scene.pb_keyframe_filter_by_selection = BoolProperty(
        name="Filter Keyframes by Selection",
        description=(
            "When on, the keyframe list only shows frames belonging to the "
            "currently selected object(s) — clicking a chain, hole, or "
            "bend node scopes the list to that target. When off, every "
            "scene keyframe is shown regardless of selection."
        ),
        default=False,
    )


def unregister_props():
    for attr in ("pb_keyframe_list", "pb_keyframe_list_index",
                 "pb_keyframe_filter_by_selection"):
        if hasattr(bpy.types.Scene, attr):
            try:
                delattr(bpy.types.Scene, attr)
            except Exception:
                pass
