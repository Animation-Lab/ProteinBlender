"""Labeled pose colors, animated independently of conformation and motion."""
from contextlib import contextmanager

import bpy
import pytest

import helpers as H

pytestmark = pytest.mark.integration

BLUE = (0.0, 0.0, 1.0, 1.0)
RED = (1.0, 0.0, 0.0, 1.0)
GREEN = (0.0, 1.0, 0.0, 1.0)
PURPLE = (0.5, 0.0, 0.5, 1.0)


@pytest.fixture
def puppet(scene, monkeypatch):
    return _make_puppet(scene, monkeypatch, "cartoon", BLUE)


def _make_puppet(scene, monkeypatch, style, initial=None):
    from proteinblender.panels import pose_library_panel
    monkeypatch.setattr(pose_library_panel, "capture_pose_preview", lambda *args: False)
    mid = H.import_local("1ubq.pdb", "1ubq", style=style)
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    chain = next(it for it in scene.outliner_items if it.item_type == "CHAIN" and it.parent_id == mid)
    obj = bpy.data.objects[chain.object_name]
    if initial is not None:
        chain.row_color = initial
    for it in scene.outliner_items:
        it.is_selected = it.item_id == chain.item_id
    assert bpy.ops.proteinblender.create_puppet(puppet_name="Protein") == {"FINISHED"}
    row = next(it for it in scene.outliner_items if it.item_type == "PUPPET" and it.name == "Protein")
    pid, ctrl = row.item_id, bpy.data.objects[row.controller_object_name]
    assert bpy.ops.proteinblender.create_pose(pose_name="Open", puppet_ids=pid) == {"FINISHED"}
    assert len(scene.pose_library) == 1
    if initial is not None:
        transform = next(t for t in scene.pose_library[0].transforms if not t.is_controller)
        assert tuple(transform.color) == pytest.approx(initial)
    return pid, obj, ctrl


def _set_color(scene, obj, color):
    row = next(it for it in scene.outliner_items if it.object_name == obj.name and it.item_type == "CHAIN")
    row.row_color = color


def _read_color(obj):
    """Read the connected inputs, independent of the pose color helpers."""
    nodes = obj.modifiers["DomainNodes"].node_group.nodes
    source = nodes["Set Color"].inputs["Color"].links[0].from_node
    if source.name.startswith("Color Common"):
        return tuple(source.inputs["Carbon"].default_value)
    rgb = tuple(source.inputs[ch].default_value for ch in ("Red", "Green", "Blue"))
    style = next(n for n in nodes if n.type == "GROUP" and n.node_tree and "Style " in n.node_tree.name)
    mat = style.inputs["Material"].default_value
    shader = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    return (*rgb, shader.inputs["Alpha"].default_value)


def _save_red(scene, obj):
    _set_color(scene, obj, RED)
    assert bpy.ops.proteinblender.save_pose_color(pose_index=0, label="Active") == {"FINISHED"}
    pose = scene.pose_library[0]
    uid = pose.color_variants[0].uid
    assert uid and pose.color_uid == uid
    assert pose.color_variants[0].name == "Active"
    assert _read_color(obj) == pytest.approx(RED)
    return uid


def test_palette_does_not_recapture_pose(scene, puppet):
    pid, obj, ctrl = puppet
    pose = scene.pose_library[0]
    original = [(t.slot_id, tuple(t.location), tuple(t.color)) for t in pose.transforms]
    ctrl.location.x += 2
    obj.location.y += 1
    bpy.context.view_layer.update()
    moved = tuple(ctrl.location), tuple(obj.location)
    uid = _save_red(scene, obj)
    assert len(scene.pose_library) == 1
    assert [(t.slot_id, tuple(t.location), tuple(t.color)) for t in pose.transforms] == original
    assert bpy.ops.proteinblender.save_pose_color(pose_index=0, label=" active ") == {"CANCELLED"}
    assert bpy.ops.proteinblender.save_pose_color(pose_index=0, label=" ") == {"CANCELLED"}
    assert len(pose.color_variants) == 1
    _set_color(scene, obj, GREEN)
    obj.select_set(False)
    assert bpy.ops.proteinblender.apply_pose(pose_index=0, colors_only=True) == {"FINISHED"}
    assert _read_color(obj) == pytest.approx(RED)
    assert not obj.select_get()
    assert (tuple(ctrl.location), tuple(obj.location)) == moved
    pose.color_choice = "KEEP"
    assert bpy.ops.proteinblender.apply_pose(pose_index=0) == {"FINISHED"}
    assert _read_color(obj) == pytest.approx(RED)
    pose.color_choice = "CAPTURED"
    assert bpy.ops.proteinblender.apply_pose(pose_index=0) == {"FINISHED"}
    assert _read_color(obj) == pytest.approx(BLUE)
    assert bpy.ops.proteinblender.capture_pose(pose_index=0) == {"FINISHED"}
    assert pose.color_variants[0].uid == uid
    assert bpy.ops.proteinblender.apply_pose(pose_index=0, color_uid=uid) == {"FINISHED"}
    assert _read_color(obj) == pytest.approx(RED)
    assert bpy.ops.proteinblender.delete_pose_color(pose_index=0, color_uid=uid) == {"FINISHED"}
    assert not pose.color_variants and pose.color_uid == "CAPTURED"


def test_choice_dot_matches_color_picker(scene, puppet):
    """Node sockets take display values. Swatches store linear colors."""
    from types import SimpleNamespace
    from proteinblender.core import pose_colors
    _, obj, _ = puppet
    pose = scene.pose_library[0]
    _set_color(scene, obj, (1, 0.12, 0.05, 1))
    assert bpy.ops.proteinblender.save_pose_color(pose_index=0, label="Active") == {"FINISHED"}
    dots = []
    row = SimpleNamespace(template_node_socket=lambda color: dots.append(color),
                          prop=lambda *args, **kwargs: None)
    pose_colors.draw_choice(row, pose, pose)
    assert dots[0] == pytest.approx((1, 0.3811, 0.2478, 1), abs=0.001)
    assert tuple(pose.color_variants[0].members[0].color) == pytest.approx((1, 0.12, 0.05, 1))


def test_color_only_keys_hold_fade_and_delete(scene, puppet):
    from proteinblender.operators.keyframe_operators import get_keyframe_frames
    pid, obj, ctrl = puppet
    uid = _save_red(scene, obj)
    _set_color(scene, obj, BLUE)
    scene.frame_set(12)
    assert bpy.ops.proteinblender.keyframe_pose_color(
        pose_index=0, color_uid=uid, color_transition="GRADUAL", color_frames=8) == {"FINISHED"}
    for frame, color in [(20, RED), (12, BLUE), (16, PURPLE), (3, BLUE), (27, RED)]:
        scene.frame_set(frame)
        assert _read_color(obj) == pytest.approx(color)
    assert bpy.ops.proteinblender.keyframe_pose_color(
        pose_index=0, color_uid="CAPTURED", color_transition="INSTANT") == {"FINISHED"}
    for frame, color in [(27, BLUE), (26, RED), (23, RED), (16, PURPLE), (29, BLUE)]:
        scene.frame_set(frame)
        assert _read_color(obj) == pytest.approx(color)
    assert get_keyframe_frames(bpy.context) == [12, 27]
    assert not obj.animation_data and not ctrl.animation_data
    assert bpy.ops.proteinblender.delete_keyframe(frame=27) == {"FINISHED"}
    scene.frame_set(30)
    assert _read_color(obj) == pytest.approx(RED)
    assert bpy.ops.proteinblender.delete_keyframe(frame=12) == {"FINISHED"}
    assert get_keyframe_frames(bpy.context) == []


def _color_only(pid, ctrl):
    return dict(name="Protein", puppet_id=pid, puppet_name="Protein", controller_object_name=ctrl.name,
                item_kind="PUPPET", brownian_enabled=False,
                use_puppet=True, keyframe_pose=False, keyframe_location=False,
                keyframe_rotation=False, keyframe_scale=False, keyframe_color=True)


def test_edit_and_interrupt_fades(scene, puppet):
    """A switch exactly at the end of a fade must not replace the incoming ramp."""
    from proteinblender.operators.keyframe_operators import get_keyframe_frames
    pid, obj, ctrl = puppet
    uid = _save_red(scene, obj)
    _set_color(scene, obj, BLUE)
    key = bpy.ops.proteinblender.keyframe_pose_color
    scene.frame_set(4)
    assert key(pose_index=0, color_uid=uid, color_transition='GRADUAL', color_frames=8) == {'FINISHED'}
    scene.frame_set(12)
    assert key(pose_index=0, color_uid="CAPTURED", color_transition='INSTANT') == {'FINISHED'}
    for f, color in [(8, PURPLE), (11, (0.875, 0, 0.125, 1)), (12, BLUE)]:
        scene.frame_set(f)
        assert _read_color(obj) == pytest.approx(color)
    assert bpy.ops.proteinblender.delete_keyframe(frame=12) == {'FINISHED'}
    scene.frame_set(8)
    assert key(pose_index=0, color_uid="CAPTURED", color_transition='GRADUAL', color_frames=6) == {'FINISHED'}
    for f, color in [(8, PURPLE), (11, (0.25, 0, 0.75, 1)), (14, BLUE)]:
        scene.frame_set(f)
        assert _read_color(obj) == pytest.approx(color)
    assert get_keyframe_frames(bpy.context) == [4, 8]
    assert bpy.ops.proteinblender.delete_keyframe(frame=8) == {'FINISHED'}
    scene.frame_set(12)
    assert _read_color(obj) == pytest.approx(RED)


def test_pose_colors_around_ordinary_color_key(scene, puppet):
    """Manual swatches remain authoritative when adding/editing timed changes."""
    pid, obj, ctrl = puppet
    uid = _save_red(scene, obj)
    _set_color(scene, obj, BLUE)
    key = bpy.ops.proteinblender.keyframe_pose_color
    scene.frame_set(4)
    assert key(pose_index=0, color_uid=uid, color_transition='INSTANT') == {'FINISHED'}
    scene.frame_set(10)
    _set_color(scene, obj, GREEN)
    assert bpy.ops.proteinblender.create_keyframe(
        frame_number=10, puppet_items=[_color_only(pid, ctrl)]) == {'FINISHED'}
    scene.frame_set(14)
    assert _read_color(obj) == pytest.approx(GREEN)
    assert key(pose_index=0, color_uid="CAPTURED", color_transition='GRADUAL', color_frames=6) == {'FINISHED'}
    for f, color in [(4, RED), (10, GREEN), (14, GREEN), (17, (0, 0.5, 0.5, 1)), (20, BLUE)]:
        scene.frame_set(f)
        assert _read_color(obj) == pytest.approx(color)
    # Overwrite the named event with the current color in Create/Edit Keyframe.
    scene.frame_set(14)
    _set_color(scene, obj, RED)
    assert bpy.ops.proteinblender.create_keyframe(
        frame_number=14, puppet_items=[_color_only(pid, ctrl)]) == {'FINISHED'}
    scene.frame_set(23)
    assert _read_color(obj) == pytest.approx(RED)


def test_keyed_colors_remain_editable_after_removing_the_label(scene, puppet):
    from proteinblender.operators import keyframe_operators as keys
    from proteinblender.core import pose_color_animation
    pid, obj, ctrl = puppet
    uid = _save_red(scene, obj)
    _set_color(scene, obj, BLUE)
    scene.frame_set(4)
    assert bpy.ops.proteinblender.keyframe_pose_color(
        pose_index=0, color_transition='GRADUAL', color_frames=8) == {'FINISHED'}
    assert bpy.ops.proteinblender.delete_pose_color(pose_index=0, color_uid=uid) == {'FINISHED'}
    bpy.types.Scene.pb_test_color = bpy.props.PointerProperty(type=keys.PBPoseColorKeyframeRow)
    try:
        row = scene.pb_test_color
        row.name = pid
        metadata = keys.get_keyframe_metadata(ctrl, 4)
        keys._restore_color_choice(bpy.context, row, [obj], 4, metadata)
        assert row.color_choice == 'KEYED'
        assert row.color_transition == 'GRADUAL' and row.color_frames == 8
        row.color_frames = 4
        colors = pose_color_animation.keyed_colors([obj], 4)
        pose_color_animation.key_colors(bpy.context, colors, 4, row)
        for frame, expected in [(4, BLUE), (6, PURPLE), (8, RED)]:
            scene.frame_set(frame)
            assert _read_color(obj) == pytest.approx(expected)
    finally:
        del bpy.types.Scene.pb_test_color


def test_create_keyframe_can_pick_pose_color_in_seconds(scene, puppet):
    pid, obj, ctrl = puppet
    uid = _save_red(scene, obj)
    _set_color(scene, obj, BLUE)
    settings = _color_only(pid, ctrl)
    colors = dict(name=pid, color_choice=scene.pose_library[0].uid + "/" + uid,
                  color_transition="GRADUAL", color_unit="SECONDS", color_seconds=0.5, color_frames=10)
    fps, base = scene.render.fps, scene.render.fps_base
    try:
        scene.render.fps = 48
        scene.render.fps_base = 2
        assert bpy.ops.proteinblender.create_keyframe(
            frame_number=7, puppet_items=[settings], pose_color_items=[colors]) == {"FINISHED"}
        for frame, color in [(7, BLUE), (13, PURPLE), (19, RED)]:
            scene.frame_set(frame)
            assert _read_color(obj) == pytest.approx(color)
    finally:
        scene.render.fps, scene.render.fps_base = fps, base


def _brain(scene, pid):
    for it in scene.outliner_items:
        it.is_selected = it.item_id == pid
    assert bpy.ops.pb_sim.create_simulation(example="SCENE") == {"FINISHED"}
    sim = scene.pb_agent_sim
    cast = next(c for c in sim.cast if c.puppet_id == pid)
    cast.count = 2
    cast.mobility = 0
    cast.tumbling = 0
    sim.frames = 24
    sim.frame_start = 8
    sim.skip_idle_wait = False
    tree = bpy.data.node_groups.new("Color test", "PBBrainTree")
    cast.brain = tree
    for kind, name in [("Pose", "Free"), ("Wait", "Delay"), ("Pose", "Bound")]:
        tree.nodes.new("PBNode" + kind).name = name
    free, delay, bound = [tree.nodes[n] for n in ("Free", "Delay", "Bound")]
    for n in (free, bound):
        n.pose_uid = scene.pose_library[0].uid
    free.start_here = True
    delay.wait_mode = "FIXED"
    delay.wait_frames = 5
    tree.links.new(free.outputs["Next"], delay.inputs["In"])
    tree.links.new(delay.outputs["Then"], bound.inputs["In"])
    return sim, free, bound


def test_brain_color_choice_and_test_on_puppet(scene, puppet):
    pid, obj, ctrl = puppet
    uid = _save_red(scene, obj)
    sim, free, bound = _brain(scene, pid)
    free.color_choice = "CAPTURED"
    bound.color_choice = uid
    assert bound.color_uid == uid
    assert bpy.ops.proteinblender.save_pose_color(
        pose_index=0, color_uid=uid, label="Bound") == {"FINISHED"}
    assert bound.color_choice == uid
    assert bpy.ops.proteinblender.delete_pose_color(pose_index=0, color_uid=uid) == {"CANCELLED"}
    _set_color(scene, obj, GREEN)
    for action, color in [("START", BLUE), ("NEXT", BLUE), ("NEXT", RED), ("STOP", GREEN)]:
        assert bpy.ops.pb_sim.test_on_puppet(action=action, cast_uid=sim.cast[0].uid) == {"FINISHED"}
        assert _read_color(obj) == pytest.approx(color)


def test_add_from_node_and_distinguish_back_to_choices(scene, puppet):
    from proteinblender.agent_sim import brain_tree
    pid, obj, ctrl = puppet
    sim, free, bound = _brain(scene, pid)
    tree = free.id_data
    for node, label, rgba in [(free, "Inactive", BLUE), (bound, "Active", RED)]:
        _set_color(scene, obj, rgba)
        assert bpy.ops.proteinblender.save_pose_color(
            pose_index=0, label=label, tree_name=tree.name, node_id=node.node_id) == {"FINISHED"}
        assert node.color_uid == scene.pose_library[0].color_variants[-1].uid
    assert scene.pose_library[0].color_uid == "CAPTURED"
    assert len(scene.pose_library) == 1
    back = tree.nodes.new("PBNodeBackTo")
    assert {label for _, label, *_ in brain_tree._target_items(back, bpy.context)[1:]} == {
        "Open · Inactive", "Open · Active"}
    back.target_node_id = tree.nodes["Free"].node_id
    assert back.draw_label() == "Back To Open · Inactive"
    # Blender holds borrowed string pointers between the item callback
    # and the getter. Retain the original label objects through that read.
    items = brain_tree._target_items(back, bpy.context)
    assert back.target_choice == back.target_node_id
    current = brain_tree._ENUM_CACHE[("target", tree.name, back.name)]
    assert all(old[1] is now[1] for old, now in zip(items, current))
    scene.pose_library[0].color_variants[0].name = "Resting"
    updated = brain_tree._target_items(back, bpy.context)
    assert next(i[1] for i in updated if i[0] == back.target_node_id) == "Open · Resting"


def test_preview_restores_even_a_partner_outside_the_cast(scene, puppet):
    pid, obj, ctrl = puppet
    mid = H.import_local("1ubq.pdb", "partner", style="cartoon")
    partner = next(it for it in scene.outliner_items if it.item_type == "CHAIN" and it.parent_id == mid)
    second = bpy.data.objects[partner.object_name]
    partner.row_color = BLUE
    for it in scene.outliner_items:
        it.is_selected = it.item_id == partner.item_id
    assert bpy.ops.proteinblender.create_puppet(puppet_name="Second") == {"FINISHED"}
    pid2 = next(it.item_id for it in scene.outliner_items if it.item_type == "PUPPET" and it.name == "Second")
    assert bpy.ops.proteinblender.create_pose(pose_name="Pair", puppet_ids=f"{pid},{pid2}") == {"FINISHED"}
    sim, free, bound = _brain(scene, pid)
    uid = next(c.uid for c in sim.cast if c.puppet_id == pid2)
    assert bpy.ops.pb_sim.remove_cast(cast_uid=uid) == {"FINISHED"}
    assert len(sim.cast) == 1
    free.pose_uid = scene.pose_library[1].uid
    free.color_choice = "CAPTURED"
    _set_color(scene, second, GREEN)
    assert bpy.ops.pb_sim.test_on_puppet(action='START', cast_uid=sim.cast[0].uid) == {'FINISHED'}
    assert _read_color(second) == pytest.approx(BLUE)
    assert bpy.ops.pb_sim.test_on_puppet(action='STOP', cast_uid=sim.cast[0].uid) == {'FINISHED'}
    assert _read_color(second) == pytest.approx(GREEN)


def test_bake_same_pose_different_colors(scene, puppet):
    from proteinblender.agent_sim import bake
    pid, obj, ctrl = puppet
    uid = _save_red(scene, obj)
    _set_color(scene, obj, GREEN)
    sim, free, bound = _brain(scene, pid)
    free.color_choice = "CAPTURED"
    bound.color_choice = uid
    bound.color_transition = "GRADUAL"
    bound.color_frames = 6
    bound.blend_frames = 0
    result = bake.simulate(bpy.context)
    assert len(scene.pose_library) == 1
    assert (result.pose_index == 0).all()
    copies = [o for o in sim.output_collection.all_objects if o.type == "MESH"]
    assert len(copies) == 2 and copies[0].data == copies[1].data
    assert _read_color(obj) == pytest.approx(GREEN)
    for frame, color in [(8, BLUE), (13, BLUE), (16, PURPLE), (19, RED), (30, RED), (12, BLUE)]:
        scene.frame_set(frame)
        for copy in copies:
            assert tuple(copy.color) == pytest.approx(color)
    sig = bake.compute_signature(scene)
    assert sig == sim.signature and sig != "__ERROR__"
    bound.color_frames = 7
    assert bake.compute_signature(scene) != sig
    bound.color_frames = 6
    scene.pose_library[0].color_variants[0].members[0].color = GREEN
    assert bake.compute_signature(scene) != sig


def test_independent_copies_hold_until_their_own_event(scene, puppet):
    from proteinblender.agent_sim import bake
    pid, obj, ctrl = puppet
    uid = _save_red(scene, obj)
    _set_color(scene, obj, GREEN)
    sim, free, bound = _brain(scene, pid)
    assert free.color_choice == "KEEP" and bound.color_choice == "KEEP"
    sim.cast[0].count, sim.seed, sim.frames = 4, 7, 50
    free.id_data.nodes["Delay"].wait_mode = "HALF_LIFE"
    free.color_choice = "CAPTURED"
    bound.color_choice = uid
    result = bake.simulate(bpy.context)
    copies = {o.parent["pb_sim_instance_idx"]: o for o in sim.output_collection.all_objects if o.type == "MESH"}
    assert len(copies) == 4
    assert len({obj.material_slots[0].material for obj in copies.values()}) == 1
    first = {event.agent: event.frame + sim.frame_start for event in result.events
             if event.kind == "POSE" and event.node_id == bound.node_id}
    assert len(set(first.values())) > 1
    for event_frame in set(first.values()):
        for f, fraction in [(event_frame - 1, 0.9), (event_frame, 0)]:
            scene.frame_set(f, subframe=fraction)
            for i, copy in copies.items():
                expected = RED if i in first and f >= first[i] else BLUE
                assert tuple(copy.color) == pytest.approx(expected)
    assert _read_color(obj) == pytest.approx(GREEN)


@pytest.mark.visual
def test_ligand_carbon_colors_on_keys_and_copies(scene, monkeypatch, tmp_path):
    from proteinblender.core import hetero_groups
    from proteinblender.panels import pose_library_panel
    from proteinblender.agent_sim import bake
    monkeypatch.setattr(pose_library_panel, "capture_pose_preview", lambda *args: False)
    H.import_local("4hhb.pdb", "4hhb")
    heme = next(it for it in scene.outliner_items if it.name == "ligand: HEM A 142")
    obj = bpy.data.objects[heme.object_name]
    heme.row_color = BLUE
    for it in scene.outliner_items:
        it.is_selected = it.item_id == heme.item_id
    assert bpy.ops.proteinblender.create_puppet(puppet_name="Ligand") == {"FINISHED"}
    pid = next(it.item_id for it in scene.outliner_items if it.item_type == "PUPPET" and it.name == "Ligand")
    assert bpy.ops.proteinblender.create_pose(pose_name="Substrate", puppet_ids=pid) == {"FINISHED"}
    heme = next(it for it in scene.outliner_items if it.name == "ligand: HEM A 142")
    heme.row_color = RED
    assert bpy.ops.proteinblender.save_pose_color(pose_index=0, label="Active") == {"FINISHED"}
    pose = scene.pose_library[0]
    assert tuple(pose.color_variants[0].members[0].color) == pytest.approx(RED)
    assert hetero_groups.by_element(obj)
    heme.row_color = BLUE
    scene.frame_set(3)
    assert bpy.ops.proteinblender.keyframe_pose_color(
        pose_index=0, color_transition="GRADUAL", color_frames=6) == {'FINISHED'}
    for f, rgba in [(9, RED), (6, PURPLE), (3, BLUE)]:
        scene.frame_set(f)
        assert hetero_groups.by_element(obj)
        assert tuple(hetero_groups.color_sockets(obj)[0].default_value) == pytest.approx(rgba)
    # The ligand is listed both by itself and as a puppet member. Deleting
    # an unrelated transform on the helper frame must leave the ramp intact.
    ctrl = next(it.controller_object_name for it in scene.outliner_items if it.item_id == pid)
    bpy.data.objects[ctrl].keyframe_insert("location", frame=9)
    assert bpy.ops.proteinblender.delete_keyframe(frame=9) == {'FINISHED'}
    scene.frame_set(9)
    assert tuple(hetero_groups.color_sockets(obj)[0].default_value) == pytest.approx(RED)
    scene.frame_set(3)
    sim, free, bound = _brain(scene, pid)
    free.color_choice = "CAPTURED"
    bound.color_choice = pose.color_uid
    sim.cast[0].count = 1
    bake.simulate(bpy.context)
    copies = [o for o in sim.output_collection.all_objects if o.data]
    assert copies
    for f, rgba in [(13, RED), (12, BLUE)]:
        scene.frame_set(f)
        assert all(tuple(o.color) == pytest.approx(rgba) for o in copies)
        assert all('atomic_number' in o.data.attributes for o in copies)
    with _camera(scene, tmp_path, copies[0], 0.26) as sample:
        red, blue = sample(13), sample(12)
        assert red[:, 0].mean() > red[:, 2].mean() * 2
        assert blue[:, 2].mean() > blue[:, 0].mean() * 2
        # Non-carbon oxygens stay red and nitrogens stay blue.
        assert (blue[:, 0] > blue[:, 2] * 1.5).sum() > 10
        assert (red[:, 2] > red[:, 0] * 1.5).sum() > 10


@pytest.mark.visual
def test_keep_existing_elements_until_first_color(scene, monkeypatch, tmp_path):
    """Test on Puppet and a delayed fade from unmodified Spheres."""
    pid, obj, ctrl = _make_puppet(scene, monkeypatch, "spheres")
    nodes = obj.modifiers["DomainNodes"].node_group.nodes
    assert nodes["Set Color"].inputs["Color"].links[0].from_node.name.startswith("Color Common")
    pose = scene.pose_library[0]
    slot = next(t.slot_id for t in pose.transforms if t.has_color)
    assert bpy.ops.proteinblender.save_pose_color(pose_index=0, label="Active", members=[
        dict(name="Protein", slot_id=slot, color=GREEN, enabled=True)]) == {"FINISHED"}
    sim, free, bound = _brain(scene, pid)
    sim.cast[0].count = 1
    bound.color_choice = pose.color_uid
    bound.color_transition = "GRADUAL"
    bound.color_frames = 6
    for action in ['START', 'NEXT', 'NEXT']:
        assert bpy.ops.pb_sim.test_on_puppet(action=action, cast_uid=sim.cast[0].uid) == {'FINISHED'}
    assert _read_color(obj) == pytest.approx(GREEN)
    assert bpy.ops.pb_sim.test_on_puppet(action='STOP', cast_uid=sim.cast[0].uid) == {'FINISHED'}
    assert nodes["Set Color"].inputs["Color"].links[0].from_node.name.startswith("Color Common")
    assert "Custom Combine Color" not in nodes
    assert bpy.ops.pb_sim.simulate() == {"FINISHED"}
    copy = next(o for o in sim.output_collection.all_objects if o.data)
    with _camera(scene, tmp_path, copy) as sample:
        end, start, mid = (sample(f).mean(axis=0) for f in (19, 12, 16))
        assert min(start) > 0.03, start
        assert end[1] > max(end[0], end[2]) * 3, end
        assert start[0] > mid[0] > end[0] and start[1] < mid[1] < end[1], (start, mid, end)


def test_preview_restores_opacity_on_original_material(scene, monkeypatch):
    pid, obj, _ = _make_puppet(scene, monkeypatch, "spheres")
    nodes = obj.modifiers["DomainNodes"].node_group.nodes
    style = next(n for n in nodes if n.type == "GROUP" and n.node_tree and "Style " in n.node_tree.name)
    mat = style.inputs["Material"].default_value.copy()
    mat.use_fake_user = False
    style.inputs["Material"].default_value = mat
    assert mat.users == 1
    shader = next(n for n in mat.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
    assert shader.inputs["Alpha"].default_value == 1.0
    pose = scene.pose_library[0]
    slot = next(t.slot_id for t in pose.transforms if t.has_color)
    assert bpy.ops.proteinblender.save_pose_color(pose_index=0, label="Faint", members=[
        dict(name="Protein", slot_id=slot, color=(1, 0, 0, 0.25), enabled=True)]) == {"FINISHED"}
    sim, free, bound = _brain(scene, pid)
    free.color_choice = pose.color_uid
    for action, alpha in [('START', 0.25), ('STOP', 1.0)]:
        assert bpy.ops.pb_sim.test_on_puppet(action=action, cast_uid=sim.cast[0].uid) == {'FINISHED'}
        assert shader.inputs["Alpha"].default_value == pytest.approx(alpha)


def test_manual_keys_leave_element_colors_intact_before_a_fade(scene, monkeypatch):
    """Sample actual colors on each evaluated atom, including non-carbons."""
    import numpy as np
    pid, obj, _ = _make_puppet(scene, monkeypatch, "spheres")
    pose = scene.pose_library[0]
    slot = next(t.slot_id for t in pose.transforms if t.has_color)
    assert bpy.ops.proteinblender.save_pose_color(pose_index=0, label="Active", members=[
        dict(name="Protein", slot_id=slot, color=GREEN, enabled=True)]) == {"FINISHED"}

    def colors(frame):
        scene.frame_set(frame)
        deg = bpy.context.evaluated_depsgraph_get()
        for inst in deg.object_instances:
            owner = inst.parent.original if inst.is_instance else inst.object.original
            if owner == obj and inst.object.type == "POINTCLOUD":
                return np.array([tuple(c.color)[:3] for c in inst.object.data.attributes["Color"].data])
        pytest.fail("No rendered atom colors")

    original = colors(5)
    assert len(np.unique(original, axis=0)) >= 3
    assert bpy.ops.proteinblender.keyframe_pose_color(
        pose_index=0, color_transition="GRADUAL", color_frames=10) == {'FINISHED'}
    np.testing.assert_allclose(colors(1), original, atol=1e-5)
    np.testing.assert_allclose(colors(10), (original + GREEN[:3]) / 2, atol=1e-5)
    np.testing.assert_allclose(colors(15), np.tile(GREEN[:3], (len(original), 1)), atol=1e-5)
    assert bpy.ops.proteinblender.delete_keyframe(frame=5) == {'FINISHED'}
    np.testing.assert_allclose(colors(15), original, atol=1e-5)


@pytest.mark.visual
@pytest.mark.parametrize("style", ["cartoon", "spheres"])
def test_rendered_pose_colors(scene, puppet, tmp_path, style):
    """Check pixels, including the zero-motion wait and the Illustration shader."""
    from proteinblender.core import illustration
    from proteinblender.agent_sim import bake
    pid, obj, _ = puppet
    uid = _save_red(scene, obj)
    if style == "spheres":
        assert bpy.ops.proteinblender.edit_protein_visuals(
            item_id="1ubq", vs_style=style) == {"FINISHED"}
        bpy.context.view_layer.update()
        illustration.set_illustration(scene, True)
    sim, free, bound = _brain(scene, pid)
    sim.cast[0].count = 1
    sim.hide_originals = True
    free.color_choice = "CAPTURED"
    bound.color_choice = uid
    bound.color_transition = "GRADUAL"
    bound.color_frames = 6
    assert bpy.ops.pb_sim.simulate() == {"FINISHED"}
    copy = next(o for o in sim.output_collection.all_objects if o.data)
    assert copy.type == ("POINTCLOUD" if style == "spheres" else "MESH")

    with _camera(scene, tmp_path, copy) as sample:
        red, blue, purple = (sample(f).mean(axis=0) for f in (19, 12, 16))
        assert red[0] > max(red[1:]) * 3, red
        assert blue[2] > max(blue[:2]) * 3, blue
        assert min(purple[0], purple[2]) > purple[1] * 2, purple
        assert purple[0] == pytest.approx(purple[2], abs=0.06)
    bake.clear(scene)
    assert not any(m.get("pb_sim_color_material") for m in bpy.data.materials)


@contextmanager
def _camera(scene, tmp_path, copy, scale=0.68):
    import numpy as np
    from mathutils import Vector

    previous = [(owner, key, getattr(owner, key)) for owner, keys in (
        (scene, ["camera"]), (scene.render, ["engine", "filepath", "resolution_x",
            "resolution_y", "resolution_percentage", "film_transparent"]),
        (scene.render.image_settings, ["file_format", "color_mode"]),
        (scene.cycles, ["device", "samples", "use_denoising"]),
        (scene.view_settings, ["view_transform"])) for key in keys]
    cam = bpy.data.objects.new("Color camera", bpy.data.cameras.new("Color camera"))
    scene.collection.objects.link(cam)
    cam.data.type = "ORTHO"
    cam.data.ortho_scale = scale
    cam.location = copy.parent.matrix_world.translation + Vector((0, 0, 3))
    scene.camera = cam
    sun = bpy.data.objects.new("Color light", bpy.data.lights.new("Color light", "SUN"))
    scene.collection.objects.link(sun)
    sun.data.energy = 2.5
    scene.render.engine = "CYCLES"
    scene.cycles.samples = 3
    scene.cycles.use_denoising = False
    scene.cycles.device = "CPU"
    scene.render.resolution_x = scene.render.resolution_y = 92
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.view_settings.view_transform = "Standard"

    def sample(f):
        scene.frame_set(f)
        path = str(tmp_path / f"color-{f}.png")
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(path, check_existing=False)
        try:
            pixels = np.array(image.pixels[:]).reshape((-1, 4))
            visible = pixels[pixels[:, 3] > 0.8, :3]
            assert len(visible) > 100
            return visible
        finally:
            bpy.data.images.remove(image)

    try:
        yield sample
    finally:
        for owner, key, value in previous:
            setattr(owner, key, value)
        bpy.data.objects.remove(cam, do_unlink=True)
        bpy.data.objects.remove(sun, do_unlink=True)
