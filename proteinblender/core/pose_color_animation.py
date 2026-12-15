"""Compile pose color changes to sparse native keys, with no playback handler."""

import json

from . import pose_colors
from .visual_style import POSE_ELEMENTS, find_style_node
from ..utils.animation import remove_fcurve_from_action

# A member owns its timeline. Keep the actual values, so editing/deleting a
# library swatch later cannot silently change an already keyed animation.
_EVENTS = "pb_pose_color_events"
TIMING_FIELDS = ("color_transition", "color_unit", "color_frames", "color_seconds")


def transition_points(initial, changes):
    """Frame -> (value, outgoing interpolation) for ordered (frame, target, duration).

    An interrupted fade starts the next one at the color reached on that
    frame. A step holds until the event, even when sampled at subframes.
    A duration of None marks a hand-keyed value. It supplies the next
    starting color, while Blender keeps control of the key itself.
    """
    points = {}
    value = initial
    start = end = None
    manual = False
    for frame, target, duration in changes:
        if duration is None:
            if end is not None and frame <= end:
                del points[end]
            start = end = None
            value = target
            manual = True
            continue
        if end is not None and (frame < end or (frame == end and not duration)):
            del points[end]
            # A step needs a hold immediately before it to end the prior ramp.
            sample = frame if duration else max(start, frame - 1)
            u = (sample - start) / (end - start)
            value = tuple(a + (b - a) * u for a, b in zip(points[start][0], value))
            points[sample] = (value, 'CONSTANT')
        if duration:
            start, end = frame, frame + duration
            points[start] = (value, 'LINEAR')
            points[end] = (target, 'CONSTANT')
        else:
            if not points or manual:
                points[frame - 1] = (value, 'CONSTANT')
            points[frame] = (target, 'CONSTANT')
            start = end = None
        value = target
        manual = False
    return points


def _events(obj):
    return json.loads(obj.get(_EVENTS, "{}"))


def _points(events, channel, keys):
    if not events:
        return {}
    # The fifth channel is the remaining weight of the original elements.
    changes = [(f, (0 if channel == 4 else e["to"][channel],), e["duration"])
               for f, e in events.items()]
    first = min(changes)[0]
    # Ordinary color keys can interrupt a ramp or supply the starting value
    # of the next one. Preserve their exact position and interpolation.
    changes.extend((k.co.x, (k.co.y,), None) for k in keys if k.co.x not in events)
    initial = 1 if channel == 4 else events[first]["from"][channel]
    return transition_points((initial,), sorted(changes))


def _rewrite(obj, old, events, manual_frame=None):
    """Replace only our key points. Leave unrelated socket animation intact."""
    from ..utils.animation import color_curves
    old = {int(f): e for f, e in old.items()}
    events = {int(f): e for f, e in events.items()}
    helpers = {tick for f, e in old.items() for tick in (f - 1, f + e["duration"])}
    for channel, curve, ad in list(color_curves(obj)):
        keys = curve.keyframe_points
        for i in reversed(range(len(keys))):
            key = keys[i]
            f = key.co.x
            if f == manual_frame:
                if f in old or key.type == 'GENERATED':
                    key.type = 'KEYFRAME'
                    key.interpolation = 'BEZIER'
            elif f in old or (f in helpers and key.type == 'GENERATED'):
                keys.remove(key, fast=True)
        existing = {k.co.x for k in keys}
        for frame, (value, interpolation) in _points(events, channel, keys).items():
            user_key = frame in events
            if frame in existing and not user_key:
                continue
            key = keys.insert(frame, value[0], options={'FAST'})
            key.type = 'KEYFRAME' if user_key else 'GENERATED'
            key.interpolation = interpolation
        if keys:
            curve.update()
        else:
            # Each node tree has its own slot in the action.
            remove_fcurve_from_action(ad.action, curve, ad)
    if events:
        obj[_EVENTS] = json.dumps(events, separators=(",", ":"))
    elif _EVENTS in obj:
        del obj[_EVENTS]


def manual_key_changed(obj, frame):
    """Reconcile a new, replaced or removed ordinary key with nearby fades."""
    if _EVENTS in obj:
        old = _events(obj)
        remaining = {f: e for f, e in old.items() if f != str(frame)}
        _rewrite(obj, old, remaining, manual_frame=frame)


def delete_change(obj, frame):
    """Remove a pose-color event and its generated endpoint / lead-in."""
    from ..utils.animation import color_key_frames
    if _EVENTS not in obj:
        return False
    old = _events(obj)
    if str(frame) not in old:
        return False
    remaining = dict(old)
    removed = remaining.pop(str(frame))
    if remaining and frame < min(map(int, remaining)):
        remaining[str(min(map(int, remaining)))] = dict(
            remaining[str(min(map(int, remaining)))], **{"from": removed["from"]})
    _rewrite(obj, old, remaining)
    if not remaining and not color_key_frames(obj):
        style = find_style_node(obj)
        elements = style.id_data.nodes.get(POSE_ELEMENTS) if style else None
        if elements:
            nodes = style.id_data.nodes
            previous = json.loads(elements["pb_previous"])
            delta = elements["pb_delta"]
            pose_colors.restore_appearance(obj, previous)
            nodes.remove(nodes[POSE_ELEMENTS])
            nodes.remove(nodes[delta])
        else:
            pose_colors.apply_color(obj, removed["from"])
    return True


def _prepare_inputs(obj):
    """Keep each atom's original color before a domain first switches to RGB.

    The animated swatch supplies the base RGB. Add the difference between
    each atom and the original carbon swatch, fading that difference to
    zero. This is linear even across interruptions, and the regular color
    picker can still read and key the displayed swatch.
    """
    previous = pose_colors.snapshot_appearance(obj)
    source, output = previous.get("source", ("", ""))
    if source == POSE_ELEMENTS:
        return previous["color"]
    pose_colors.apply_color(obj, previous["color"])
    if not source.startswith("Color Common"):
        return previous["color"]
    tree = find_style_node(obj).id_data
    nodes = tree.nodes
    delta = nodes.new("ShaderNodeVectorMath").name
    nodes.new("ShaderNodeMix").name = POSE_ELEMENTS
    mix = nodes[POSE_ELEMENTS]
    mix["pb_previous"] = json.dumps(previous)
    mix["pb_delta"] = delta
    mix.data_type = 'RGBA'
    mix.blend_type = 'ADD'
    mix.inputs[0].default_value = 1.0
    x, y = nodes["Set Color"].location
    mix.location = (x - 200, y - 350)
    nodes[delta].location = (x - 420, y - 350)
    nodes[delta].operation = 'SUBTRACT'
    nodes[delta].inputs[1].default_value = previous["color"][:3]
    tree.links.new(nodes[source].outputs[output], nodes[delta].inputs[0])
    tree.links.new(nodes["Custom Combine Color"].outputs["Color"], mix.inputs[6])
    tree.links.new(nodes[delta].outputs[0], mix.inputs[7])
    tree.links.new(mix.outputs[2], nodes["Set Color"].inputs["Color"])
    return previous["color"]


def _key_member(obj, frame, target, duration):
    from ..utils.animation import color_key_sockets
    old = _events(obj)
    # Prepare the same color inputs as the outliner. In particular, give
    # this domain its own material before inserting any opacity keys.
    before = _prepare_inputs(obj)
    for socket in color_key_sockets(obj):
        socket.keyframe_insert("default_value", frame=frame)
    event = {"from": old.get(str(frame), {}).get("from", before),
             "to": target, "duration": duration}
    _rewrite(obj, old, {**old, str(frame): event})
    if not duration:
        pose_colors.apply_color(obj, target)


def keyed_colors(objects, frame):
    """Original targets for re-editing an event after a library change."""
    return {obj: tuple(event["to"]) for obj in objects
            if (event := _events(obj).get(str(frame)))}


def key_colors(context, colors, frame, settings):
    from .outliner_colors import sync_outliner_colors
    duration = pose_colors.duration_frames(context.scene, settings)
    for obj, rgba in colors.items():
        _key_member(obj, frame, rgba, duration)
    sync_outliner_colors(context)


def key_pose_color(context, pose, uid, frame, settings):
    from ..operators.keyframe_operators import (
        get_keyframe_metadata, check_existing_keyframes, store_keyframe_metadata)
    from ..panels.pose_library_panel import _puppet_controller
    scene = context.scene
    targets = list(pose_colors.targets(scene, pose, uid))
    if not targets:
        raise ValueError(f"'{pose.name}' has no matching members to color")
    key_colors(context, {obj: rgba for _, obj, rgba in targets}, frame, settings)
    # The card's shortcut preserves all existing transform checkboxes.
    # Create Keyframe saves these itself after processing the entire row.
    by_puppet = {}
    for t, obj, _ in targets:
        by_puppet.setdefault(t.puppet_id, []).append(obj)
    for pid, objects in by_puppet.items():
        ctrl = _puppet_controller(scene, pid)
        if ctrl is None:
            continue
        data = get_keyframe_metadata(ctrl, frame) or check_existing_keyframes(ctrl, objects, frame)
        data.update(use_puppet=True, color=True, color_pose_uid=pose.uid, color_uid=uid)
        data.update((k, getattr(settings, k)) for k in TIMING_FIELDS)
        store_keyframe_metadata(ctrl, frame, data)
