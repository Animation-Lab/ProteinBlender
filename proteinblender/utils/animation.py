"""Animation utilities for ProteinBlender.

This module provides centralized keyframe functions using quaternion rotation
for proper shortest-path interpolation.
"""

import bpy
from mathutils import Quaternion


# Blender 5.0 (4.4+) changed the animation API - fcurves are now in slots/layers/strips
BLENDER_VERSION = bpy.app.version
USE_SLOTTED_ACTIONS = BLENDER_VERSION >= (4, 4, 0)


def _get_channelbag(action, animation_data=None):
    """Get the channelbag from a slotted action (Blender 4.4+).
    
    Args:
        action: The bpy.types.Action object
        animation_data: Optional animation_data for getting the correct slot
    
    Returns:
        The channelbag object, or None if not found
    """
    if not action:
        return None
    
    try:
        # Get slot from animation_data or fallback to first slot
        slot = None
        if animation_data and hasattr(animation_data, 'action_slot'):
            slot = animation_data.action_slot
        if not slot and hasattr(action, 'slots') and len(action.slots) > 0:
            slot = action.slots[0]
        
        if not slot:
            return None
        
        # Navigate to channelbag through layers and strips
        if hasattr(action, 'layers') and len(action.layers) > 0:
            layer = action.layers[0]
            if hasattr(layer, 'strips') and len(layer.strips) > 0:
                strip = layer.strips[0]
                if hasattr(strip, 'channelbag'):
                    return strip.channelbag(slot)
        return None
    except (AttributeError, TypeError, IndexError):
        return None


def get_fcurves_from_action(action, animation_data=None):
    """Get fcurves from an action, handling Blender 4.4+ API changes.
    
    In Blender 4.4+, actions use slots, layers, and strips instead of direct fcurves.
    This helper provides backward compatibility.
    
    Args:
        action: The bpy.types.Action object
        animation_data: Optional animation_data for getting the correct slot (Blender 4.4+)
    
    Returns:
        An iterable of fcurves, or empty list if none found
    """
    if not action:
        return []
    
    if USE_SLOTTED_ACTIONS:
        channelbag = _get_channelbag(action, animation_data)
        if channelbag and hasattr(channelbag, 'fcurves'):
            return channelbag.fcurves
        return []
    else:
        return action.fcurves if hasattr(action, 'fcurves') else []


def remove_fcurve_from_action(action, fcurve, animation_data=None):
    """Remove an fcurve from an action, handling Blender 4.4+ API changes.
    
    Args:
        action: The bpy.types.Action object
        fcurve: The fcurve to remove
        animation_data: Optional animation_data for getting the correct slot (Blender 4.4+)
    """
    if not action or not fcurve:
        return
    
    if USE_SLOTTED_ACTIONS:
        channelbag = _get_channelbag(action, animation_data)
        if channelbag and hasattr(channelbag, 'fcurves'):
            try:
                channelbag.fcurves.remove(fcurve)
            except (AttributeError, TypeError) as e:
                print(f"Warning: Could not remove fcurve: {e}")
    else:
        if hasattr(action, 'fcurves'):
            action.fcurves.remove(fcurve)


def ensure_quaternion_mode(obj):
    """Ensure object uses quaternion rotation mode for proper interpolation.
    
    Quaternions avoid the "long way around" rotation issue that occurs with
    Euler angles when interpolating between keyframes.
    """
    if not obj:
        return
    if obj.rotation_mode != 'QUATERNION':
        # Convert current Euler to Quaternion before switching
        current_euler = obj.rotation_euler.copy()
        obj.rotation_mode = 'QUATERNION'
        obj.rotation_quaternion = current_euler.to_quaternion()
        
        # Clean up any old Euler keyframes that might interfere
        if obj.animation_data and obj.animation_data.action:
            action = obj.animation_data.action
            fcurves = get_fcurves_from_action(action, obj.animation_data)
            euler_fcurves = [fc for fc in fcurves if fc.data_path == "rotation_euler"]
            for fc in euler_fcurves:
                remove_fcurve_from_action(action, fc, obj.animation_data)


def _get_previous_quaternion_keyframe(obj, current_frame):
    """Get the quaternion value from the previous keyframe before current_frame."""
    if not obj.animation_data or not obj.animation_data.action:
        return None
    
    action = obj.animation_data.action
    
    # Find the W component fcurve for rotation_quaternion
    w_fcurve = None
    x_fcurve = None
    y_fcurve = None
    z_fcurve = None
    
    fcurves = get_fcurves_from_action(action, obj.animation_data)
    for fcurve in fcurves:
        if fcurve.data_path == "rotation_quaternion":
            if fcurve.array_index == 0:
                w_fcurve = fcurve
            elif fcurve.array_index == 1:
                x_fcurve = fcurve
            elif fcurve.array_index == 2:
                y_fcurve = fcurve
            elif fcurve.array_index == 3:
                z_fcurve = fcurve
    
    if not all([w_fcurve, x_fcurve, y_fcurve, z_fcurve]):
        return None
    
    # Find the keyframe just before current_frame
    prev_frame = None
    for kp in w_fcurve.keyframe_points:
        if kp.co.x < current_frame:
            if prev_frame is None or kp.co.x > prev_frame:
                prev_frame = kp.co.x
    
    if prev_frame is None:
        return None
    
    # Get quaternion values at that frame
    w = w_fcurve.evaluate(prev_frame)
    x = x_fcurve.evaluate(prev_frame)
    y = y_fcurve.evaluate(prev_frame)
    z = z_fcurve.evaluate(prev_frame)
    
    return Quaternion((w, x, y, z))


def _ensure_shortest_path_quaternion(obj, frame):
    """Ensure the current quaternion takes the shortest path from previous keyframe.
    
    Quaternions q and -q represent the same rotation, but interpolating between
    q1 and q2 vs q1 and -q2 can result in different paths. If dot(q1, q2) < 0,
    we should negate q2 to ensure shortest path interpolation.
    """
    prev_quat = _get_previous_quaternion_keyframe(obj, frame)
    if prev_quat is None:
        # First keyframe - nothing to compare against
        return
    
    current_quat = obj.rotation_quaternion.copy()
    
    # Calculate dot product
    dot = prev_quat.dot(current_quat)
    
    # If dot product is negative, quaternions are on opposite hemispheres
    # Negate the current quaternion to ensure shortest path
    if dot < 0:
        obj.rotation_quaternion = Quaternion((-current_quat.w, -current_quat.x, -current_quat.y, -current_quat.z))


def capture_unkeyed_edits(id_datablocks, frame, tolerance=1e-6):
    """Animated values the user has changed but not keyed yet, at *frame*.

    Moving the playhead re-evaluates animation, which overwrites any edit that
    has no keyframe behind it. Code that has to move the playhead before
    inserting keys must therefore carry those edits across the move, or it
    silently records the *old* value and the user's drag is lost.

    A value counts as edited when the datablock's live value differs from what
    its own F-curve evaluates to at *frame*. Values with no F-curve are left
    out: a frame change cannot touch them, so there is nothing to preserve.

    Works on any ID with ``animation_data`` - objects (``location``, ``scale``,
    ...) and lattice data (``points[i].co_deform``) alike. Pair with
    :func:`restore_unkeyed_edits`.
    """
    edits = []
    for id_data in id_datablocks:
        if id_data is None:
            continue
        ad = getattr(id_data, "animation_data", None)
        if not ad or not ad.action:
            continue
        for fcurve in get_fcurves_from_action(ad.action, ad):
            try:
                target = id_data.path_resolve(fcurve.data_path)
                live = (target[fcurve.array_index]
                        if hasattr(target, "__len__") else target)
                animated = fcurve.evaluate(frame)
            except (ValueError, TypeError, IndexError, AttributeError):
                continue
            if abs(live - animated) > tolerance:
                edits.append(
                    (id_data, fcurve.data_path, fcurve.array_index, live))
    return edits


def restore_unkeyed_edits(edits):
    """Write back the values captured by :func:`capture_unkeyed_edits`."""
    for id_data, data_path, index, value in edits:
        owner_path, _, attr = data_path.rpartition(".")
        try:
            owner = id_data.path_resolve(owner_path) if owner_path else id_data
            current = getattr(owner, attr)
            if hasattr(current, "__len__"):
                current[index] = value
            else:
                setattr(owner, attr, value)
        except (ValueError, TypeError, IndexError, AttributeError):
            continue


def keyframe_transforms(obj, frame, location=True, rotation=True, scale=True):
    """Insert keyframes for standard transforms using quaternion rotation.

    Uses quaternion rotation mode to ensure shortest-path interpolation
    between rotation keyframes.
    """
    if not obj:
        return
    
    # Ensure quaternion mode for proper shortest-path rotation interpolation
    if rotation:
        ensure_quaternion_mode(obj)
        # Ensure shortest path by checking quaternion hemisphere
        _ensure_shortest_path_quaternion(obj, frame)
        
    if location:
        obj.keyframe_insert(data_path="location", frame=frame)
    if rotation:
        obj.keyframe_insert(data_path="rotation_quaternion", frame=frame)
    if scale:
        obj.keyframe_insert(data_path="scale", frame=frame)

    # Adjust interpolation to BEZIER for smoother animation
    if obj.animation_data and obj.animation_data.action:
        fcurves = get_fcurves_from_action(obj.animation_data.action, obj.animation_data)
        for fcurve in fcurves:
            for kp in fcurve.keyframe_points:
                if abs(kp.co.x - frame) < 0.001:
                    kp.interpolation = 'BEZIER'


def delete_transform_keyframes(obj, frame, location=True, rotation=True, scale=True):
    """Delete keyframes for standard transforms at a specific frame."""
    if not obj or not obj.animation_data or not obj.animation_data.action:
        return

    data_paths = []
    if location:
        data_paths.append("location")
    if rotation:
        # Handle both rotation types for backwards compatibility
        data_paths.append("rotation_euler")
        data_paths.append("rotation_quaternion")
    if scale:
        data_paths.append("scale")
    
    for path in data_paths:
        try:
            obj.keyframe_delete(data_path=path, frame=frame)
        except:
            pass  # Keyframe might not exist


def delete_transform_keyframes_in_range(objects, start_frame, end_frame, step=1):
    """Safely delete keyframes in a frame range."""
    if start_frame >= end_frame or step <= 0:
        return
        
    for f in range(start_frame, end_frame, step):
        for obj in objects:
            delete_transform_keyframes(obj, f)


def color_key_sockets(obj):
    """The actual RGB and opacity inputs keyed by the Animation panel."""
    if obj.get("pb_hetero_group"):
        from ..core.hetero_groups import color_sockets
        return color_sockets(obj)
    from ..core.visual_style import POSE_ELEMENTS, find_style_node
    style = find_style_node(obj)
    if style is None:
        return []
    combine = style.id_data.nodes.get("Custom Combine Color")
    sockets = ([combine.inputs[c] for c in ("Red", "Green", "Blue")]
               if combine is not None else [])
    material = style.inputs.get("Material")
    mat = material.default_value if material else None
    if mat and mat.node_tree:
        shader = next((n for n in mat.node_tree.nodes if n.type == 'BSDF_PRINCIPLED'), None)
        if shader:
            sockets.append(shader.inputs["Alpha"])
    if POSE_ELEMENTS in style.id_data.nodes:
        sockets.append(style.id_data.nodes[POSE_ELEMENTS].inputs[0])
    return sockets


def color_curves(obj):
    """Yield (RGBA component index, F-curve, owning animation data)."""
    for index, socket in enumerate(color_key_sockets(obj)):
        ad = socket.id_data.animation_data
        if not ad or not ad.action:
            continue
        path = socket.path_from_id("default_value")
        for curve in get_fcurves_from_action(ad.action, ad):
            if curve.data_path == path:
                # Ligands colored by element use one RGBA vector socket.
                channel = curve.array_index if socket.type == 'RGBA' else index
                if socket.name == "Alpha":
                    channel = 3
                elif socket.name == "Factor":
                    channel = 4
                yield channel, curve, ad


def color_key_frames(obj):
    return {int(round(k.co.x)) for _, curve, _ in color_curves(obj)
            for k in curve.keyframe_points if k.type != 'GENERATED'}


def keyframe_color_properties(obj, frame):
    """Key the displayed colors with ordinary Blender interpolation."""
    from ..core.pose_color_animation import manual_key_changed
    sockets = color_key_sockets(obj)
    for socket in sockets:
        socket.keyframe_insert("default_value", frame=frame)
    manual_key_changed(obj, frame)
    return bool(sockets)


def remove_color_keyframes(obj, frame):
    """Remove a color key, including any support keys owned by that change."""
    from ..core.pose_color_animation import delete_change, manual_key_changed
    if delete_change(obj, frame):
        return True
    if not has_color_keyframe(obj, frame):
        return False
    for socket in color_key_sockets(obj):
        try:
            socket.keyframe_delete("default_value", frame=frame)
        except RuntimeError:
            pass
    manual_key_changed(obj, frame)
    return True


def has_color_keyframe(obj, frame):
    return frame in color_key_frames(obj)


def refresh_timeline():
    """Force refresh of Blender's timeline and UI."""
    bpy.context.view_layer.update()
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type in ['TIMELINE', 'DOPESHEET_EDITOR', 'GRAPH_EDITOR', 'VIEW_3D', 'PROPERTIES']:
                area.tag_redraw()
    
    current_frame = bpy.context.scene.frame_current
    bpy.context.scene.frame_set(current_frame)
