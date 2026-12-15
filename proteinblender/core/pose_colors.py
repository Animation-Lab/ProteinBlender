"""Named, slot-based palettes shared by pose cards, keyframes and Brain nodes."""

from functools import lru_cache

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty,
                       FloatVectorProperty, IntProperty, StringProperty)
from bpy.types import PropertyGroup
from mathutils import Color

CAPTURED = "CAPTURED"
KEEP = "KEEP"


class PoseColorMember(PropertyGroup):
    """One swatch, identified independently of the object's name and row order."""
    slot_id: StringProperty()
    enabled: BoolProperty(name="Include", default=True,
                          description="Change this member's color when using this palette")
    color: FloatVectorProperty(name="Color", size=4, subtype='COLOR', min=0, max=1,
                               default=(0.8, 0.8, 0.8, 1.0))


class PoseColorVariant(PropertyGroup):
    uid: StringProperty()
    name: StringProperty(name="Label")
    members: CollectionProperty(type=PoseColorMember)


class ColorTiming:
    """RNA mixin. Color duration never changes the conformation blend or wait clock."""
    color_transition: EnumProperty(
        name="Color change",
        items=[('INSTANT', "Instant", "Switch on the event frame"),
               ('GRADUAL', "Gradual", "Fade linearly from the current color starting on the event frame")],
        default='INSTANT')
    color_unit: EnumProperty(
        name="Duration unit",
        items=[('FRAMES', "Frames", "Duration in animation frames"),
               ('SECONDS', "Seconds", "Playback seconds at the scene frame rate")],
        default='FRAMES')
    color_frames: IntProperty(name="Frames", min=1, soft_max=250, default=10)
    color_seconds: FloatProperty(name="Seconds", min=0.001, soft_max=10, default=0.5, precision=3)


def duration_frames(scene, settings):
    if settings.color_transition == 'INSTANT':
        return 0
    if settings.color_unit == 'SECONDS':
        fps = scene.render.fps / scene.render.fps_base
        return max(1, round(settings.color_seconds * fps))
    return settings.color_frames


def draw_timing(layout, settings):
    layout.row(align=True).prop(settings, "color_transition", expand=True)
    if settings.color_transition == 'GRADUAL':
        row = layout.row(align=True)
        row.prop(settings, "color_frames" if settings.color_unit == 'FRAMES' else "color_seconds", text="")
        row.prop(settings, "color_unit", text="")


def draw_choice(row, pose, owner):
    """Keep the conformation thumbnail and show the selected swatches beside it."""
    uid = owner.color_uid
    if uid != KEEP and (uid == CAPTURED or variant(pose, uid)):
        seen = set()
        for rgba in palette(pose, uid).values():
            if rgba in seen:
                continue
            # Node dots expect display RGB. The color picker stores linear RGB.
            display = Color(rgba[:3]).from_scene_linear_to_srgb()
            row.template_node_socket(color=(*display, rgba[3]))
            seen.add(rgba)
            if len(seen) == 3:
                break
    row.prop(owner, "color_choice", text="" if owner == pose else "Color")


def variant(pose, uid):
    if pose is None:
        return None
    return next((v for v in pose.color_variants if v.uid == uid), None)


def palette(pose, uid):
    """Map live pose slots to RGBA. New/unselected members keep their own color."""
    if uid == KEEP:
        return {}
    if uid == CAPTURED:
        return {t.slot_id: tuple(t.color) for t in pose.transforms
                if t.has_color and not t.is_controller}
    selected = variant(pose, uid)
    if selected is None:
        raise ValueError(f"Choose a color again for '{pose.name}'. The saved color was deleted.")
    slots = {t.slot_id for t in pose.transforms if not t.is_controller}
    return {m.slot_id: tuple(m.color) for m in selected.members if m.enabled and m.slot_id in slots}


def read_color(obj):
    """Only capture members with a color the pose controls can actually change."""
    if obj is None or obj.get("pb_is_nucleic_acid"):
        return None
    if obj.get("pb_hetero_group"):
        from . import hetero_groups
        return hetero_groups.get_color(obj)
    from .visual_style import find_style_node, get_object_color
    if find_style_node(obj) is not None:
        return get_object_color(obj)
    return None


def apply_color(obj, rgba):
    if obj.get("pb_hetero_group"):
        from . import hetero_groups
        hetero_groups.set_color(obj, rgba)
    elif not obj.get("pb_is_nucleic_acid"):
        from .visual_style import apply_color_to_object
        apply_color_to_object(obj, rgba, select=False)


def targets(scene, pose, uid, puppet_id=None):
    """Resolve by stable slot, including old pose files and renamed members."""
    from ..panels.pose_library_panel import backfill_slot_ids, resolve_transform_object
    backfill_slot_ids(scene, pose)
    colors = palette(pose, uid)
    rows = {it.item_id: it for it in scene.outliner_items if "_ref_" not in it.item_id}
    for t in pose.transforms:
        if t.slot_id not in colors or (puppet_id and t.puppet_id != puppet_id):
            continue
        obj = resolve_transform_object(scene, t, rows)
        if obj is not None and read_color(obj) is not None:
            yield t, obj, colors[t.slot_id]


def _choice_pose(owner, context):
    if hasattr(owner, "color_variants"):
        return owner
    from ..panels.pose_library_panel import find_pose_by_uid
    return find_pose_by_uid((context or bpy.context).scene, owner.pose_uid)


# Blender borrows strings from dynamic enums. Cache the complete tuples, and
# store the UID instead of the menu index so renames/deletes never retarget it.
@lru_cache(maxsize=512)
def _items(choices):
    items = [
        (KEEP, "Keep current", "Leave colors unchanged when applying this pose", 'FORWARD', 0),
        (CAPTURED, "Captured", "Original colors saved with the pose", 'COLOR', 1),
    ]
    for uid, name in choices:
        items.append((uid, name, f"Use the colors saved as {name}", 'COLOR', len(items)))
    return items


def choice_items(self, context):
    pose = _choice_pose(self, context)
    choices = tuple((v.uid, v.name) for v in pose.color_variants) if pose else ()
    return _items(choices)


def choice_get(self):
    return next((v[4] for v in choice_items(self, None) if v[0] == self.color_uid), 0)


def choice_set(self, index):
    items = choice_items(self, None)
    if 0 <= index < len(items):
        self.color_uid = items[index][0]


def snapshot_appearance(obj):
    """Test on Puppet may temporarily replace element colors with solid RGB."""
    from . import hetero_groups, visual_style
    rgba = read_color(obj)
    if rgba is None:
        return None
    # Snapshot records cross a JSON boundary while Test on Puppet is active.
    # Keep the types identical so untouched members take the early return.
    rgba = list(rgba)
    if obj.get("pb_hetero_group"):
        return {"color": rgba, "element": hetero_groups.by_element(obj)}
    style = visual_style.find_style_node(obj)
    tree = style.id_data
    material = style.inputs.get("Material")
    mat = material.default_value if material else None
    if mat and mat.node_tree:
        shader = next((n for n in mat.node_tree.nodes if n.type == 'BSDF_PRINCIPLED'), None)
        if shader:
            rgba[3] = shader.inputs["Alpha"].default_value
    record = {"color": rgba, "material": mat.name if mat else ""}
    node = tree.nodes.get("Set Color")
    socket = node.inputs.get("Color") if node else None
    if socket and socket.is_linked:
        link = socket.links[0]
        record["source"] = [link.from_node.name, link.from_socket.name]
        record["had_combine"] = "Custom Combine Color" in tree.nodes
        if link.from_node.name == visual_style.POSE_ELEMENTS:
            record["element_weight"] = link.from_node.inputs[0].default_value
    return record


def restore_appearance(obj, record):
    from . import hetero_groups, visual_style
    current = snapshot_appearance(obj)
    if current is None or current == record:
        return
    if "element" in record:
        hetero_groups.set_color(obj, record["color"], element=record["element"])
        return
    # Reconnect the original coloring network (including atom-specific
    # colors), and put back the shared style material if the preview copied it.
    style = visual_style.find_style_node(obj)
    tree = style.id_data
    source, output = record.get("source", ("", ""))
    if source in {"Custom Combine Color", visual_style.POSE_ELEMENTS}:
        apply_color(obj, record["color"])
        if "element_weight" in record:
            tree.nodes[source].inputs[0].default_value = record["element_weight"]
    elif source in tree.nodes and "Set Color" in tree.nodes:
        tree.links.new(tree.nodes[source].outputs[output], tree.nodes["Set Color"].inputs["Color"])
        if not record["had_combine"] and "Custom Combine Color" in tree.nodes:
            tree.nodes.remove(tree.nodes["Custom Combine Color"])
        if current["material"] == record["material"] and current["color"][3] != record["color"][3]:
            visual_style.apply_material_transparency_to_style_node(obj, record["color"][3])
    material = visual_style.find_style_node(obj).inputs.get("Material")
    if material and current["material"] != record["material"]:
        preview = material.default_value
        material.default_value = bpy.data.materials.get(record["material"])
        if preview and preview.users == 0 and preview.name.startswith("MN_Transparent_"):
            bpy.data.materials.remove(preview)
