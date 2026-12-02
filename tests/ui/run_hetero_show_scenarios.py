"""The Show checkboxes in a protein's pencil, and its ligands, in a real window.

4BV3 imports with its ligands shown, one row each, and its ions and water not.
Its pencil offers Ligands, Ions and Water; each real mouse click on a checkbox
draws that group and lists its row while the dialog is open, a second click
takes it away, and Undo/Redo follow the dialog. One ligand is then renamed and
recolored in its own pencil, hidden, and deleted, with undo after. Chains of 4HHB
are then dragged and deleted with their hemes. The headless checks of the same
features are ``tests/integration/test_hetero_show.py``, ``test_ligands.py`` and
``test_ligands_follow_chain.py``.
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
from proteinblender.operators.keyframe_operators import PROTEINBLENDER_OT_create_keyframe as Keyframe
from proteinblender.operators.visual_edit import PROTEINBLENDER_OT_edit_protein_visuals as Edit

H = g['H']
data = {}
FIELDS = ('show_ligands', 'show_ions', 'show_water')
#: From the mmCIF's HETATM records, by eye: 5 ligands (NAD, APR, OCZ, two GOL),
#: 4 ions (ZN, NA, CL, NO3) and 123 waters.
TEXT = {'show_ligands': 'Ligands (5)', 'show_ions': 'Ions (4)', 'show_water': 'Water (123)'}
#: The ligands by their HETATM residue names and numbers; GOL is there twice.
LIGANDS = ['ligand: NAD', 'ligand: APR', 'ligand: OCZ', 'ligand: GOL A 1397', 'ligand: GOL A 1398']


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
    return [r.name for r in bpy.context.scene.outliner_items
            if r.item_type == 'HETERO' and r.parent_id == data['mid']]


def under_protein(*fields):
    """The rows a protein lists of its own for these pencil ticks: Ions and
    Water. Each ligand is listed under its chain."""
    return [TEXT[f] for f in FIELDS if f in fields and f != 'show_ligands']


def ligand_rows():
    """Each ligand's own row, under its chain: not a puppet's row for it."""
    return {r.name: r for r in bpy.context.scene.outliner_items
            if r.item_type == 'HETERO' and r.parent_id != data['mid']
            and not r.reference_target_id}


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

    for cls in (Edit, EditGroup, Keyframe):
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
    assert list(ligand_rows()) == LIGANDS, list(ligand_rows())
    assert {1392, 1393, 1394, 1397, 1398} <= drawn_res_ids()
    observe()


def imported_is_listed():
    """Taken once the panel has drawn the new rows: right after the import it
    still has the height it had with none."""
    assert list(ligand_rows()) == LIGANDS, list(ligand_rows())
    shot('hetero-show-imported.png')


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
        assert rows() == under_protein(*fields), rows()
        assert list(ligand_rows()) == (LIGANDS if 'show_ligands' in fields else [])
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
        assert rows() == under_protein(*fields), rows()
        with g['ui_override']('VIEW_3D'):
            bpy.ops.ed.undo_push(message='PB UI pencil confirmed')
        shot('hetero-show-closed.png')
    return check


def undo_until_gone():
    for _ in range(2):      # the dialog's own undo step, and the scenario's
        with g['ui_override']('VIEW_3D'):
            assert bpy.ops.ed.undo() == {'FINISHED'}
        H.scene_manager_module().sync_molecule_list_after_undo()
        if rows() == [] and ligand_rows():
            break
    assert rows() == [], rows()
    assert list(ligand_rows()) == LIGANDS, list(ligand_rows())
    assert data['mid'] in H.sm().molecules
    assert not (file_waters() & drawn_res_ids())


def redo_brings_them_back():
    for _ in range(2):
        with g['ui_override']('VIEW_3D'):
            bpy.ops.ed.redo()
        H.scene_manager_module().sync_molecule_list_after_undo()
        if rows() == [TEXT['show_water']]:
            break
    assert rows() == [TEXT['show_water']], rows()
    assert list(ligand_rows()) == LIGANDS, list(ligand_rows())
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


def color_ligand(name, rgb):
    obj = ligand_rows()[name].object_name
    bpy.context.view_layer.update()
    for instance in bpy.context.evaluated_depsgraph_get().object_instances:
        owner = instance.parent.original if instance.is_instance else instance.object.original
        attr = (instance.object.data.attributes.get('Color') if owner.name == obj
                and instance.object.type in ('MESH', 'POINTCLOUD') else None)
        if attr is not None and len(attr.data):
            values = np.zeros(len(attr.data) * 4, dtype=np.float32)
            attr.data.foreach_get('color', values)
            return bool((np.abs(values.reshape(-1, 4)[:, :3] - rgb) < .02).all(axis=1).any())
    return False


def open_ligand_pencil(name):
    def run():
        data.pop('popup', None)
        with g['ui_override']('PROPERTIES'):
            assert bpy.ops.proteinblender.edit_hetero_group(
                'INVOKE_DEFAULT', item_id=ligand_rows()[name].item_id) == {'RUNNING_MODAL'}
    return run


def ligand_pencil_has_a_name():
    dialog = data['dialog']
    assert dialog.new_name == 'ligand: OCZ', dialog.new_name
    drawn = [item.get('draw_string', '') for item in flatten(data['layout'])]
    assert 'Name' in drawn or 'Name:' in drawn, drawn
    dialog.vs_color = (1.0, 0.0, 1.0, 1.0)
    assert color_ligand('ligand: OCZ', (1.0, 0.0, 1.0)), 'the color is not live'
    assert not color_ligand('ligand: NAD', (1.0, 0.0, 1.0)), 'the color reached another ligand'
    dialog.new_name = 'EX-527'
    shot('hetero-ligand-pencil.png')
    return str(drawn)


def ligand_is_renamed():
    assert list(ligand_rows()) == [n if n != 'ligand: OCZ' else 'EX-527' for n in LIGANDS]
    assert color_ligand('EX-527', (1.0, 0.0, 1.0))
    shot('hetero-ligand-renamed.png')


#: The color picked for every ligand at once, in the protein's pencil.
ALL_LIGANDS = (0.0, 0.6, 1.0)
DIFFER = 'Ligands differ in color: pick one to apply it to all.'


def ligands_swatch_says_they_differ():
    """EX-527 is magenta and the rest green: the Ligands swatch says so."""
    drawn = [item.get('draw_string', '') for item in flatten(data['layout'])]
    assert DIFFER in drawn, drawn
    assert pytest_approx(data['dialog'].ligands_color) == pytest_approx(visual_edit.MIXED_COLOR)
    shot('hetero-protein-pencil-ligands-differ.png')
    return str(drawn)


def pick_a_color_for_the_ligands():
    data['dialog'].ligands_color = (*ALL_LIGANDS, 1.0)
    data['popup'].tag_refresh_ui()      # as closing the color picker would
    for name in ligand_rows():
        assert color_ligand(name, ALL_LIGANDS), name


def the_ligands_agree():
    drawn = [item.get('draw_string', '') for item in flatten(data['layout'])]
    assert DIFFER not in drawn, drawn
    shot('hetero-protein-pencil-ligands-colored.png')


def every_ligand_wears_it():
    assert visual_edit.active_dialog() is None, 'the dialog is still open'
    for name, row in ligand_rows().items():
        assert color_ligand(name, ALL_LIGANDS), name
        assert tuple(round(c, 3) for c in row.row_color[:3]) == ALL_LIGANDS, (name, row.row_color[:])


def pytest_approx(values, places=3):
    return tuple(round(v, places) for v in values)


def hide_nad():
    with g['ui_override']('PROPERTIES'):
        assert bpy.ops.proteinblender.toggle_visibility(
            item_id=ligand_rows()['ligand: NAD'].item_id) == {'FINISHED'}
    assert 1392 not in drawn_res_ids()
    assert {1393, 1394, 1397, 1398} <= drawn_res_ids()


def ask_to_delete():
    with g['ui_override']('VIEW_3D'):
        bpy.ops.ed.undo_push(message='PB UI before deleting')
    window = g['active_window']()
    data['at'] = (window.width // 2, window.height // 2)
    window.event_simulate(type='MOUSEMOVE', value='NOTHING', x=data['at'][0], y=data['at'][1])
    with g['ui_override']('PROPERTIES'):
        bpy.ops.proteinblender.delete_ligand(
            'INVOKE_DEFAULT', item_id=ligand_rows()['ligand: APR'].item_id)
    assert 'ligand: APR' in ligand_rows(), 'it was deleted without asking'


def confirm_delete():
    shot('hetero-ligand-delete.png')
    for value in ('PRESS', 'RELEASE'):
        g['active_window']().event_simulate(type='RET', value=value, x=data['at'][0], y=data['at'][1])


def apr_is_gone():
    assert 'ligand: APR' not in ligand_rows() and len(ligand_rows()) == 4
    assert 1393 not in drawn_res_ids() and 1394 in drawn_res_ids()
    shot('hetero-ligand-deleted.png')


def undo_the_delete():
    for _ in range(2):
        with g['ui_override']('VIEW_3D'):
            assert bpy.ops.ed.undo() == {'FINISHED'}
        H.scene_manager_module().sync_molecule_list_after_undo()
        if 'ligand: APR' in ligand_rows():
            break
    assert list(ligand_rows()) == [n if n != 'ligand: OCZ' else 'EX-527' for n in LIGANDS]
    assert 1393 in drawn_res_ids()


def open_keyframes():
    data.pop('popup', None)
    with g['ui_override']('VIEW_3D'):
        assert bpy.ops.proteinblender.create_keyframe('INVOKE_DEFAULT') == {'RUNNING_MODAL'}


def keyframes_list_the_ligands():
    drawn = [item.get('draw_string', '') for item in flatten(data['layout'])]
    assert '4BV3 Ligands' in drawn and 'EX-527' not in drawn, drawn
    # A box's own outline is the one item of an empty one.
    empty = [item for item in flatten(data['layout'])
             if item.get('type') == 'LAYOUT_BOX' and len(item.get('items', [])) < 2]
    assert not empty, 'an empty box is drawn'
    data['dialog'].hetero_folders[0].is_open = True
    data['popup'].tag_refresh_ui()      # as a click on the arrow would


def keyframes_list_each_ligand():
    drawn = [item.get('draw_string', '') for item in flatten(data['layout'])]
    for name in ligand_rows():
        assert name in drawn, (name, drawn)
    shot('hetero-ligand-keyframes.png')


# ---------------------------------------------------------------------------
# Ligands follow their chains: 4HHB, whose HETATM records give each of its four
# chains a heme. Dragged with G, deleted with X, as a user would.
# ---------------------------------------------------------------------------

HEMES = {'A': 'ligand: HEM A 142', 'B': 'ligand: HEM B 148',
         'C': 'ligand: HEM C 142', 'D': 'ligand: HEM D 148'}


def prepare_chains():
    H.reset_scene()
    with g['ui_override']('VIEW_3D'):
        data['mid'] = H.import_local('4hhb.pdb', '4HHB', style='cartoon')
        bpy.ops.object.select_all(action='SELECT')
        bpy.ops.view3d.view_selected(use_all_regions=False)
        bpy.ops.object.select_all(action='DESELECT')
        bpy.ops.ed.undo_push(message='PB UI 4HHB')
    assert set(ligand_rows()) == set(HEMES.values())


def chain_row(chain):
    return next(r for r in bpy.context.scene.outliner_items
                if r.item_type == 'CHAIN' and r.parent_id == data['mid'] and r.name == f'Chain {chain}')


def middle(name):
    """The middle of what is drawn of an object."""
    bpy.context.view_layer.update()
    points = []
    for instance in bpy.context.evaluated_depsgraph_get().object_instances:
        owner = instance.parent if instance.is_instance else instance.object
        attr = getattr(instance.object.data, 'attributes', {}).get('position')
        if owner.original.name == name and attr is not None and len(attr.data):
            co = np.zeros(len(attr.data) * 3, dtype=np.float32)
            attr.data.foreach_get('vector', co)
            matrix = np.array(instance.matrix_world)
            points.append(co.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3])
    return np.concatenate(points).mean(axis=0)


def centers():
    return {name: middle(row.object_name) for name, row in ligand_rows().items()}


def chain_at(chain):
    return middle(chain_row(chain).object_name)


def over_the_viewport():
    window = g['active_window']()
    area = next(a for a in window.screen.areas if a.type == 'VIEW_3D')
    region = next(r for r in area.regions if r.type == 'WINDOW')
    data['at'] = dict(x=region.x + region.width // 2, y=region.y + region.height // 2)
    window.event_simulate(type='MOUSEMOVE', value='NOTHING', **data['at'])


def tap(kind, text=''):
    def run():
        window = g['active_window']()
        # Typed numbers are read from the text, which Blender takes with a press.
        extra = {'unicode': text} if text else {}
        window.event_simulate(type=kind, value='PRESS', **extra, **data['at'])
        window.event_simulate(type=kind, value='RELEASE', **data['at'])
    return run


def drag_along_x(text, kind):
    return [('over the viewport', over_the_viewport), ('settle', idle),
            ('grab', tap('G')), ('settle', idle), ('along X', tap('X')), ('settle', idle),
            ('by ' + text, tap(kind, text)), ('settle', idle), ('confirm', tap('RET')),
            ('settle', idle), ('settle', idle)]


def pick_chain(chain):
    def run():
        with g['ui_override']('VIEW_3D'):
            H.select_only(bpy.data.objects[chain_row(chain).object_name])
            bpy.ops.ed.undo_push(message=f'PB UI chain {chain}')
        data['before'] = centers()
        data['chain_at'] = chain_at(chain)
        data['chains'] = {r.name[-1]: chain_at(r.name[-1]) for r in bpy.context.scene.outliner_items
                          if r.item_type == 'CHAIN' and r.object_name and not r.reference_target_id}
    return run


def pick_kept(chain):
    """Pick another, with where things were as the first one's was noted."""
    def run():
        kept = dict(data)
        pick_chain(chain)()
        data.update(kept)
    return run


def moved_by(chain, distance):
    """The chain has gone ``distance`` along X, its heme with it, no other heme."""
    def run():
        gone = chain_at(chain) - data['chain_at']
        assert np.allclose(gone, (distance, 0, 0), atol=2e-3), gone
        for letter, name in HEMES.items():
            expected = (distance, 0, 0) if letter == chain else (0, 0, 0)
            shift = centers()[name] - data['before'][name]
            assert np.allclose(shift, expected, atol=2e-3), (name, shift)
        shot(f'hetero-chain-moved-{distance}.png')
    return run


def chain_names():
    return [r.name for r in bpy.context.scene.outliner_items
            if r.item_type in ('CHAIN', 'DOMAIN') and not r.reference_target_id]


def masks_match():
    """The protein draws no atom of a chain that is listed, under the name by
    which the next split of that chain looks for what hides it."""
    wrapper = H.sm().molecules[data['mid']]
    nodes = wrapper.object.modifiers['MolecularNodes'].node_group.nodes
    for uid in wrapper.domains:
        for kind in ('Chain', 'Res'):
            assert nodes.get(f'Domain_{kind}_Select_{uid}') is not None, uid


def chains_gone(*chains, capture='hetero-chain-deleted.png'):
    """Gone from the outliner and the viewport with their hemes, and only they."""
    def run():
        left = [c for c in 'ABCD' if c not in chains]
        assert chain_names() == [f'Chain {c}' for c in left], chain_names()
        assert set(ligand_rows()) == {HEMES[c] for c in left}, list(ligand_rows())
        kept = {chain_row(c).object_name for c in left}
        assert {o.name for o in bpy.data.objects if o.name.startswith('Chain ')} == kept
        for c in left:
            assert np.allclose(chain_at(c), data['chains'][c], atol=2e-3), c
        masks_match()
        shot(capture)
    return run


def pick_piece():
    """Chain A split, and the half of it picked that holds its heme."""
    with g['ui_override']('VIEW_3D'):
        assert H.split_domain_from_outliner(data['mid'], 'A', 1, 80) == {'FINISHED'}
        bpy.ops.ed.undo_push(message='PB UI split')
        data['piece'] = bpy.data.objects[ligand_rows()[HEMES['A']].object_name].parent.name
        H.select_only(bpy.data.objects[data['piece']])
        bpy.ops.ed.undo_push(message='PB UI picked a domain')
    data['halves'] = [n for n in chain_names() if n.startswith('Chain A: ')]
    assert len(data['halves']) == 2


def heme_changed_hands():
    assert data['piece'] not in bpy.data.objects
    left = [n for n in chain_names() if n.startswith('Chain A: ')]
    assert len(left) == 1 and left[0] in data['halves']
    all_hemes_are_back()
    assert bpy.data.objects[ligand_rows()[HEMES['A']].object_name].parent.name != data['piece']
    shot('hetero-piece-deleted.png')


def heme_is_handed_back():
    assert [n for n in chain_names() if n.startswith('Chain A: ')] == data['halves']
    all_hemes_are_back()
    assert bpy.data.objects[ligand_rows()[HEMES['A']].object_name].parent.name == data['piece']
    masks_match()


def puppet_rows():
    return [r for r in bpy.context.scene.outliner_items
            if r.item_type == 'PUPPET' and r.controller_object_name]


def make_a_puppet():
    """Of chain D, ticked in the outliner: it ticks its heme, which goes in too."""
    for row in bpy.context.scene.outliner_items:
        row.is_selected = False
    with g['ui_override']('VIEW_3D'):
        assert bpy.ops.proteinblender.outliner_select(item_id=chain_row('D').item_id) == {'FINISHED'}
        assert bpy.ops.proteinblender.create_puppet('EXEC_DEFAULT', puppet_name='P') == {'FINISHED'}
        bpy.ops.ed.undo_push(message='PB UI puppet')
    assert len(puppet_rows()) == 1
    members = set(puppet_rows()[0].puppet_memberships.split(','))
    assert members == {chain_row('D').item_id, ligand_rows()[HEMES['D']].item_id}, members
    data['controller'] = puppet_rows()[0].controller_object_name


def hemes_under_chains():
    """Chain A is split by now: its heme is under the half that holds it."""
    rows = bpy.context.scene.outliner_items
    half = next(r.item_id for r in rows if r.item_type == 'DOMAIN' and r.object_name == data['piece'])
    for letter, heme in HEMES.items():
        holder = half if letter == 'A' else chain_row(letter).item_id
        assert ligand_rows()[heme].parent_id == holder, heme
    shot('hetero-hemes-under-chains.png')


def heme_eye(chain):
    def run():
        with g['ui_override']('VIEW_3D'):
            assert bpy.ops.proteinblender.toggle_visibility(
                item_id=ligand_rows()[HEMES[chain]].item_id) == {'FINISHED'}
            bpy.ops.ed.undo_push(message=f'PB UI eye of heme {chain}')
    return run


def tick_chain(chain):
    def run():
        for row in bpy.context.scene.outliner_items:
            row.is_selected = False
        with g['ui_override']('VIEW_3D'):
            bpy.ops.object.select_all(action='DESELECT')
            assert bpy.ops.proteinblender.outliner_select(item_id=chain_row(chain).item_id) == {'FINISHED'}
            bpy.ops.ed.undo_push(message=f'PB UI ticked chain {chain}')
    return run


def ticked(*names, capture=None):
    """What is ticked in the outliner, once the selection poll has run."""
    def run():
        found = {r.name for r in bpy.context.scene.outliner_items
                 if r.is_selected and not r.reference_target_id and r.item_type != 'PUPPET'}
        assert found == set(names), found
        if capture:
            shot(capture)
    return run


def puppet_of_what_is_ticked():
    with g['ui_override']('VIEW_3D'):
        assert bpy.ops.proteinblender.create_puppet('EXEC_DEFAULT', puppet_name='Q') == {'FINISHED'}
        bpy.ops.ed.undo_push(message='PB UI puppet of what is ticked')
    puppet, = puppet_rows()
    members = set(puppet.puppet_memberships.split(','))
    assert members == {chain_row('B').item_id, ligand_rows()[HEMES['B']].item_id}, members
    data['controller'] = puppet.controller_object_name


def pick_the_controller():
    with g['ui_override']('VIEW_3D'):
        H.select_only(bpy.data.objects[data['controller']])
        bpy.ops.ed.undo_push(message='PB UI picked the controller')
    data['before'] = centers()
    data['chain_at'] = chain_at('B')


def puppet_is(there):
    def run():
        assert len(puppet_rows()) == int(there)
        assert (data['controller'] in bpy.data.objects) == there
    return run


def pick_the_protein():
    with g['ui_override']('VIEW_3D'):
        H.select_only(H.sm().molecules[data['mid']].object)
        bpy.ops.ed.undo_push(message='PB UI picked the protein')


def nothing_is_left():
    assert not H.sm().molecules and not chain_names() and not ligand_rows()
    assert not [o.name for o in bpy.data.objects if o.type == 'MESH']
    shot('hetero-protein-deleted.png')


def undo_last():
    with g['ui_override']('VIEW_3D'):
        assert bpy.ops.ed.undo() == {'FINISHED'}
    H.scene_manager_module().sync_molecule_list_after_undo()


def redo_last():
    with g['ui_override']('VIEW_3D'):
        assert bpy.ops.ed.redo() == {'FINISHED'}
    H.scene_manager_module().sync_molecule_list_after_undo()


def press_x():
    return [('over the viewport', over_the_viewport), ('settle', idle),
            ('X', tap('X')), ('settle', idle), ('settle', idle), ('confirm', tap('RET')),
            *[('settle', idle)] * 3]


def all_hemes_are_back():
    assert set(ligand_rows()) == set(HEMES.values()), list(ligand_rows())
    for name, place in centers().items():
        assert np.allclose(place, data['before'][name], atol=2e-3), name


def delete_chain_row(chain):
    def run():
        with g['ui_override']('VIEW_3D'):
            bpy.ops.ed.undo_push(message='PB UI before deleting a chain')
            assert bpy.ops.molecule.delete_chain(
                molecule_id=data['mid'],
                chain_id=chain_row(chain).item_id.split('_chain_')[-1]) == {'FINISHED'}
            bpy.ops.ed.undo_push(message='PB UI deleted a chain')
    return run


g['steps'][:] = [
    ('workspace', g['setup_morphset_workspace']), ('settle', idle),
    ('import 4BV3: protein and ligands', prepare), ('settle', idle), ('settle', idle),
    ('each ligand is listed', imported_is_listed),
    ('open the pencil', open_pencil), ('settle', idle), ('settle', idle),
    ('it offers the three kinds', offers_the_three),
    ('ligands are ticked', shows('show_ligands', capture='hetero-show-ligands.png')),
    ('seek the checkboxes', seek),
    *click('show_ligands'), ('nothing is ticked', shows(capture='hetero-show-unticked.png')),
    *click('show_ligands'), ('ligands only', shows('show_ligands')),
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
    ('open the pencil of a ligand', open_ligand_pencil('ligand: OCZ')), ('settle', idle), ('settle', idle),
    ('rename and recolor it', ligand_pencil_has_a_name), *[('settle', idle)] * 4,
    ('press OK', press_ok), ('settle', idle), ('settle', idle),
    ('it is renamed', ligand_is_renamed),
    ('open the protein pencil', open_pencil), ('settle', idle), ('settle', idle),
    ('its Ligands swatch says they differ', ligands_swatch_says_they_differ),
    ('pick one color for all of them', pick_a_color_for_the_ligands), *[('settle', idle)] * 3,
    ('the note is gone', the_ligands_agree),
    ('press OK', press_ok), ('settle', idle), ('settle', idle),
    ('every ligand wears it', every_ligand_wears_it),
    ('hide one ligand', hide_nad), ('settle', idle),
    ('ask to delete one', ask_to_delete), ('settle', idle), ('settle', idle),
    ('confirm', confirm_delete), ('settle', idle), ('settle', idle),
    ('only that one is gone', apr_is_gone), ('settle', idle),
    ('undo', undo_the_delete), ('settle', idle),
    ('open Create Keyframe', open_keyframes), ('settle', idle), ('settle', idle),
    ('it lists the ligands together', keyframes_list_the_ligands), *[('settle', idle)] * 3,
    ('and one by one', keyframes_list_each_ligand),
    ('close it', press_ok), ('settle', idle), ('settle', idle),
    ('import 4HHB', prepare_chains), ('settle', idle), ('settle', idle),
    ('pick chain B', pick_chain('B')), ('settle', idle),
    *drag_along_x('1', 'ONE'),
    ('its heme went with it', moved_by('B', 1)),
    ('undo the drag', undo_last), ('settle', idle),
    ('the heme is back with it', moved_by('B', 0)),
    ('pick chain D', pick_chain('D')), ('settle', idle),
    *press_x(),
    ('it leaves the outliner with its heme', chains_gone('D')),
    ('undo', undo_last), ('settle', idle), ('settle', idle),
    ('all four are back', all_hemes_are_back), ('and the chain', chains_gone()),
    ('redo', redo_last), *[('settle', idle)] * 3,
    ('gone again', chains_gone('D')),
    ('pick chain C', pick_kept('C')), ('settle', idle), *press_x(),
    ('both are gone', chains_gone('C', 'D', capture='hetero-two-chains-deleted.png')),
    ('undo', undo_last), *[('settle', idle)] * 3,
    ('one is back', chains_gone('D')),
    ('undo the picking', undo_last), *[('settle', idle)] * 3,
    ('it stays so', chains_gone('D')),
    ('undo', undo_last), *[('settle', idle)] * 3,
    ('all four are back', all_hemes_are_back), ('and the chains', chains_gone()),
    ('make a puppet of chain D', make_a_puppet), ('settle', idle),
    ('pick chain D', pick_chain('D')), ('settle', idle), *press_x(),
    ('the chain is gone', chains_gone('D')), ('and its puppet', puppet_is(False)),
    ('undo', undo_last), *[('settle', idle)] * 3,
    ('the chain is back', chains_gone()), ('and its puppet', puppet_is(True)),
    ('undo the picking', undo_last), ('undo the puppet', undo_last), *[('settle', idle)] * 3,
    ('only the chain is left', puppet_is(False)), ('all four are back', all_hemes_are_back),
    ('delete chain C in the outliner', delete_chain_row('C')), ('settle', idle),
    ('its heme is deleted too', chains_gone('C')),
    ('undo', undo_last), ('settle', idle), ('settle', idle),
    ('all four are back', all_hemes_are_back), ('and the chain', chains_gone()),
    ('pick half of a chain', pick_piece), ('settle', idle), *press_x(),
    ('the other half has its heme', heme_changed_hands),
    ('undo', undo_last), *[('settle', idle)] * 3,
    ('and gives it back', heme_is_handed_back),
    ('pick the protein', pick_the_protein), ('settle', idle), *press_x(),
    ('its chains go with it', nothing_is_left),
    ('undo', undo_last), *[('settle', idle)] * 3,
    ('all of it is back', heme_is_handed_back),
    ('pick chain C', pick_chain('C')), ('settle', idle),
    *drag_along_x('2', 'TWO'),
    ('it follows as before', moved_by('C', 2)),
    ('each heme is listed under its chain', hemes_under_chains),
    ('hide heme B', heme_eye('B')), ('settle', idle),
    ('tick chain B', tick_chain('B')), *[('settle', idle)] * 3,
    ('its hidden heme is ticked with it', ticked('Chain B', HEMES['B'],
                                                 capture='hetero-hidden-heme-ticked.png')),
    ('make a puppet of what is ticked', puppet_of_what_is_ticked), ('settle', idle),
    ('show heme B', heme_eye('B')), *[('settle', idle)] * 3,
    ('it is still ticked', ticked('Chain B', HEMES['B'])),
    ('pick the puppet', pick_the_controller), ('settle', idle),
    *drag_along_x('1', 'ONE'),
    ('the puppet took chain B and its heme', moved_by('B', 1)),
]
