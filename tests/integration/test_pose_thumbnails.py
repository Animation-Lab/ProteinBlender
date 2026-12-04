"""A pose's thumbnail shows that pose, large and alone.

Reported 2026-12-01: "when you create a pose, the thumbnail image is really
hard to see and not a very clear picture of the pose". The thumbnail was a
viewport screenshot (``bpy.ops.render.opengl(view_context=True)``): taken from
whatever camera or view happened to be current, of everything in the scene,
at whatever zoom. Run from the Properties editor there is no 3D view in the
context, so it fell back to the scene camera; headless it raised (and the bare
``except`` swallowed it), so no test ever saw a thumbnail at all. The image it
did make had no user, so it was not saved with the file.

What the user asked for, and what these tests hold the thumbnail to:

  * only the pose's own parts are in it (its chains, their ligands, its
    linkers) - nothing else in the scene;
  * the parts fill the frame, seen from a view where none of them hides
    another;
  * it is big (512 px), kept in the .blend, and one pose's image never
    replaces another's;
  * making it changes nothing in the user's scene - not even an animated
    puppet the user has moved without keying it.

Ground truth is the rendered pixels, read against colours the test paints
itself: the pose's chains one pure hue, everything else another. Framing is
measured on the renderer's own alpha. None of it is derived from the code that
chooses the camera.
"""

import math

import bpy
import numpy as np
import pytest

import helpers as H

pytestmark = pytest.mark.integration

RES = 512
RED = (1.0, 0.05, 0.05, 1.0)
GREEN = (0.05, 1.0, 0.05, 1.0)
BLUE = (0.05, 0.05, 1.0, 1.0)
RED_CH, GREEN_CH, BLUE_CH = 0, 1, 2


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _drop_new_images():
    """Thumbnails are images, which the shared scene reset does not purge."""
    before = {img.name for img in bpy.data.images}
    yield
    for pose in getattr(bpy.context.scene, "pose_library", ()):
        if hasattr(pose, "thumbnail"):
            pose.thumbnail = None
    for img in list(bpy.data.images):
        if img.name not in before:
            bpy.data.images.remove(img)


def _thumbnail_module():
    try:
        from proteinblender.core import pose_thumbnail
    except ImportError as exc:  # pragma: no cover - the red state
        pytest.fail(f"proteinblender.core.pose_thumbnail is missing: {exc}")
    return pose_thumbnail


def _chain_rows(mid):
    return [it for it in bpy.context.scene.outliner_items
            if it.item_type == "CHAIN" and it.parent_id == mid]


def _puppet_row(name):
    return next(p for p in bpy.context.scene.outliner_items
                if p.item_type == "PUPPET" and p.name == name)


def _make_puppet(mid, n_members=2, name="Thumb Puppet"):
    """Puppet the first ``n_members`` chains of ``mid``.

    Returns ``(puppet_id, controller_name, member_objects, other_objects)``;
    the objects are re-resolved by name, never held across create_puppet's
    outliner rebuild as rows.
    """
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    rows = _chain_rows(mid)
    assert len(rows) > n_members, "fixture needs non-member chains as well"
    member_ids = [r.item_id for r in rows[:n_members]]
    member_names = [r.object_name for r in rows[:n_members]]
    other_names = [r.object_name for r in rows[n_members:]]
    for it in bpy.context.scene.outliner_items:
        it.is_selected = False
    # Ticked in the outliner, each chain ticks its heme: both go in.
    for item_id in member_ids:
        assert bpy.ops.proteinblender.outliner_select(item_id=item_id) == {'FINISHED'}
    assert bpy.ops.proteinblender.create_puppet(
        'EXEC_DEFAULT', puppet_name=name) == {'FINISHED'}
    puppet = _puppet_row(name)
    members = [bpy.data.objects[n] for n in member_names]
    others = [bpy.data.objects[n] for n in other_names]
    return puppet.item_id, puppet.controller_object_name, members, others


def _paint(objects, color):
    from proteinblender.core.visual_style import apply_color_to_object
    for obj in objects:
        apply_color_to_object(obj, color)
    bpy.context.view_layer.update()


def _ligands_of(objects):
    """Ligand objects that follow ``objects`` (read off the parent relation)."""
    names = {o.name for o in objects}
    return [o for o in bpy.data.objects
            if o.parent is not None and o.parent.name in names
            and o.get("pb_hetero_group") == "LIGAND"]


def _green_room(around):
    """A huge green box around everything: any shot that is not isolated to
    the pose sees green walls (or the box's outside) wherever it looks."""
    mesh = bpy.data.meshes.new("thumb_green_room")
    s = 50.0
    verts = [(x, y, z) for x in (-s, s) for y in (-s, s) for z in (-s, s)]
    faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1),
             (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    mesh.from_pydata(verts, [], faces)
    mat = bpy.data.materials.new("thumb_green")
    mat.diffuse_color = GREEN
    tree = getattr(mat, "node_tree", None)
    bsdf = tree.nodes.get("Principled BSDF") if tree else None
    if bsdf is not None:
        bsdf.inputs["Base Color"].default_value = GREEN
        if "Emission Color" in bsdf.inputs:
            bsdf.inputs["Emission Color"].default_value = GREEN
            bsdf.inputs["Emission Strength"].default_value = 1.0
    mesh.materials.append(mat)
    room = bpy.data.objects.new("thumb_green_room", mesh)
    room.location = around
    bpy.context.scene.collection.objects.link(room)
    bpy.context.view_layer.update()
    return room


def _create_pose(name, puppet_ids):
    scene = bpy.context.scene
    before = len(scene.pose_library)
    result = bpy.ops.proteinblender.create_pose(
        'EXEC_DEFAULT', pose_name=name, puppet_ids=",".join(puppet_ids))
    assert result == {'FINISHED'}
    assert len(scene.pose_library) == before + 1
    return len(scene.pose_library) - 1


def _thumbnail_pixels(pose):
    """(H, W, 4) float pixels of the pose's stored thumbnail."""
    img = getattr(pose, "thumbnail", None)
    assert img is not None, (
        f"pose {pose.name!r} stored no thumbnail image (ScenePose.thumbnail)")
    w, h = img.size
    assert (w, h) == (RES, RES), f"thumbnail is {w}x{h}, expected {RES}x{RES}"
    px = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(px)
    return px.reshape(h, w, 4)


def _raw(puppet_ids, **kwargs):
    """The renderer's transparent RGBA, before any backdrop is composited."""
    module = _thumbnail_module()
    rgba, view = module.render_pose_thumbnail_rgba(
        bpy.context, list(puppet_ids), resolution=RES, **kwargs)
    rgba = np.asarray(rgba, dtype=np.float32)
    assert rgba.shape == (RES, RES, 4), f"raw thumbnail shape {rgba.shape}"
    return rgba, view


def _dominant(rgb, channel, ratio=1.5, floor=0.12):
    """Pixels whose ``channel`` clearly outweighs the other two."""
    c = rgb[..., channel]
    others = np.delete(rgb, channel, axis=-1).max(axis=-1)
    return (c > floor) & (c > ratio * others)


def _mask(rgba):
    return rgba[..., 3] > 0.05


def _bbox(mask):
    ys, xs = np.nonzero(mask)
    assert len(xs), "nothing is drawn"
    return xs.min(), xs.max(), ys.min(), ys.max()


def _assert_framed(rgba, label):
    x0, x1, y0, y1 = _bbox(_mask(rgba))
    span = max(x1 - x0 + 1, y1 - y0 + 1) / RES
    assert 0.78 <= span <= 0.95, (
        f"{label}: the pose spans {span:.2f} of the thumbnail; it should fill "
        f"0.78-0.95 of it")
    margins = (x0, RES - 1 - x1, y0, RES - 1 - y1)
    assert min(margins) >= 2, f"{label}: the pose touches the edge {margins}"


def _iou(a, b):
    union = np.logical_or(a, b).sum()
    return float(np.logical_and(a, b).sum()) / float(union) if union else 1.0


# ---------------------------------------------------------------------------
# The thumbnail exists, is big, and is kept
# ---------------------------------------------------------------------------

def test_create_pose_stores_a_packed_512px_thumbnail(scene):
    mid = H.import_local("4hhb.pdb", "4hhb")
    pid, _ctrl, members, _others = _make_puppet(mid)
    _paint(members, RED)

    pose = scene.pose_library[_create_pose("Pose A", [pid])]

    px = _thumbnail_pixels(pose)
    img = pose.thumbnail
    assert img.packed_file is not None, "thumbnail is not packed into the .blend"
    assert img.users >= 1, "thumbnail has no user, so it would not be saved"
    assert tuple(img.preview.image_size) == (RES, RES), (
        f"UI preview is {tuple(img.preview.image_size)}; the 256 px auto preview "
        f"is too small for a large card")
    assert pose.thumbnail_stale is False
    assert float(px[..., :3].std()) > 0.02, "thumbnail is a flat colour"


# ---------------------------------------------------------------------------
# Only the pose is in it
# ---------------------------------------------------------------------------

def test_thumbnail_shows_only_the_pose(scene):
    mid = H.import_local("4hhb.pdb", "4hhb")
    distractor = H.import_local("1ubq.pdb", "1ubq")
    pid, _ctrl, members, others = _make_puppet(mid)
    # Ligands draw in their element colours, which could be anything; the
    # member chains' ligands are not what this test is about.
    for lig in _ligands_of(members):
        lig.hide_set(True)
    _paint(members, RED)
    _paint(others, GREEN)
    _paint([r.object for r in H.sm().molecules[distractor].domains.values()
            if r.object is not None], GREEN)
    centre = sum((o.matrix_world.translation for o in members),
                 members[0].matrix_world.translation * 0) / len(members)
    _green_room(centre)

    px = _thumbnail_pixels(scene.pose_library[_create_pose("Isolated", [pid])])
    rgb = px[..., :3]
    green = int(_dominant(rgb, GREEN_CH).sum())
    red = int(_dominant(rgb, RED_CH).sum())
    assert green <= 0.001 * RES * RES, (
        f"{green} green pixels: something outside the pose is in its thumbnail")
    assert red >= 0.02 * RES * RES, f"only {red} red pixels: the pose is barely there"


# ---------------------------------------------------------------------------
# It fills the frame, wherever the puppet is and however it is turned
# ---------------------------------------------------------------------------

def test_pose_fills_the_frame_wherever_the_puppet_stands():
    mid = H.import_local("4hhb.pdb", "4hhb")
    pid, ctrl_name, members, _others = _make_puppet(mid)
    _paint(members, RED)

    here, _view = _raw([pid])
    _assert_framed(here, "at import")

    ctrl = bpy.data.objects[ctrl_name]
    ctrl.location.x += 50.0
    ctrl.location.z -= 20.0
    bpy.context.view_layer.update()
    there, _view = _raw([pid])
    _assert_framed(there, "moved 50 units away")
    assert _iou(_mask(here), _mask(there)) >= 0.9, (
        "moving the whole puppet changed what its thumbnail shows")


def test_turning_the_whole_puppet_keeps_its_thumbnail():
    mid = H.import_local("4hhb.pdb", "4hhb")
    pid, ctrl_name, members, _others = _make_puppet(mid)
    _paint(members, RED)

    before, _view = _raw([pid])
    ctrl = bpy.data.objects[ctrl_name]
    ctrl.rotation_euler.z += math.pi / 2
    bpy.context.view_layer.update()
    after, _view = _raw([pid])
    _assert_framed(after, "turned 90 degrees")
    iou = _iou(_mask(before), _mask(after))
    assert iou >= 0.85, (
        f"turning the whole puppet about Z changed its silhouette (IoU {iou:.2f}); "
        f"the view should follow the puppet, not the world axes")


def test_the_same_pose_renders_the_same_thumbnail():
    mid = H.import_local("4hhb.pdb", "4hhb")
    pid, _ctrl, members, _others = _make_puppet(mid)
    _paint(members, RED)

    first, _view = _raw([pid])
    second, _view = _raw([pid])
    diff = np.abs(first - second)
    assert float(diff.mean()) < 0.005 and float((diff > 0.1).mean()) < 0.002, (
        "rendering an unchanged pose twice gave different thumbnails")


def test_no_member_hides_behind_another():
    mid = H.import_local("4hhb.pdb", "4hhb")
    pid, _ctrl, (a, b), _others = _make_puppet(mid)
    for lig in _ligands_of([a, b]):
        lig.hide_set(True)
    _paint([a], RED)
    _paint([b], BLUE)

    rgba, _view = _raw([pid])
    fg = _mask(rgba)
    red = int((_dominant(rgba[..., :3], RED_CH) & fg).sum())
    blue = int((_dominant(rgba[..., :3], BLUE_CH) & fg).sum())
    total = int(fg.sum())
    assert red >= 0.10 * total and blue >= 0.10 * total, (
        f"red {red}, blue {blue} of {total} drawn pixels: one chain of the pose "
        f"is hidden behind the other")


# ---------------------------------------------------------------------------
# What the user sees is what the thumbnail shows
# ---------------------------------------------------------------------------

def test_a_member_hidden_in_the_viewport_is_left_out(scene):
    mid = H.import_local("4hhb.pdb", "4hhb")
    pid, _ctrl, (a, b), _others = _make_puppet(mid)
    for lig in _ligands_of([a, b]):
        lig.hide_set(True)
    _paint([a], RED)
    _paint([b], BLUE)
    b.hide_set(True)

    px = _thumbnail_pixels(scene.pose_library[_create_pose("Hidden B", [pid])])
    blue = int(_dominant(px[..., :3], BLUE_CH).sum())
    assert blue <= 0.001 * RES * RES, (
        f"{blue} blue pixels: a chain hidden in the viewport is in the thumbnail")
    assert int(_dominant(px[..., :3], RED_CH).sum()) >= 0.02 * RES * RES


def test_a_member_hidden_only_from_render_is_still_shown(scene):
    """Poses are authored in the viewport: render visibility is not the
    user's view of the pose."""
    mid = H.import_local("4hhb.pdb", "4hhb")
    pid, _ctrl, (a, b), _others = _make_puppet(mid)
    for lig in _ligands_of([a, b]):
        lig.hide_set(True)
    _paint([a], RED)
    _paint([b], BLUE)
    b.hide_render = True

    px = _thumbnail_pixels(scene.pose_library[_create_pose("Render-hidden B", [pid])])
    blue = int(_dominant(px[..., :3], BLUE_CH).sum())
    assert blue >= 0.01 * RES * RES, (
        f"only {blue} blue pixels: a chain the user can see is missing")


def test_a_pose_with_nothing_visible_is_still_saved(scene):
    mid = H.import_local("4hhb.pdb", "4hhb")
    pid, _ctrl, members, _others = _make_puppet(mid)
    for obj in members + _ligands_of(members):
        obj.hide_set(True)

    pose = scene.pose_library[_create_pose("Nothing shown", [pid])]
    assert len(pose.transforms) > 0, "the pose itself must still be captured"
    assert pose.thumbnail_stale is True, (
        "a pose whose thumbnail could not be made must say so")


def test_a_members_ligand_is_part_of_the_pose():
    """Hide the chains and leave their ligands: what is left to draw is the
    ligands, so the thumbnail is not empty only if they belong to the pose."""
    mid = H.import_local("4hhb.pdb", "4hhb")
    pid, _ctrl, members, _others = _make_puppet(mid)
    ligands = _ligands_of(members)
    assert ligands, "4hhb's member chains should each carry a heme"
    for obj in members:
        obj.hide_set(True)
    for lig in ligands:
        lig.hide_set(False)
    bpy.context.view_layer.update()

    rgba, _view = _raw([pid])
    assert int(_mask(rgba).sum()) > 0.01 * RES * RES, (
        "the member chains' ligands are not in the pose's thumbnail")


def test_a_puppets_linker_is_part_of_the_pose():
    mid = H.import_local("4hhb.pdb", "4hhb")
    pid, _ctrl, (a, b), _others = _make_puppet(mid)
    for lig in _ligands_of([a, b]):
        lig.hide_set(True)
    _paint([a, b], RED)
    rows = {r.object_name: r for r in _chain_rows(mid)}
    ra, rb = rows[a.name], rows[b.name]
    n_before = len(bpy.context.scene.pb2_linkers)
    bpy.ops.pb2.add_linker(
        'EXEC_DEFAULT', puppet_selector=pid,
        endpoint_a_item=f"A_{ra.item_id}",
        endpoint_a_residue=max(ra.chain_start or 1, ((ra.chain_start or 1) + (ra.chain_end or 1)) // 2),
        endpoint_b_item=f"B_{rb.item_id}",
        endpoint_b_residue=max(rb.chain_start or 1, ((rb.chain_start or 1) + (rb.chain_end or 1)) // 2),
        linker_name="ThumbLinker", length_residues=30, style="TUBE",
        rendering_mode="QUICK", color=BLUE, tube_radius=0.03)
    assert len(bpy.context.scene.pb2_linkers) == n_before + 1
    bpy.context.view_layer.update()

    rgba, _view = _raw([pid])
    blue = int((_dominant(rgba[..., :3], BLUE_CH) & _mask(rgba)).sum())
    assert blue >= 30, f"only {blue} blue pixels: the puppet's linker is missing"


# ---------------------------------------------------------------------------
# Making it leaves the user's scene exactly as it was
# ---------------------------------------------------------------------------

def _scene_state(scene, watched):
    r = scene.render
    counts = {name: len(getattr(bpy.data, name)) for name in (
        "scenes", "objects", "cameras", "lights", "worlds", "collections",
        "meshes", "pointclouds", "curves", "materials", "node_groups", "images")}
    return {
        "render": (r.engine, r.resolution_x, r.resolution_y,
                   r.resolution_percentage, r.filepath, r.film_transparent,
                   r.image_settings.file_format),
        "view_transform": scene.view_settings.view_transform,
        "camera": scene.camera.name if scene.camera else None,
        "world": scene.world.name if scene.world else None,
        "frame": (scene.frame_current, scene.frame_subframe),
        "context_scene": bpy.context.scene.name,
        "active": (bpy.context.view_layer.objects.active.name
                   if bpy.context.view_layer.objects.active else None),
        "selected": sorted(o.name for o in bpy.context.view_layer.objects
                           if o.select_get()),
        "hidden": sorted(o.name for o in bpy.context.view_layer.objects
                         if o.hide_get()),
        "hide_render": sorted(o.name for o in scene.objects if o.hide_render),
        "watched": {o.name: tuple(round(v, 6) for v in o.location) for o in watched},
        "counts": counts,
    }


def test_making_a_thumbnail_changes_nothing_in_the_scene(scene):
    mid = H.import_local("4hhb.pdb", "4hhb")
    pid, ctrl_name, (a, b), _others = _make_puppet(mid)
    for lig in _ligands_of([a, b]):
        lig.hide_set(True)
    _paint([a], RED)
    _paint([b], BLUE)
    ctrl = bpy.data.objects[ctrl_name]

    bpy.ops.mesh.primitive_cube_add(location=(30, 30, 30))
    cube = bpy.context.active_object
    for obj in (ctrl, cube, b):
        obj.keyframe_insert("location", frame=scene.frame_current)
    bpy.context.view_layer.update()      # what a redraw does after keying
    # Move all three without keying them: a render that re-evaluates the
    # timeline puts animated objects back on their keys.
    ctrl.location.x += 4.0
    cube.location = (31.0, 32.0, 29.0)
    b.location.x += 2.0                  # pulls chain B clear of chain A
    bpy.context.view_layer.update()

    frame_calls = []

    def _record(s, *_args):
        frame_calls.append(s.name)

    bpy.app.handlers.frame_change_pre.append(_record)
    bpy.app.handlers.frame_change_post.append(_record)
    before = _scene_state(scene, (ctrl, cube, b))
    try:
        index = _create_pose("No side effects", [pid])
    finally:
        bpy.app.handlers.frame_change_pre.remove(_record)
        bpy.app.handlers.frame_change_post.remove(_record)
    after = _scene_state(scene, (ctrl, cube, b))

    pose = scene.pose_library[index]
    px = _thumbnail_pixels(pose)
    assert after["counts"]["images"] == before["counts"]["images"] + 1
    before["counts"]["images"] = after["counts"]["images"]
    for key in before:
        assert after[key] == before[key], (
            f"making the thumbnail changed the scene's {key}: "
            f"{before[key]!r} -> {after[key]!r}")
    assert scene.name not in frame_calls, (
        "making the thumbnail ran the user's scene through a frame change, "
        "which re-applies every key (and every add-on's frame handler)")

    # And the picture is of the moved, unkeyed arrangement: B stands clear of A.
    rgb = px[..., :3]
    rx0, rx1, ry0, ry1 = _bbox(_dominant(rgb, RED_CH))
    bx0, bx1, by0, by1 = _bbox(_dominant(rgb, BLUE_CH))
    apart = rx1 < bx0 or bx1 < rx0 or ry1 < by0 or by1 < ry0
    assert apart, (
        "chain B overlaps chain A in the thumbnail: it shows B back on its key, "
        "not where the user moved it")


def _key_puppet(puppet_id, frame):
    puppet = next(p for p in bpy.context.scene.outliner_items
                  if p.item_type == "PUPPET" and p.item_id == puppet_id)
    return bpy.ops.proteinblender.create_keyframe(
        'EXEC_DEFAULT', frame_number=frame,
        puppet_items=[{
            "name": puppet.name,
            "puppet_id": puppet.item_id,
            "puppet_name": puppet.name,
            "controller_object_name": puppet.controller_object_name,
            "item_kind": "PUPPET",
            "use_puppet": True,
            "keyframe_location": True,
            "keyframe_rotation": True,
            "keyframe_scale": True,
            "keyframe_pose": True,
            "keyframe_color": False,
            "brownian_enabled": False,
        }])


def test_making_a_thumbnail_leaves_an_unkeyed_filament_bend_alone(scene):
    """Filaments follow their keys from a frame-change handler that walks every
    filament in the file, whichever scene changed frame."""
    from proteinblender.core import symmetry_bend

    before_ids = set(H.sm().molecules)
    assert bpy.ops.molecule.build_filament(
        'EXEC_DEFAULT', preset='ACTIN', length=27.5) == {'FINISHED'}
    (fid,) = set(H.sm().molecules) - before_ids
    molecule = H.sm().molecules[fid]
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    chain_ids = {r.item_id for r in _chain_rows(fid)}
    for it in scene.outliner_items:
        it.is_selected = it.item_id in chain_ids
    assert bpy.ops.proteinblender.create_puppet(
        'EXEC_DEFAULT', puppet_name="Filament Puppet") == {'FINISHED'}
    pid = _puppet_row("Filament Puppet").item_id
    assert _key_puppet(pid, scene.frame_current) == {'FINISHED'}
    bpy.context.view_layer.update()

    nodes = symmetry_bend.get_bend_nodes(molecule)
    nodes[len(nodes) // 2].location.x += 0.6       # bend it, unkeyed
    bpy.context.view_layer.update()
    bent = [tuple(round(v, 6) for v in n.location) for n in nodes]

    pose = scene.pose_library[_create_pose("Bent", [pid])]

    nodes = symmetry_bend.get_bend_nodes(molecule)
    assert [tuple(round(v, 6) for v in n.location) for n in nodes] == bent, (
        "making the thumbnail put the filament's bend back on its key")
    _thumbnail_pixels(pose)


# ---------------------------------------------------------------------------
# One image per pose: names, Update and Delete
# ---------------------------------------------------------------------------

def test_poses_with_the_same_name_keep_their_own_thumbnails(scene):
    mid = H.import_local("4hhb.pdb", "4hhb")
    pid, _ctrl, members, _others = _make_puppet(mid)
    for lig in _ligands_of(members):
        lig.hide_set(True)

    _paint(members, RED)
    first = _create_pose("Pose 1", [pid])
    _paint(members, BLUE)
    second = _create_pose("Pose 1", [pid])

    p1, p2 = scene.pose_library[first], scene.pose_library[second]
    px1, px2 = _thumbnail_pixels(p1), _thumbnail_pixels(p2)
    assert p1.thumbnail.name != p2.thumbnail.name
    assert int(_dominant(px1[..., :3], RED_CH).sum()) >= 0.02 * RES * RES, (
        "the second 'Pose 1' replaced the first one's thumbnail")
    assert int(_dominant(px1[..., :3], BLUE_CH).sum()) <= 0.001 * RES * RES
    assert int(_dominant(px2[..., :3], BLUE_CH).sum()) >= 0.02 * RES * RES


def test_update_makes_a_new_thumbnail_and_delete_removes_it(scene):
    mid = H.import_local("4hhb.pdb", "4hhb")
    pid, _ctrl, members, _others = _make_puppet(mid)
    for lig in _ligands_of(members):
        lig.hide_set(True)
    _paint(members, RED)
    keep = _create_pose("Keep", [pid])
    target = _create_pose("Target", [pid])
    keep_name = scene.pose_library[keep].thumbnail.name
    old_name = scene.pose_library[target].thumbnail.name

    _paint(members, BLUE)
    assert bpy.ops.proteinblender.capture_pose(
        'EXEC_DEFAULT', pose_index=target) == {'FINISHED'}
    pose = scene.pose_library[target]
    new_name = pose.thumbnail.name
    assert new_name != old_name, (
        "Update rewrote the thumbnail in place; an image shared with an undo "
        "step or a copied scene would change under it")
    assert old_name not in bpy.data.images, "Update left the old thumbnail behind"
    assert int(_dominant(_thumbnail_pixels(pose)[..., :3], BLUE_CH).sum()) >= 0.02 * RES * RES

    assert bpy.ops.proteinblender.delete_pose(
        'EXEC_DEFAULT', pose_index=target) == {'FINISHED'}
    assert new_name not in bpy.data.images, "Delete left the pose's thumbnail behind"
    assert keep_name in bpy.data.images, "Delete removed another pose's thumbnail"
    assert scene.pose_library[0].thumbnail.name == keep_name


def test_failed_update_preserves_prior_thumbnail_and_marks_stale(scene):
    mid = H.import_local("4hhb.pdb", "4hhb")
    pid, _ctrl, members, _others = _make_puppet(mid)
    for lig in _ligands_of(members):
        lig.hide_set(True)
    _paint(members, RED)
    idx = _create_pose("KeepOld", [pid])
    pose = scene.pose_library[idx]
    old_name = pose.thumbnail.name
    old_px = _thumbnail_pixels(pose).copy()

    # Hide everything so recapture fails; Update must keep the previous image
    # and mark the card stale rather than replacing it with a blank backdrop.
    for obj in members:
        obj.hide_set(True)
    assert bpy.ops.proteinblender.capture_pose(
        'EXEC_DEFAULT', pose_index=idx) == {'FINISHED'}
    pose = scene.pose_library[idx]
    assert pose.thumbnail_stale is True
    assert pose.thumbnail is not None and pose.thumbnail.name == old_name
    assert np.allclose(_thumbnail_pixels(pose), old_px, atol=1e-4)


def test_deleting_puppet_cleans_up_empty_pose_thumbnail_and_marks_shared_stale(scene):
    mid = H.import_local("4hhb.pdb", "4hhb")
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    rows = _chain_rows(mid)
    assert len(rows) >= 4

    def _mk(indices, name):
        wanted = {rows[i].item_id for i in indices}
        for it in scene.outliner_items:
            it.is_selected = it.item_id in wanted
        assert bpy.ops.proteinblender.create_puppet(
            'EXEC_DEFAULT', puppet_name=name) == {'FINISHED'}
        return _puppet_row(name).item_id

    pid1 = _mk([0], "Puppet1")
    pid2 = _mk([1], "Puppet2")

    solo_idx = _create_pose("Solo", [pid1])
    shared_idx = _create_pose("Shared", [pid1, pid2])
    solo_img_name = scene.pose_library[solo_idx].thumbnail.name
    shared_img_name = scene.pose_library[shared_idx].thumbnail.name

    assert bpy.ops.proteinblender.delete_puppet(
        'EXEC_DEFAULT', puppet_id=pid1) == {'FINISHED'}

    # delete_puppet strips the deleted puppet and marks affected poses stale
    # without deleting the pose row itself; prune_empty_poses removes empty
    # rows and releases their addon-owned thumbnails.
    assert scene.pose_library[solo_idx].thumbnail_stale is True
    assert scene.pose_library[shared_idx].thumbnail_stale is True

    pruned = H.scene_manager_module().prune_empty_poses(scene)
    assert pruned == 1
    assert solo_img_name not in bpy.data.images, (
        "pruning an emptied pose leaked its thumbnail image")
    assert len(scene.pose_library) == 1
    surviving = scene.pose_library[0]
    assert surviving.name == "Shared"
    assert surviving.thumbnail_stale is True
    assert surviving.thumbnail is not None and surviving.thumbnail.name == shared_img_name


def test_legacy_preview_path_migrates_preserving_orientation(scene, tmp_path):
    """An asymmetric legacy PNG on disk migrates to a packed 512px thumbnail
    with top/bottom and left/right colors intact."""
    png = tmp_path / "legacy_pose.png"
    src = bpy.data.images.new("legacy_src", width=64, height=64, alpha=True)
    arr = np.zeros((64, 64, 4), dtype=np.float32)
    arr[:, :, 3] = 1.0
    arr[32:, :32, 0] = 1.0   # top-left pure red (Blender y=0 is bottom)
    arr[:32, 32:, 2] = 1.0   # bottom-right pure blue
    src.pixels.foreach_set(arr.ravel())
    src.filepath_raw = str(png)
    src.file_format = "PNG"
    src.save()
    bpy.data.images.remove(src)

    pose = scene.pose_library.add()
    pose.name = "LegacyPose"
    pose.preview_path = str(png)

    migrated = _thumbnail_module().migrate_legacy_thumbnails(scene)
    assert migrated == 1
    assert pose.thumbnail is not None
    assert pose.thumbnail.packed_file is not None
    assert tuple(pose.thumbnail.size) == (64, 64)
    assert tuple(pose.thumbnail.preview.image_size) == (64, 64)
    out = np.empty(64 * 64 * 4, dtype=np.float32)
    pose.thumbnail.pixels.foreach_get(out)
    out = out.reshape(64, 64, 4)
    assert float(out[48, 16, 0]) > 0.9 and float(out[48, 16, 2]) < 0.1
    assert float(out[16, 48, 2]) > 0.9 and float(out[16, 48, 0]) < 0.1


def test_active_illustration_preset_does_not_flatten_or_mutate_shared_materials(scene):
    """When Bright Illustration is active in the scene, the pose thumbnail still
    renders cleanly without toggling the user's shared material bypass."""
    from proteinblender.core.lighting import setup_lighting
    from proteinblender.core import illustration

    mid = H.import_local("4hhb.pdb", "4hhb")
    pid, _ctrl, members, _others = _make_puppet(mid)
    _paint(members, RED)
    setup_lighting(bpy.context, preset="ILLUSTRATION", preview=False)
    bpy.context.view_layer.update()

    mats_before = list(illustration._materials(scene))
    bypass_before = {}
    for mat in mats_before:
        if mat.node_tree:
            node = next((n for n in mat.node_tree.nodes
                         if n.get(illustration.TAG) == "bypass"), None)
            if node is not None:
                bypass_before[mat.name] = float(node.inputs[0].default_value)
    assert bypass_before and all(v == 1.0 for v in bypass_before.values())

    pose = scene.pose_library[_create_pose("IllustPose", [pid])]
    px = _thumbnail_pixels(pose)
    assert int(_dominant(px[..., :3], RED_CH).sum()) >= 0.02 * RES * RES

    # User's shared materials must still have their illustration bypass active.
    for mat in mats_before:
        if mat.name in bypass_before:
            node = next(n for n in mat.node_tree.nodes
                        if n.get(illustration.TAG) == "bypass")
            assert float(node.inputs[0].default_value) == bypass_before[mat.name]


def test_preferred_render_engines_uses_cycles_on_headless_linux(monkeypatch):
    """Headless Linux background mode must skip EEVEE (which SIGABRTs without
    a display or crawls on software llvmpipe) and use Cycles CPU directly."""
    import types

    mod = _thumbnail_module()
    monkeypatch.delenv("PB_THUMBNAIL_ENGINE", raising=False)

    monkeypatch.setattr(mod.sys, "platform", "linux")
    monkeypatch.setattr(mod, "bpy", types.SimpleNamespace(app=types.SimpleNamespace(background=True)))
    assert mod._preferred_render_engines() == ("CYCLES",)

    monkeypatch.setattr(mod, "bpy", types.SimpleNamespace(app=types.SimpleNamespace(background=False)))
    assert mod._preferred_render_engines() == ("BLENDER_EEVEE", "CYCLES")

    monkeypatch.setattr(mod.sys, "platform", "win32")
    monkeypatch.setattr(mod, "bpy", types.SimpleNamespace(app=types.SimpleNamespace(background=True)))
    assert mod._preferred_render_engines() == ("BLENDER_EEVEE", "CYCLES")

    monkeypatch.setenv("PB_THUMBNAIL_ENGINE", "CYCLES")
    assert mod._preferred_render_engines() == ("CYCLES",)
