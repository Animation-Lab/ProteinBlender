"""Open a hole in a vesicle, then move, resize and free it, by mouse.

The vesicle is 20 nm across, the one a hole could not be opened in: Add Hole
left it at the vesicle's center, where its default size reached no lipid. Here
the button is clicked in Edit Membrane, the hole is dragged in the viewport,
and its own pencil's Stick to Membrane checkbox is clicked off and on. The
headless checks of the same feature are
``tests/integration/test_membrane_holes.py``.
"""
import runpy
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector

repo = sys.argv[sys.argv.index('--') + 1]
g = runpy.run_path(str(Path(repo) / 'tests/ui/run_ui_scenarios.py'))
H = g['H']
from proteinblender.membrane_builder.holes import (
    PROTEINBLENDER_OT_edit_membrane_hole as EditHole,
)
from proteinblender.membrane_builder.membrane_operators import (
    PROTEINBLENDER_OT_build_membrane as EditMembrane,
)

data = {}
folder = Path(g['report_path']).parent
#: 20 nm across, at ten nanometers to the Blender unit.
RADIUS = 1.0


def idle():
    return None


def scale():
    return bpy.context.preferences.system.ui_scale


def capture(name):
    bpy.ops.screen.screenshot(filepath=str(folder / name))


def send(kind, value='NOTHING', at=None):
    data['mouse'] = tuple(int(v) for v in (at or data['mouse']))
    x, y = data['mouse']
    g['active_window']().event_simulate(type=kind, value=value, x=x, y=y)


def click_at(where):
    """Spread over ticks: a popup button has to be hovered before the press."""
    return [('hover', lambda: send('MOUSEMOVE', at=data[where])), ('settle', idle),
            ('press', lambda: send('LEFTMOUSE', 'PRESS')), ('settle', idle),
            ('release', lambda: send('LEFTMOUSE', 'RELEASE')), ('settle', idle), ('settle', idle)]


def observe(cls):
    original = cls.draw

    # Blender calls a draw with exactly (self, context); give it no more.
    def draw(self, context):
        original(self, context)
        data['popup'] = getattr(context, 'region_popup', None) or context.region
        data['open'] = True
    cls.draw = draw


def press_ok():
    popup = data['popup']
    assert data.pop('open', None), 'the dialog is not open'
    at = (popup.x + popup.width / 2, popup.y + popup.height - 14 * scale())
    for value in ('PRESS', 'RELEASE'):
        send('RET', value, at)


def seek(name, found, *, start=2):
    """Walk the cursor up the dialog, two pixels a tick, until *found* says so,
    and remember the middle of the stretch over which it does."""
    def step():
        popup = data['popup']
        walk = data.setdefault('walk', {'at': popup.y + start, 'hits': []})
        if found():
            walk['hits'].append(data['mouse'][1])
        elif walk['hits']:
            data.pop('walk')
            data[name] = (data['mouse'][0], (walk['hits'][0] + walk['hits'][-1]) // 2)
            return str(data[name])
        assert walk['at'] < popup.y + popup.height, (f'{name} not found', walk)
        walk['at'] += 2
        at = (popup.x + popup.width * .3, walk['at'])
        g['steps'][:0] = [('hover', lambda: send('MOUSEMOVE', at=at)), ('settle', idle),
                          (f'seek {name}', step)]
    return [(f'seek {name}', step)]


def over_property(path):
    def found():
        window, popup = g['active_window'](), data['popup']
        with bpy.context.temp_override(window=window, screen=window.screen, region=popup):
            at = bpy.context.property
        return at is not None and at[1] == path
    return found


def seek_operator(name, text):
    """As seek, for the button running *text*: Ctrl+C over a button copies its
    Python command."""
    def step():
        popup = data['popup']
        walk = data.setdefault('walk', {'at': popup.y + 2, 'hits': []})
        if text in bpy.context.window_manager.clipboard:
            walk['hits'].append(data['mouse'][1])
        elif walk['hits']:
            data.pop('walk')
            data[name] = (data['mouse'][0], (walk['hits'][0] + walk['hits'][-1]) // 2)
            return str(data[name])
        assert walk['at'] < popup.y + popup.height, (f'{name} not found', walk)
        walk['at'] += 4
        at = (popup.x + popup.width * .5, walk['at'])

        def copy():
            bpy.context.window_manager.clipboard = ''
            x, y = data['mouse']
            for value in ('PRESS', 'RELEASE'):
                g['active_window']().event_simulate(
                    type='C', value=value, x=x, y=y, ctrl=True)
        g['steps'][:0] = [('hover', lambda: send('MOUSEMOVE', at=at)), ('settle', idle),
                          ('ask', copy), ('settle', idle), (f'seek {name}', step)]
    return [(f'seek {name}', step)]


# --------------------------------------------------------------------------

def root():
    return next(o for o in bpy.data.objects if o.get('pb_is_membrane', False))


def hole():
    return next(c for c in root().children if c.get('pb_is_membrane_hole', False))


def rows():
    return [r for r in bpy.context.scene.outliner_items if r.item_type == 'MEMBRANE_HOLE']


def shown():
    bpy.context.view_layer.update()
    return np.array(hole().evaluated_get(
        bpy.context.evaluated_depsgraph_get()).matrix_world.translation)


def lipids():
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    owner = root().evaluated_get(dg)
    return np.array([tuple(i.matrix_world.translation) for i in dg.object_instances
                     if i.is_instance and i.parent == owner])


def is_open_where_shown():
    nearest = np.linalg.norm(lipids() - shown(), axis=1).min()
    assert nearest > 0.3, ('lipids cover the hole', nearest)
    spread = np.linalg.norm(lipids(), axis=1)
    assert spread.max() < RADIUS + 0.2 and spread.min() > RADIUS - 0.2, (
        'lipids have left the vesicle', spread.min(), spread.max())
    return f'{shown().round(3)} nearest lipid {nearest:.2f}'


def prepare():
    H.reset_scene()
    for cls in (EditMembrane, EditHole):
        observe(cls)
    with g['ui_override']('VIEW_3D'):
        H.build_membrane(shape='SPHERE', radius=10.0, animate_bob=False)
        bpy.ops.view3d.view_axis(type='FRONT')
        bpy.ops.view3d.view_selected(use_all_regions=False)
        bpy.context.space_data.overlay.show_overlays = True
        bpy.context.scene.membrane_builder_props.show_holes_section = True
        bpy.ops.ed.undo_push(message='PB UI vesicle built')
    assert rows() == []
    data['mouse'] = (g['active_window']().width // 2, int(g['active_window']().height * .9))
    send('MOUSEMOVE')
    data['whole'] = lipids()
    capture('hole-0-vesicle.png')


def open_membrane_pencil():
    data.pop('popup', None)
    with g['ui_override']('PROPERTIES'):
        assert bpy.ops.proteinblender.build_membrane(
            'INVOKE_DEFAULT', membrane_root_to_update=root().name) == {'RUNNING_MODAL'}


def a_hole_opened_facing_us():
    assert len(rows()) == 1, [r.name for r in bpy.context.scene.outliner_items]
    assert abs(np.linalg.norm(shown()) - RADIUS) < 0.01, shown()
    # The view is from the front: from -Y, looking along +Y.
    assert shown()[1] < -0.9, ('the hole opened out of sight', shown())
    data['popup'].tag_refresh_ui()
    return is_open_where_shown()


def the_row_is_under_the_membrane():
    items = list(bpy.context.scene.outliner_items)
    row = rows()[0]
    parent = next(r for r in items if r.item_id == row.parent_id)
    assert parent.item_type == 'MEMBRANE' and parent.is_expanded
    assert (row.name, row.object_name) == (hole().name,) * 2
    with g['ui_override']('VIEW_3D'):
        bpy.ops.ed.undo_push(message='PB UI hole added')
    capture('hole-1-row-under-membrane.png')


def select_from_the_row():
    with g['ui_override']('VIEW_3D'):
        bpy.ops.object.select_all(action='DESELECT')
    with g['ui_override']('PROPERTIES'):
        row = rows()[0]
        row.is_selected = False
        assert bpy.ops.proteinblender.outliner_select(item_id=row.item_id) == {'FINISHED'}
    assert hole().select_get()


def viewport_point(world):
    from bpy_extras.view3d_utils import location_3d_to_region_2d
    area = next(a for a in g['active_window']().screen.areas if a.type == 'VIEW_3D')
    region = next(r for r in area.regions if r.type == 'WINDOW')
    flat = location_3d_to_region_2d(region, area.spaces.active.region_3d, Vector(world))
    return (region.x + flat.x, region.y + flat.y)


def drag(to, check):
    """G, the mouse from the hole to *to*, and a click to let go."""
    def grab():
        data['from'] = viewport_point(shown())
        send('MOUSEMOVE', at=data['from'])

    def start():
        for value in ('PRESS', 'RELEASE'):
            send('G', value)

    def part(fraction):
        def go():
            a, b = data['from'], viewport_point(to)
            send('MOUSEMOVE', at=[a[i] + (b[i] - a[i]) * fraction for i in (0, 1)])
        return go

    moves = []
    for i in range(1, 9):
        moves += [('drag', part(i / 8)), ('settle', idle)]
    return [('to the hole', grab), ('settle', idle), ('G', start), ('settle', idle),
            *moves, ('while dragging', check),
            ('let go', lambda: send('LEFTMOUSE', 'PRESS')), ('settle', idle),
            ('let go', lambda: send('LEFTMOUSE', 'RELEASE')), *[('settle', idle)] * 8]


def stays_on_the_shell():
    assert abs(np.linalg.norm(shown()) - RADIUS) < 0.01, (
        'the hole left the vesicle', shown())
    assert np.linalg.norm(shown() - (0, -1, 0)) > 0.3, ('the hole did not move', shown())
    return is_open_where_shown()


def has_settled():
    stays_on_the_shell()
    # Dragged to the side of the vesicle and beyond, its own location has come
    # back to where it is shown.
    assert np.allclose(hole().location, shown(), atol=1e-3), (
        tuple(hole().location), shown())
    capture('hole-2-dragged.png')
    with g['ui_override']('VIEW_3D'):
        bpy.ops.ed.undo_push(message='PB UI hole dragged')
    data['dragged'] = shown()
    return is_open_where_shown()


def holes_now():
    return [o for o in bpy.context.scene.objects if o.get('pb_is_membrane_hole', False)]


def undo_until(done, what):
    def step():
        for _ in range(6):      # the drags' own steps, and the scenario's
            if done():
                return what
            with g['ui_override']('VIEW_3D'):
                assert bpy.ops.ed.undo() == {'FINISHED'}
        assert done(), f'undo never got back to {what}'
    return step


def redo_to_the_drag():
    for _ in range(6):
        if holes_now() and np.allclose(shown(), data['dragged'], atol=1e-3):
            break
        with g['ui_override']('VIEW_3D'):
            bpy.ops.ed.redo()
    assert np.allclose(shown(), data['dragged'], atol=1e-3), (shown(), data['dragged'])


def is_back_with_its_row():
    assert [r.object_name for r in rows()] == [hole().name]
    assert hole().pb_hole_stick
    return is_open_where_shown()


def is_gone_with_its_row():
    assert rows() == [] and holes_now() == []
    assert np.abs(lipids() - data['whole']).max() < 1e-3, 'the vesicle is not whole again'


def open_hole_pencil():
    data.pop('popup', None)
    with g['ui_override']('PROPERTIES'):
        assert bpy.ops.proteinblender.edit_membrane_hole(
            'INVOKE_DEFAULT', hole_uid=hole()['pb_hole_uid']) == {'RUNNING_MODAL'}


def is_stuck(expected, name):
    def check():
        assert hole().pb_hole_stick == expected
        data['popup'].tag_refresh_ui()
        capture(name)
        return is_open_where_shown()
    return check


def closed():
    assert 'open' not in data, 'OK did not close the dialog'


def is_off_the_shell():
    out = np.linalg.norm(shown())
    assert out > RADIUS + 0.4, ('a freed hole should go where it is dragged', shown())
    return f'{out:.2f} from the center'


def vesicle_has_healed():
    is_off_the_shell()
    assert np.abs(lipids() - data['whole']).max() < 1e-3, 'the vesicle did not close over'
    capture('hole-4-freed.png')


def resize():
    hole().pb_hole_radius = 7.0
    data['popup'].tag_refresh_ui()


def is_seven_nm():
    edge = np.linalg.norm(lipids() - shown(), axis=1).min()
    assert 0.6 < edge < 0.8, edge
    capture('hole-6-seven-nm.png')
    return f'{edge:.2f}'


def is_as_it_was():
    assert abs(hole().pb_hole_radius - data['radius']) < 1e-4, (
        'Cancel kept the new radius', hole().pb_hole_radius)
    return is_open_where_shown()


def remember_radius():
    data['radius'] = hole().pb_hole_radius


def press_escape():
    data.pop('open', None)
    popup = data['popup']
    at = (popup.x + popup.width / 2, popup.y + popup.height - 14 * scale())
    for value in ('PRESS', 'RELEASE'):
        send('ESC', value, at)


def delete_from_the_row():
    with g['ui_override']('PROPERTIES'):
        assert bpy.ops.proteinblender.membrane_remove_hole(
            hole_name=rows()[0].object_name) == {'FINISHED'}
    assert rows() == []
    assert np.abs(lipids() - data['whole']).max() < 1e-3
    capture('hole-7-removed.png')


def look_into_the_hole():
    """Solid shading draws the near and the far wall alike; the shadow the
    near one throws is what tells them apart."""
    for area in g['active_window']().screen.areas:
        if area.type == 'VIEW_3D':
            area.spaces.active.shading.show_shadows = True


g['steps'][:] = [
    ('workspace', g['setup_morphset_workspace']), ('settle', idle),
    ('build a vesicle', prepare), ('settle', idle),
    ('shadows', look_into_the_hole), ('settle', idle),
    ('open Edit Membrane', open_membrane_pencil), *[('settle', idle)] * 3,
    *seek_operator('add', 'membrane_add_hole'),
    *click_at('add'),
    ('a hole opened facing us', a_hole_opened_facing_us), *[('settle', idle)] * 3,
    ('the dialog lists it', lambda: capture('hole-0b-dialog.png')),
    ('press OK', press_ok), *[('settle', idle)] * 4,
    ('closed', closed),
    ('the row is under the membrane', the_row_is_under_the_membrane),
    ('select it from its row', select_from_the_row), ('settle', idle),
    *drag((0.5, -1.0, 0.4), stays_on_the_shell),
    *drag((2.2, -1.0, 1.6), stays_on_the_shell),
    ('it has settled', has_settled),
    ('undo the drags', undo_until(
        lambda: np.allclose(shown(), (0, -1, 0), atol=0.01), 'where it opened')),
    *[('settle', idle)] * 4, ('it is open there', is_back_with_its_row),
    ('undo Add Hole', undo_until(lambda: not holes_now(), 'no hole')),
    *[('settle', idle)] * 4, ('it is gone', is_gone_with_its_row),
    ('redo', redo_to_the_drag), *[('settle', idle)] * 4,
    ('it is back where it was dragged', is_back_with_its_row),
    ('open its pencil', open_hole_pencil), *[('settle', idle)] * 3,
    *seek('stick', over_property('pb_hole_stick')),
    *click_at('stick'),
    ('it is let go', is_stuck(False, 'hole-3-pencil-let-go.png')), ('settle', idle),
    ('press OK', press_ok), *[('settle', idle)] * 4,
    ('closed', closed),
    *drag((2.4, -1.0, 1.8), is_off_the_shell),
    ('the vesicle has healed', vesicle_has_healed),
    ('open its pencil again', open_hole_pencil), *[('settle', idle)] * 3,
    *seek('stick', over_property('pb_hole_stick')),
    *click_at('stick'),
    ('it is back on the vesicle', is_stuck(True, 'hole-5-pencil-stuck.png')), ('settle', idle),
    ('press OK', press_ok), *[('settle', idle)] * 4,
    ('closed', closed),
    ('remember its radius', remember_radius),
    ('open its pencil to resize', open_hole_pencil), *[('settle', idle)] * 3,
    ('type 7 nm', resize), *[('settle', idle)] * 3,
    ('it is 7 nm', is_seven_nm),
    ('cancel', press_escape), *[('settle', idle)] * 4,
    ('it is as it was', is_as_it_was),
    ('remove it from its row', delete_from_the_row), ('settle', idle),
]
