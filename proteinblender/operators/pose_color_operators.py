"""Pose card actions. Color edits are staged on the dialog until OK."""

import uuid

import bpy
from bpy.props import BoolProperty, CollectionProperty, FloatVectorProperty, IntProperty, StringProperty
from bpy.types import Operator, UIList

from ..core import pose_colors


def _pose(operator, context):
    from ..panels.pose_library_panel import dock_edit_active, DOCK_EDIT_WARNING
    scene = context.scene
    if dock_edit_active(scene):
        operator.report({'WARNING'}, DOCK_EDIT_WARNING)
        return None
    if not 0 <= operator.pose_index < len(scene.pose_library):
        operator.report({'WARNING'}, "The pose no longer exists")
        return None
    return scene.pose_library[operator.pose_index]


def _all_members(self):
    return all(m.enabled for m in self.members)


def _set_all_members(self, enabled):
    for member in self.members:
        member.enabled = enabled


def _draw_swatch(row, member, shared):
    row.prop(member, "enabled", text="")
    controls = row.row(align=True)
    controls.enabled = member.enabled
    if shared:
        controls.label(text=member.name)
        return
    split = controls.split(factor=0.74)
    split.label(text=member.name)
    split.prop(member, "color", text="")


class PROTEINBLENDER_UL_pose_colors(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        _draw_swatch(layout.row(align=True), item, data.use_shared_color)


class PROTEINBLENDER_OT_save_pose_color(Operator):
    bl_idname = "proteinblender.save_pose_color"
    bl_label = "Save Pose Color"
    bl_options = {'UNDO'}

    pose_index: IntProperty(options={'HIDDEN', 'SKIP_SAVE'})
    color_uid: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    tree_name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    node_id: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    label: StringProperty(name="Label", maxlen=64, options={'SKIP_SAVE'})
    members: CollectionProperty(type=pose_colors.PoseColorMember, options={'SKIP_SAVE'})
    member_index: IntProperty(options={'SKIP_SAVE'})
    all_members: BoolProperty(name="All members", get=_all_members, set=_set_all_members,
                              description="Check or uncheck every member", options={'SKIP_SAVE'})
    use_shared_color: BoolProperty(name="One color", options={'SKIP_SAVE'},
                                   description="Use the same swatch for every checked member")
    shared_color: FloatVectorProperty(name="Shared color", size=4, subtype='COLOR', min=0, max=1,
                                      default=(0.8, 0.8, 0.8, 1.0), options={'SKIP_SAVE'})

    @classmethod
    def description(cls, context, properties):
        if properties.color_uid:
            return "Edit this label and its member colors without changing the pose"
        if properties.node_id:
            return "Add a named color to the pose and use it on this node"
        return "Save the current member colors under a new label, without capturing positions"

    def _populate(self, context, pose):
        from ..panels.pose_library_panel import backfill_slot_ids, resolve_transform_object
        backfill_slot_ids(context.scene, pose)
        selected = pose_colors.variant(pose, self.color_uid)
        saved = {m.slot_id: m for m in selected.members} if selected else {}
        rows = {it.item_id: it for it in context.scene.outliner_items if "_ref_" not in it.item_id}
        for t in pose.transforms:
            if t.is_controller:
                continue
            obj = resolve_transform_object(context.scene, t, rows)
            rgba = pose_colors.read_color(obj)
            if rgba is None:
                continue
            member = self.members.add()
            member.slot_id = t.slot_id
            row = rows.get(t.slot_id.partition(":")[2])
            member.name = f"{t.puppet_name} · {row.name if row else obj.name}"
            old = saved.get(t.slot_id)
            member.enabled = old.enabled if old else selected is None
            member.color = old.color if old else rgba

    def invoke(self, context, event):
        pose = _pose(self, context)
        if pose is None:
            return {'CANCELLED'}
        selected = pose_colors.variant(pose, self.color_uid)
        if selected:
            self.label = selected.name
        else:
            names = {v.name.casefold() for v in pose.color_variants}
            n = 1
            while f"color {n}" in names:
                n += 1
            self.label = f"Color {n}"
        self._populate(context, pose)
        if not self.members:
            self.report({'WARNING'}, "No colorable members found for this pose")
            return {'CANCELLED'}
        enabled = [m for m in self.members if m.enabled]
        self.shared_color = (enabled[0] if enabled else self.members[0]).color
        if selected and len(enabled) > 1:
            self.use_shared_color = len({tuple(m.color) for m in enabled}) == 1
        return context.window_manager.invoke_props_dialog(
            self, width=400, title=f"{'Edit' if selected else 'Add'} Color · {pose.name}",
            confirm_text="Save Color")

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "label")
        layout.label(text="Only checked members change color.", icon='INFO')
        if len(self.members) > 1:
            row = layout.row()
            row.prop(self, "all_members")
            row.prop(self, "use_shared_color")
            if self.use_shared_color:
                row.prop(self, "shared_color", text="")
        if len(self.members) > 8:
            layout.template_list("PROTEINBLENDER_UL_pose_colors", "", self, "members",
                                 self, "member_index", rows=8)
        else:
            col = layout.column(align=True)
            for member in self.members:
                _draw_swatch(col.row(align=True), member, self.use_shared_color)

    def execute(self, context):
        from ..panels.pose_library_panel import backfill_pose_uids
        pose = _pose(self, context)
        if pose is None:
            return {'CANCELLED'}
        label = self.label.strip()
        names = {v.name.casefold() for v in pose.color_variants if v.uid != self.color_uid}
        if not label or label.casefold() in names | {"captured", "keep current"}:
            self.report({'WARNING'}, "Give this color a unique, non-empty label")
            return {'CANCELLED'}
        selected = pose_colors.variant(pose, self.color_uid)
        if self.color_uid and not selected:
            self.report({'WARNING'}, "The color no longer exists")
            return {'CANCELLED'}
        node = None
        if self.node_id:
            from ..agent_sim.brain_tree import find_node_by_id
            tree = bpy.data.node_groups.get(self.tree_name)
            node = find_node_by_id(tree, self.node_id) if tree else None
            if not node or node.bl_idname != 'PBNodePose' or node.pose_uid != pose.uid:
                self.report({'WARNING'}, "The Pose node has changed")
                return {'CANCELLED'}
        if not self.members:
            self._populate(context, pose)
        if not any(m.enabled for m in self.members):
            self.report({'WARNING'}, "Choose at least one member to color")
            return {'CANCELLED'}
        backfill_pose_uids(context.scene)
        if selected is None:
            selected = pose.color_variants.add()
            selected.uid = uuid.uuid4().hex
        selected.name = label
        selected.members.clear()
        for swatch in self.members:
            m = selected.members.add()
            m.slot_id = swatch.slot_id
            m.color = self.shared_color if self.use_shared_color and swatch.enabled else swatch.color
            m.enabled = swatch.enabled
        if node:
            node.color_uid = selected.uid
        else:
            pose.color_uid = selected.uid
        return {'FINISHED'}


class PROTEINBLENDER_OT_delete_pose_color(Operator):
    bl_idname = "proteinblender.delete_pose_color"
    bl_label = "Remove Pose Color"
    bl_description = "Remove this named color. Already keyed colors stay on the timeline"
    bl_options = {'UNDO'}

    pose_index: IntProperty(options={'SKIP_SAVE'})
    color_uid: StringProperty(options={'SKIP_SAVE'})

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        pose = _pose(self, context)
        if pose is None:
            return {'CANCELLED'}
        for i, v in enumerate(pose.color_variants):
            if v.uid != self.color_uid:
                continue
            for tree in bpy.data.node_groups:
                if tree.bl_idname != 'PBBrainTree':
                    continue
                for node in tree.nodes:
                    if (node.bl_idname == 'PBNodePose' and node.pose_uid == pose.uid
                            and node.color_uid == v.uid):
                        self.report({'WARNING'}, f"Change the color on '{node.label or node.name}' "
                                                f"in '{tree.name}' before removing '{v.name}'")
                        return {'CANCELLED'}
            if pose.color_uid == v.uid:
                pose.color_uid = pose_colors.CAPTURED
            pose.color_variants.remove(i)
            return {'FINISHED'}
        return {'CANCELLED'}


class PROTEINBLENDER_OT_keyframe_pose_color(pose_colors.ColorTiming, Operator):
    bl_idname = "proteinblender.keyframe_pose_color"
    bl_label = "Key Pose Color"
    bl_description = "Animate only the selected colors, starting at the current frame"
    bl_options = {'UNDO'}

    pose_index: IntProperty(options={'HIDDEN', 'SKIP_SAVE'})
    color_uid: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def invoke(self, context, event):
        pose = _pose(self, context)
        if pose is None:
            return {'CANCELLED'}
        self.color_uid = pose.color_uid
        return context.window_manager.invoke_props_dialog(self, width=320, confirm_text="Key Color")

    def draw(self, context):
        scene = context.scene
        pose = scene.pose_library[self.pose_index]
        selected = pose_colors.variant(pose, self.color_uid)
        self.layout.label(text=f"{pose.name} · {selected.name if selected else 'Captured'}", icon='COLOR')
        pose_colors.draw_timing(self.layout, self)
        n = pose_colors.duration_frames(scene, self)
        frame = scene.frame_current
        self.layout.label(text=f"Frames {frame} – {frame + n}" if n else f"Frame {frame}", icon='TIME')

    def execute(self, context):
        from ..core.pose_color_animation import key_pose_color
        pose = _pose(self, context)
        if pose is None:
            return {'CANCELLED'}
        try:
            key_pose_color(context, pose, self.color_uid or pose.color_uid,
                           context.scene.frame_current, self)
        except ValueError as exc:
            self.report({'WARNING'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


CLASSES = (
    PROTEINBLENDER_UL_pose_colors,
    PROTEINBLENDER_OT_save_pose_color,
    PROTEINBLENDER_OT_delete_pose_color,
    PROTEINBLENDER_OT_keyframe_pose_color,
)
