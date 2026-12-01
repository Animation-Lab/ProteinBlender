"""The Show checkboxes in a protein's pencil, clicked in a real window.

4BV3 imports as protein only. Its pencil offers Ligands, Ions and Water; each
real mouse click on a checkbox draws that group and lists its row while the
dialog is open, a second click takes it away, and Undo/Redo follow the dialog.
The headless checks of the same feature are
``tests/integration/test_hetero_show.py``.
"""
import gzip
import runpy
import sys
from pathlib import Path

import bpy
import numpy as np

repo = sys.argv[sys.argv.index('--') + 1]
g = runpy.run_path(str(Path(repo) / 'tests/ui/run_ui_scenarios.py'))
from proteinblender.operators import visual_edit
from proteinblender.operators.hetero_edit import PROTEINBLENDER_OT_edit_hetero_group as EditGroup
from proteinblender.operators.visual_edit import PROTEINBLENDER_OT_edit_protein_visuals as Edit

H = g['H']
data = {}
FIELDS = ('show_ligands', 'show_ions', 'show_water')
#: From the mmCIF's HETATM records, by eye: 5 ligands (NAD, APR, OCZ, two GOL),
#: 4 ions (ZN, NA, CL, NO3) and 123 waters.
TEXT = {'show_ligands': 'Ligands (5)', 'show_ions': 'Ions (4)', 'show_water': 'Water (123)'}


def idle():
    return None


def scale():
    return bpy.context.preferences.system.ui_scale


def shot(name):
    bpy.ops.screen.screenshot(filepath=str(Path(g['report_path']).parent / name))


def flatten(items):
    for item in items:
        yield item
        yield from flatten(item.get('items', []))


def rows():
    return [r.name for r in bpy.context.scene.outliner_items if r.item_type == 'HETERO']


def drawn_res_ids():
    bpy.context.view_layer.update()
    found = set()
    for instance in bpy.context.evaluated_depsgraph_get().object_instances:
        if instance.object.type not in ('MESH', 'POINTCLOUD'):
            continue
        attr = instance.object.data.attributes.get('res_id')
        if attr is None or attr.domain != 'POINT' or not len(attr.data):
            continue
        values = np.zeros(len(attr.data), dtype=np.int32)
        attr.data.foreach_get('value', values)
        found.update(int(v) for v in values)
    return found


def file_waters():
    with gzip.open(H.data_path('4bv3.cif.gz'), 'rt') as handle:
        return {int(line.split()[16]) for line in handle
                if line.startswith('HETATM') and line.split()[5] == 'HOH'}


def observe():
    def patch(cls):
        original = cls.draw

        # Blender calls a draw with exactly (self, context); give it no more.
        def draw(self, context):
            original(self, context)
            data['dialog'] = self
            data['layout'] = self.layout.introspect()
            data['popup'] = getattr(context, 'region_popup', None) or context.region
        cls.draw = draw

    for cls in (Edit, EditGroup):
        patch(cls)


def prepare():
    H.reset_scene()
    with g['ui_override']('VIEW_3D'):
        data['mid'] = H.import_local('4bv3.cif.gz', '4BV3', style='cartoon')
        bpy.ops.object.select_all(action='SELECT')
        bpy.ops.view3d.view_selected(use_all_regions=False)
        bpy.ops.object.select_all(action='DESELECT')
        bpy.ops.ed.undo_push(message='PB UI imported')
    assert rows() == [], rows()
    shot('hetero-show-imported.png')
    observe()


def open_pencil():
    data.pop('popup', None)
    window = g['active_window']()
    window.event_simulate(type='MOUSEMOVE', value='NOTHING',
                          x=window.width // 2, y=window.height // 2)
    with g['ui_override']('PROPERTIES'):
        assert bpy.ops.proteinblender.edit_protein_visuals(
            'INVOKE_DEFAULT', item_id=data['mid']) == {'RUNNING_MODAL'}


def offers_the_three():
    drawn = [item.get('draw_string', '') for item in flatten(data['layout'])]
    for field in FIELDS:
        assert TEXT[field] in drawn, (TEXT[field], drawn)
    return str(drawn)


def over_dialog_setting(window, popup):
    """Whether the cursor is on one of the dialog's own settings (see
    ``run_feedback_scenarios.py``)."""
    with bpy.context.temp_override(window=window, screen=window.screen, region=popup):
        return bpy.ops.ui.reset_default_button.poll() and bpy.context.property is None


def seek():
    """Walk the cursor up the dialog: the first stretch of settings from the
    bottom is the three Show checkboxes, one row each."""
    popup, window = data['popup'], g['active_window']()
    walk = data.setdefault('walk', {'at': None, 'first': None, 'last': None})
    if walk['at'] is None:
        walk['x'] = round(popup.x + 40 * scale())
        walk['at'] = popup.y + 2
    elif over_dialog_setting(window, popup):
        walk['first'] = walk['first'] if walk['first'] is not None else walk['at']
        walk['last'] = walk['at']
    elif walk['first'] is not None:
        data.pop('walk')
        row = (walk['last'] - walk['first']) / 3
        assert 16 * scale() < row < 26 * scale(), (
            'the three checkboxes were not found', walk, scale())
        for index, field in enumerate(reversed(FIELDS)):
            data[field] = (walk['x'], round(walk['first'] + row * (index + .5)))
        return str({field: data[field] for field in FIELDS})
    assert walk['at'] < popup.y + popup.height, ('no setting found', walk)
    walk['at'] += 2

    def hover():
        window.event_simulate(type='MOUSEMOVE', value='NOTHING', x=walk['x'], y=round(walk['at']))
    g['steps'][:0] = [('hover', hover), ('settle', idle), ('seek the checkboxes', seek)]


def click(field):
    """Spread over ticks: a popup button has to be hovered before the press."""
    def mouse(kind, value):
        def send():
            x, y = data[field]
            g['active_window']().event_simulate(type=kind, value=value, x=x, y=y)
        return send
    return [(f'hover {field}', mouse('MOUSEMOVE', 'NOTHING')), ('settle', idle),
            (f'press {field}', mouse('LEFTMOUSE', 'PRESS')), ('settle', idle),
            (f'release {field}', mouse('LEFTMOUSE', 'RELEASE')), ('settle', idle), ('settle', idle)]


def shows(*fields, capture=None):
    def check():
        assert [getattr(data['dialog'], f) for f in FIELDS] == [f in fields for f in FIELDS]
        assert rows() == [TEXT[f] for f in FIELDS if f in fields], rows()
        assert (file_waters() <= drawn_res_ids()) == ('show_water' in fields)
        if capture:
            shot(capture)
        return str(rows())
    return check


def press_ok():
    popup, window = data['popup'], g['active_window']()
    x, y = round(popup.x + popup.width / 2), round(popup.y + popup.height - 14 * scale())
    for value in ('PRESS', 'RELEASE'):
        window.event_simulate(type='RET', value=value, x=x, y=y)


def closed_with(*fields):
    def check():
        assert visual_edit.active_dialog() is None, 'the dialog is still open'
        assert rows() == [TEXT[f] for f in FIELDS if f in fields], rows()
        with g['ui_override']('VIEW_3D'):
            bpy.ops.ed.undo_push(message='PB UI pencil confirmed')
        shot('hetero-show-closed.png')
    return check


def undo_until_gone():
    for _ in range(2):      # the dialog's own undo step, and the scenario's
        with g['ui_override']('VIEW_3D'):
            assert bpy.ops.ed.undo() == {'FINISHED'}
        H.scene_manager_module().sync_molecule_list_after_undo()
        if not rows():
            break
    assert rows() == [], rows()
    assert data['mid'] in H.sm().molecules
    assert not (file_waters() & drawn_res_ids())


def redo_brings_them_back():
    for _ in range(2):
        with g['ui_override']('VIEW_3D'):
            bpy.ops.ed.redo()
        H.scene_manager_module().sync_molecule_list_after_undo()
        if rows():
            break
    assert rows() == [TEXT['show_ligands'], TEXT['show_water']], rows()
    assert file_waters() <= drawn_res_ids()


def water_row():
    return next(r for r in bpy.context.scene.outliner_items if r.name == TEXT['show_water'])


def water_colors():
    bpy.context.view_layer.update()
    found = set()
    for instance in bpy.context.evaluated_depsgraph_get().object_instances:
        owner = instance.parent.original if instance.is_instance else instance.object.original
        attr = (instance.object.data.attributes.get('Color')
                if owner.name == water_row().object_name
                and instance.object.type in ('MESH', 'POINTCLOUD') else None)
        if attr is not None and len(attr.data):
            values = np.zeros(len(attr.data) * 4, dtype=np.float32)
            attr.data.foreach_get('color', values)
            found.update(map(tuple, np.unique(np.round(values.reshape(-1, 4)[:, :3], 2), axis=0)))
    return found


def drawn_in_its_swatch(capture):
    def check():
        swatch = tuple(round(float(c), 2) for c in water_row().row_color[:3])
        drawn = water_colors()
        assert len(drawn) == 1, drawn
        np.testing.assert_allclose(next(iter(drawn)), swatch, atol=0.02)
        shot(capture)
        return f'{swatch}'
    return check


def color_the_viewport():
    """Solid shading draws every material grey; this shows the atoms' colors."""
    for area in g['active_window']().screen.areas:
        if area.type == 'VIEW_3D':
            area.spaces.active.shading.type = 'MATERIAL'


def pick_red():
    water_row().row_color = (1.0, 0.0, 0.0, 1.0)


def open_water_pencil():
    data.pop('popup', None)
    with g['ui_override']('PROPERTIES'):
        assert bpy.ops.proteinblender.edit_hetero_group(
            'INVOKE_DEFAULT', item_id=water_row().item_id) == {'RUNNING_MODAL'}


def water_pencil_offers_one_color():
    """Every water atom is oxygen: there are no elements to tell apart."""
    drawn = [item.get('draw_string', '') for item in flatten(data['layout'])]
    assert 'Color' in drawn and 'Carbon Color' not in drawn, drawn
    assert 'Color by Element' not in drawn, drawn
    np.testing.assert_allclose(data['dialog'].vs_color[:3], (1.0, 0.0, 0.0), atol=0.01)
    shot('hetero-show-water-pencil.png')
    data['dialog'].vs_color = (1.0, 1.0, 0.0, 1.0)
    return str(drawn)


g['steps'][:] = [
    ('workspace', g['setup_morphset_workspace']), ('settle', idle),
    ('import 4BV3: protein only', prepare), ('settle', idle),
    ('open the pencil', open_pencil), ('settle', idle), ('settle', idle),
    ('it offers the three kinds', offers_the_three),
    ('nothing is ticked', shows(capture='hetero-show-unticked.png')),
    ('seek the checkboxes', seek),
    *click('show_ligands'), ('ligands only', shows('show_ligands', capture='hetero-show-ligands.png')),
    *click('show_ions'), ('ligands and ions', shows('show_ligands', 'show_ions')),
    *click('show_water'), ('all three', shows(*FIELDS, capture='hetero-show-all.png')),
    *click('show_ions'), ('ions taken away', shows('show_ligands', 'show_water')),
    ('press OK', press_ok), ('settle', idle), ('settle', idle),
    ('closed', closed_with('show_ligands', 'show_water')), ('settle', idle),
    ('undo', undo_until_gone), ('settle', idle),
    ('redo', redo_brings_them_back), ('settle', idle),
    ('reopen the pencil', open_pencil), ('settle', idle), ('settle', idle),
    ('it remembers the ticks', shows('show_ligands', 'show_water', capture='hetero-show-reopened.png')),
    ('press OK without a change', press_ok), ('settle', idle), ('settle', idle),
    ('nothing changed', closed_with('show_ligands', 'show_water')),
    ('material preview', color_the_viewport), *[('settle', idle)] * 12,
    ('water is drawn in its swatch', drawn_in_its_swatch('hetero-show-water-color.png')),
    ('pick red in the outliner', pick_red), *[('settle', idle)] * 4,
    ('water follows the pick', drawn_in_its_swatch('hetero-show-water-red.png')),
    ('open the water pencil', open_water_pencil), ('settle', idle), ('settle', idle),
    ('the pencil offers one color', water_pencil_offers_one_color), *[('settle', idle)] * 4,
    ('press OK', press_ok), ('settle', idle), ('settle', idle),
    ('water follows the pencil', drawn_in_its_swatch('hetero-show-water-yellow.png')),
]
