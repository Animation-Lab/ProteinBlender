"""Editing a puppet's keyframe with a Keyframes row's pencil, in a real window.

The scene is a receptor and its peptide: PDB 6B3J (GLP-1 receptor with
exendin-P5), the receptor's extracellular domain (chain R, residues 30-134)
split off as the ``receptor`` puppet and chain P (residues 1-33) as the
``peptide`` puppet. The peptide is keyed at frames 60, 126 and 150, the receptor
at 100 and 150, and the playhead stands on 60.

The peptide is moved with the viewport's own keys (G, X, -0.5, Enter), then the
pencil on the ``Frame 60`` row is clicked, found by the Python command Blender
copies for the button under the mouse, and OK is clicked in the dialog it opens.
The moved peptide must stay where it was put while the dialog is open, and
frame 60 must play it there after scrubbing the timeline away and back.

The headless check of the same path is
``tests/integration/test_keyframes.py::test_pencil_edit_on_the_current_keyframe_keeps_the_dragged_puppet``.
"""
import runpy
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector

repo = sys.argv[sys.argv.index('--') + 1]
g = runpy.run_path(str(Path(repo) / 'tests/ui/run_ui_scenarios.py'))
from proteinblender.operators.keyframe_operators import (
    PROTEINBLENDER_OT_create_keyframe as Keyframe,
    get_puppet_member_objects,
)
from proteinblender.panels.animation_panel import PROTEINBLENDER_OT_edit_keyframe as Pencil

H = g['H']
data = {}
#: Where the G X -0.5 move puts the peptide, relative to its frame-60 key.
MOVE = np.array((-0.5, 0.0, 0.0))
#: Where each puppet stands at each of its keys, relative to the file.
#: The peptide starts well above the receptor and comes down onto it.
KEYS = {
    'peptide': {60: (0.0, 0.0, 1.0), 126: (0.0, 0.0, 0.4), 150: (0.0, 0.0, 0.0)},
    'receptor': {100: (0.0, 0.0, 0.0), 150: (0.0, 0.0, 0.05)},
}


def idle():
    return None


def window():
    return g['active_window']()


def shot(name):
    bpy.ops.screen.screenshot(filepath=str(Path(g['report_path']).parent / name))


def area_region(kind):
    area = next(a for a in window().screen.areas if a.type == kind)
    return area, next(r for r in area.regions if r.type == 'WINDOW')


def move_to(x, y):
    window().event_simulate(type='MOUSEMOVE', value='NOTHING', x=round(x), y=round(y))


def puppet(name):
    return next(p for p in bpy.context.scene.outliner_items
                if p.item_type == 'PUPPET' and p.name == name)


def controller(name):
    return bpy.data.objects[puppet(name).controller_object_name]


def drawn(name):
    """Centre of what Blender draws for a puppet's chains: its evaluated
    surface vertices (or atom points), mapped by each instance's own matrix."""
    names = {o.name for o in get_puppet_member_objects(bpy.context, puppet(name).item_id)}
    bpy.context.view_layer.update()
    chunks = []
    for instance in bpy.context.evaluated_depsgraph_get().object_instances:
        owner = instance.parent.original if instance.is_instance else instance.object.original
        if owner.name not in names:
            continue
        geometry = instance.object.data
        items = (geometry.vertices if instance.object.type == 'MESH'
                 else getattr(geometry, 'points', ()))
        if not len(items):
            continue
        local = np.zeros(len(items) * 3)
        if instance.object.type == 'MESH':
            items.foreach_get('co', local)
        else:
            geometry.attributes['position'].data.foreach_get('vector', local)
        matrix = np.array(instance.matrix_world)
        chunks.append(local.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3])
    assert chunks, f'nothing is drawn for {name}'
    return np.concatenate(chunks).mean(axis=0)


def under(item_id):
    """Every outliner row below ``item_id``, however deep."""
    rows = [r for r in bpy.context.scene.outliner_items if r.parent_id == item_id]
    return rows + [deeper for r in rows for deeper in under(r.item_id)]


def key(frame, *names):
    """OK in Create Keyframe with these puppets ticked, every channel on."""
    rows = []
    for name in ('receptor', 'peptide'):
        row = puppet(name)
        rows.append({
            'name': row.name, 'puppet_id': row.item_id, 'puppet_name': row.name,
            'controller_object_name': row.controller_object_name,
            'item_kind': 'PUPPET', 'use_puppet': name in names,
            'keyframe_location': True, 'keyframe_rotation': True,
            'keyframe_scale': True, 'keyframe_pose': True,
            'keyframe_color': True, 'brownian_enabled': False,
        })
    assert bpy.ops.proteinblender.create_keyframe(
        'EXEC_DEFAULT', frame_number=frame, puppet_items=rows) == {'FINISHED'}


def observe():
    """Record what the pencil is asked for and the dialog it opens."""
    execute = Pencil.execute

    def pencil(self, context):
        data.setdefault('pencil', []).append(self.frame)
        return execute(self, context)
    Pencil.execute = pencil

    draw = Keyframe.draw

    # Blender calls a draw with exactly (self, context); give it no more.
    def dialog(self, context):
        draw(self, context)
        data['dialog'] = self
        data['popup'] = getattr(context, 'region_popup', None) or context.region
    Keyframe.draw = dialog


def prepare():
    H.reset_scene()
    scene = bpy.context.scene
    with g['ui_override']('VIEW_3D'):
        mid = H.import_local('6b3j.cif.gz', '6B3J', style='surface')
        assert H.split_domain_from_outliner(mid, 'R', 30, 134) == {'FINISHED'}
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    rows = under(mid)
    ecd = next(r for r in rows if r.item_type == 'DOMAIN' and r.name == 'Chain R: 30-134')
    peptide = next(r for r in rows if r.item_type == 'CHAIN' and r.name == 'Chain P')
    shown = {ecd.item_id, peptide.item_id}
    with g['ui_override']('VIEW_3D'):
        # Only the two puppets are shown, as in the scene being reproduced.
        for row in rows:
            if (row.item_type in {'CHAIN', 'DOMAIN'} and row.item_id not in shown
                    and not shown & {r.item_id for r in under(row.item_id)}):
                assert bpy.ops.proteinblender.toggle_visibility(
                    item_id=row.item_id) == {'FINISHED'}
        for name, member in (('receptor', ecd), ('peptide', peptide)):
            for row in scene.outliner_items:
                row.is_selected = row.item_id == member.item_id
            assert bpy.ops.proteinblender.create_puppet(
                'EXEC_DEFAULT', puppet_name=name) == {'FINISHED'}
        # Told apart at a glance, and drawn in their colors.
        ecd.row_color = (0.72, 0.62, 0.95, 1.0)
        peptide.row_color = (0.85, 0.15, 0.65, 1.0)
        area_region('VIEW_3D')[0].spaces.active.shading.type = 'MATERIAL'
    rest = {name: controller(name).location.copy() for name in KEYS}
    for frame in sorted({f for keys in KEYS.values() for f in keys}):
        scene.frame_set(frame)
        keyed = [name for name, keys in KEYS.items() if frame in keys]
        for name in keyed:
            controller(name).location = rest[name] + Vector(KEYS[name][frame])
        key(frame, *keyed)
    scene.frame_set(60)
    with g['ui_override']('VIEW_3D'):
        bpy.ops.object.select_all(action='DESELECT')
        for name in KEYS:
            for obj in get_puppet_member_objects(bpy.context, puppet(name).item_id):
                obj.select_set(True)
        bpy.ops.view3d.view_selected(use_all_regions=False)
        H.select_only(controller('peptide'))
        bpy.ops.ed.undo_push(message='PB UI keyed receptor and peptide')
    observe()
    data['receptor'] = drawn('receptor')
    return str({name: sorted(keys) for name, keys in KEYS.items()})


def keyed_at_60():
    data['keyed'] = drawn('peptide')
    data['controller'] = np.array(controller('peptide').location)
    shot('pencil-1-keyed.png')


def over_the_viewport():
    area, region = area_region('VIEW_3D')
    data['at'] = dict(x=region.x + region.width // 2, y=region.y + region.height // 2)
    window().event_simulate(type='MOUSEMOVE', value='NOTHING', **data['at'])


def tap(kind, text=''):
    def run():
        # Typed numbers are read from the text, which Blender takes with a press.
        extra = {'unicode': text} if text else {}
        window().event_simulate(type=kind, value='PRESS', **extra, **data['at'])
        window().event_simulate(type=kind, value='RELEASE', **data['at'])
    return run


def move_the_peptide():
    keys = [('G', ''), ('X', ''), ('MINUS', '-'), ('ZERO', '0'), ('PERIOD', '.'),
            ('FIVE', '5'), ('RET', '')]
    steps = [('over the viewport', over_the_viewport), ('settle', idle)]
    for kind, text in keys:
        steps += [(f'press {kind}', tap(kind, text)), ('settle', idle)]
    return steps + [('settle', idle)]


def moved():
    shift = drawn('peptide') - data['keyed']
    assert np.allclose(shift, MOVE, atol=1e-3), f'the move put the peptide at {shift}'
    np.testing.assert_allclose(controller('peptide').location, data['controller'] + MOVE, atol=1e-4)
    shot('pencil-2-moved.png')
    return str(np.round(shift, 4))


def show_the_keyframes():
    """Scroll the Properties editor to its end, where the Keyframes list is."""
    area = g['protein_workspace_panel_area']()
    region = next(r for r in area.regions if r.type == 'WINDOW')
    with bpy.context.temp_override(window=window(), screen=window().screen,
                                   area=area, region=region):
        for _ in range(40):
            bpy.ops.view2d.scroll_down(page=True)
    data['properties'] = area, region


def command_under_mouse():
    area, region = data['properties']
    with bpy.context.temp_override(window=window(), screen=window().screen,
                                   area=area, region=region):
        if not bpy.ops.ui.copy_python_command_button.poll():
            return ''
        bpy.context.window_manager.clipboard = ''
        bpy.ops.ui.copy_python_command_button()
        return bpy.context.window_manager.clipboard


def find(command, spots, then):
    """Walk the mouse over ``spots`` until the button under it copies
    ``command``; then run ``then(x, y)``."""
    steps = []
    for x, y in spots:
        steps += [(f'point at {x},{y}', lambda x=x, y=y: move_to(x, y)), ('settle', idle),
                  (f'look for {command}', lambda x=x, y=y: look(command, x, y, then))]
    steps.append((f'found {command}', lambda: _found(command)))
    g['steps'][:0] = steps


def look(command, x, y, then):
    if command in data.get('found', {}):
        return 'found already'
    copied = command_under_mouse()
    if command in copied:
        data.setdefault('found', {})[command] = (x, y)
        then(x, y)
        return copied
    return None


def _found(command):
    assert command in data.get('found', {}), f'no button copies {command}'
    return str(data['found'][command])


def find_the_row():
    area, region = data['properties']
    x = region.x + region.width * 0.5
    find('proteinblender.jump_to_keyframe(frame=60)',
         [(round(x), y) for y in range(region.y + 8, region.y + region.height - 8, 6)],
         find_the_pencil)


def find_the_pencil(_x, y):
    area, region = data['properties']
    right = region.x + region.width
    find('proteinblender.edit_keyframe(frame=60)',
         [(x, y) for x in range(right - 6, right - 160, -4)], lambda x, y: None)


def click(where):
    def mouse(kind, value):
        def send():
            x, y = where()
            window().event_simulate(type=kind, value=value, x=round(x), y=round(y))
        return send
    return [('hover', mouse('MOUSEMOVE', 'NOTHING')), ('settle', idle),
            ('press', mouse('LEFTMOUSE', 'PRESS')), ('settle', idle),
            ('release', mouse('LEFTMOUSE', 'RELEASE')), ('settle', idle), ('settle', idle)]


def pencil_spot():
    return data['found']['proteinblender.edit_keyframe(frame=60)']


def refresh_the_dialog():
    popup = data['popup']
    popup.tag_refresh_ui()
    move_to(popup.x + popup.width * 0.5, popup.y + popup.height * 0.5)
    return str((popup.x, popup.y, popup.width, popup.height))


def dialog_open_and_peptide_kept():
    assert data.get('pencil') == [60], f'the click ran the pencil for {data.get("pencil")}'
    dialog = data.get('dialog')
    assert dialog is not None and Keyframe._active_instance is dialog, 'no Create Keyframe dialog'
    assert dialog.frame_number == 60, dialog.frame_number
    ticked = {row.puppet_name: row.use_puppet for row in dialog.puppet_items}
    assert ticked == {'receptor': False, 'peptide': True}, ticked
    assert bpy.context.scene.frame_current == 60
    shift = drawn('peptide') - data['keyed']
    shot('pencil-3-dialog-open.png')
    assert np.allclose(shift, MOVE, atol=1e-3), (
        f'with the dialog open the peptide stands {np.round(shift, 4)} from its key; '
        f'it was moved by {MOVE}')
    return str(np.round(shift, 4))


#: The fill of a dialog's default (OK) button in the default theme, as 8-bit sRGB.
OK_BLUE = np.array((71, 114, 179)) / 255


def find_ok():
    """OK is the dialog's one wide button in the default button blue: take the
    lowest band of that blue spanning a quarter of the dialog, in a screenshot."""
    path = Path(g['report_path']).parent / 'pencil-3-dialog-open.png'
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        width, height = image.size
        pixels = np.empty(width * height * 4, dtype=np.float32)
        image.pixels.foreach_get(pixels)
    finally:
        bpy.data.images.remove(image)
    rows = pixels.reshape(height, width, 4)[:, :, :3]      # bottom row first
    popup = data['popup']
    box = rows[popup.y:popup.y + popup.height, popup.x:popup.x + popup.width]
    blue = (np.abs(box - OK_BLUE) < 0.02).all(axis=2)
    wide = np.where(blue.sum(axis=1) > popup.width * 0.25)[0]
    assert len(wide), 'no OK button in the dialog'
    band = wide[wide <= wide[0] + 30 * bpy.context.preferences.system.ui_scale]
    columns = np.where(blue[band].any(axis=0))[0]
    data['ok'] = (popup.x + columns.mean(), popup.y + band.mean())
    return str(data['ok'])


def ok_spot():
    return data['ok']


def keyed_and_closed():
    assert Keyframe._active_instance is None, 'the dialog is still open'
    shift = drawn('peptide') - data['keyed']
    assert np.allclose(shift, MOVE, atol=1e-3), f'after OK the peptide stands at {shift}'
    shot('pencil-4-ok.png')


def scrub(frame):
    """Click the Dope Sheet's frame ruler on ``frame``."""
    def where():
        area, region = area_region('DOPESHEET_EDITOR')
        x, _ = region.view2d.view_to_region(frame, 0, clip=False)
        return region.x + x, region.y + region.height - 8
    return [(f'scrub to {frame}', lambda: None), *click(where)]


def frame_is(frame):
    def check():
        assert bpy.context.scene.frame_current == frame, bpy.context.scene.frame_current
    return check


def plays_away_from_the_edit():
    """Past frame 60 the peptide heads for its frame-126 key."""
    shift = drawn('peptide') - data['keyed']
    assert not np.allclose(shift, MOVE, atol=1e-2), shift
    shot('pencil-5-scrubbed-away.png')
    return str(np.round(shift, 4))


def plays_the_edit():
    shift = drawn('peptide') - data['keyed']
    shot('pencil-6-back-on-60.png')
    assert np.allclose(shift, MOVE, atol=1e-3), (
        f'frame 60 plays the peptide {np.round(shift, 4)} from its old key; '
        f'it was moved by {MOVE} and keyed with the pencil')
    np.testing.assert_allclose(drawn('receptor'), data['receptor'], atol=1e-4)
    return str(np.round(shift, 4))


g['steps'][:] = [
    ('workspace', g['setup_morphset_workspace']), ('settle', idle),
    ('import 6B3J, puppets and keys', prepare), *[('settle', idle)] * 3,
    ('the peptide on its frame-60 key', keyed_at_60),
    *move_the_peptide(),
    ('the peptide moved', moved),
    ('show the Keyframes list', show_the_keyframes), *[('settle', idle)] * 2,
    ('find the Frame 60 row', find_the_row),
    ('click its pencil', lambda: None), *click(pencil_spot), *[('settle', idle)] * 2,
    ('redraw the dialog', refresh_the_dialog), *[('settle', idle)] * 2,
    ('the dialog is open and the peptide stays moved', dialog_open_and_peptide_kept),
    ('find OK', find_ok), ('click OK', lambda: None), *click(ok_spot), *[('settle', idle)] * 2,
    ('keyed and closed', keyed_and_closed),
    *scrub(93), ('on frame 93', frame_is(93)),
    ('the peptide plays on', plays_away_from_the_edit),
    *scrub(60), ('on frame 60', frame_is(60)),
    ('frame 60 plays the moved peptide', plays_the_edit),
]
