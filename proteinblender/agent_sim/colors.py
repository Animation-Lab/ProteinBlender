"""Per-copy pose color animation on shared, frozen simulation geometry."""

import bpy
import numpy as np

from ..core import hetero_groups, pose_colors
from ..core.pose_color_animation import transition_points
from ..core.visual_style import POSE_ELEMENTS, find_style_node

MATERIAL_TAG = "pb_sim_color_material"
_ORIGINAL = "pb_pose_original"


def _color_material(original, retain_original, by_element):
    """One shader per source material, shared across arbitrarily many copies.

    The bake drives Object Info, so copies can change color at different
    times without duplicating geometry or animating the template material.
    Respect both regular Principled and ProteinBlender Illustration shading.
    """
    mat = original.copy() if original else bpy.data.materials.new("PB Pose Color")
    mat[MATERIAL_TAG] = True
    mat.name = "PB Pose Color · " + (original.name if original else "Default")
    mat.use_fake_user = False
    tree = mat.node_tree
    nodes, links = tree.nodes, tree.links
    shader = next((n.name for n in nodes if n.type == 'BSDF_PRINCIPLED'), None)
    if shader is None:
        # Preserve custom non-Principled shaders.
        return mat

    info = nodes.new('ShaderNodeObjectInfo').name
    nodes[info].location = (-870, 350)
    color_node = info
    if retain_original or by_element:
        mix = nodes.new('ShaderNodeMixRGB').name
        nodes[mix].location = (-330, 430)
        if retain_original:
            # Premultiplied RGB + remaining fraction of the original
            # per-atom color. Remains linear even if a fade is interrupted.
            weight = nodes.new('ShaderNodeAttribute').name
            nodes[weight].attribute_type = 'OBJECT'
            nodes[weight].attribute_name = _ORIGINAL
            nodes[weight].location = (-870, 600)
            nodes[mix].blend_type = 'ADD'
            links.new(nodes[weight].outputs["Fac"], nodes[mix].inputs[0])
            links.new(nodes[info].outputs["Color"], nodes[mix].inputs[1])
        else:
            # A ligand's by-element swatch controls only its carbon atoms.
            attr = nodes.new('ShaderNodeAttribute').name
            nodes[attr].attribute_name = "atomic_number"
            nodes[attr].location = (-1050, 700)
            carbon = nodes.new('ShaderNodeMath').name
            nodes[carbon].operation = 'COMPARE'
            nodes[carbon].location = (-650, 700)
            nodes[carbon].inputs[1].default_value = 6.0
            nodes[carbon].inputs[2].default_value = 0.01
            links.new(nodes[attr].outputs["Fac"], nodes[carbon].inputs[0])
            links.new(nodes[carbon].outputs[0], nodes[mix].inputs[0])
            links.new(nodes[info].outputs["Color"], nodes[mix].inputs[2])
        # Frozen ligand meshes can have a blank material slot alongside
        # MN Default. An unlinked Principled input is a valid color too.
        base = nodes[shader].inputs["Base Color"]
        source = nodes[mix].inputs[2 if retain_original else 1]
        if base.is_linked:
            links.new(base.links[0].from_socket, source)
        else:
            source.default_value = base.default_value
        color_node = mix

    color = nodes[color_node].outputs["Color"]
    links.new(color, nodes[shader].inputs["Base Color"])
    links.new(nodes[info].outputs["Alpha"], nodes[shader].inputs["Alpha"])
    if "PB Illustration Color" in nodes:
        links.new(color, nodes["PB Illustration Color"].inputs[1])
    if "PB Illustration Alpha" in nodes:
        links.new(nodes[info].outputs["Alpha"], nodes["PB Illustration Alpha"].inputs[0])
    return mat


def _clip(points, first, last):
    """Keep only visible keys, sampling any ramp cut by Skip Idle Wait or the end."""
    frames = sorted(points)
    for frame in (first, last):
        if frame in points or not frames[0] < frame < frames[-1]:
            continue
        i = next(i for i, f in enumerate(frames) if f > frame)
        a, b = frames[i - 1], frames[i]
        value, interp = points[a]
        if interp == 'LINEAR':
            u = (frame - a) / (b - a)
            value = tuple(x + (y - x) * u for x, y in zip(value, points[b][0]))
        points[frame] = (value, interp)
    if frames[-1] < first:
        points[first] = points[frames[-1]]
    return sorted(f for f in points if first <= f <= last)


class ColorBake:
    def __init__(self, scene, frame_start, n_frames):
        self.scene = scene
        self.frame_start = frame_start
        self.n_frames = n_frames
        self.palettes = {}
        self.materials = {}

    def tracks(self, changes):
        """Resolve stable slots once, then route by each frozen piece's actual
        owner. A ligand riding on a chain must not inherit the chain's color."""
        from ..panels.pose_library_panel import find_pose_by_uid
        tracks = {}
        for change in changes:
            key = change.pose_uid, change.color_uid
            if key not in self.palettes:
                pose = find_pose_by_uid(self.scene, change.pose_uid)
                self.palettes[key] = {
                    obj.name: rgba for _, obj, rgba in pose_colors.targets(self.scene, pose, change.color_uid)
                }
            for source, rgba in self.palettes[key].items():
                tracks.setdefault(source, []).append((change.frame, rgba, change.duration))
        return tracks

    def prepare(self, obj, source, changes):
        """Assign the shared color material and compute sparse keyframe points.

        Returns ``(frames, values, holds, retain)`` for either cached playback
        or slotted-Action baking.
        """
        original = bpy.data.objects[source]
        initial = pose_colors.read_color(original)
        ligand = original.get("pb_hetero_group")
        by_element = bool(ligand and hetero_groups.by_element(original)
                          and hetero_groups.has_carbon(original))
        # Until the first explicit switch, keep a template's element colors.
        retain = False
        if not ligand and changes[0][0] + changes[0][2] > 0:
            nodes = find_style_node(original).id_data.nodes
            retain = "Custom Combine Color" not in nodes or POSE_ELEMENTS in nodes
        if retain:
            initial = (0, 0, 0, initial[3], 1)
            changes = [(f, (*rgba, 0), d) for f, rgba, d in changes]
        points = transition_points(initial, changes)
        frames = _clip(points, 0, self.n_frames - 1)
        values = np.array([points[f][0] for f in frames])
        holds = [points[f][1] == 'CONSTANT' for f in frames]
        obj.color = values[0, :4]
        if retain:
            obj[_ORIGINAL] = float(values[0, 4])

        if not obj.material_slots:
            obj.data.materials.append(None)
        for slot in obj.material_slots:
            key = slot.material, retain, by_element
            if key not in self.materials:
                self.materials[key] = _color_material(*key)
            slot.link = 'OBJECT'
            slot.material = self.materials[key]
        return frames, values, holds, retain

    def write(self, obj, source, changes, action):
        from .bake import _write_fcurve_bulk
        frames, values, hold_flags, retain = self.prepare(obj, source, changes)
        holds = [i for i, h in enumerate(hold_flags) if h]
        times = np.array(frames, dtype=np.float64) + self.frame_start
        for index in range(values.shape[1]):
            if np.all(values[:, index] == values[0, index]):
                continue
            path = "color" if index < 4 else f'["{_ORIGINAL}"]'
            _write_fcurve_bulk(action, obj, path, times, values[:, index],
                               index=index if index < 4 else -1, constant_indices=holds)
