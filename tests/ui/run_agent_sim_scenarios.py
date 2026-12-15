"""Foreground Blender UI scenarios for the Agent-Based Simulation subsystem.

Drives real windowed Blender 5.2 through four end-to-end UI scenarios:
1. ``S1_panel_and_agent_brains_workspace`` — ``PB_PT_agent_simulation`` draws
   with valid icons (no ``FORCE_BROWNIAN``), zero-selection ``create_simulation``
   auto-includes ADK, and the ``Agent Brains`` 4-editor workspace builds,
   switches back to ``Protein Blender``, and re-opens canonically.
2. ``S2_brain_add_menu_cycle_repair_and_test_puppet`` — ``NODE_MT_add`` exposes
   all 8 PB node types only in ``PBBrainTree`` (never ``ShaderNodeTree``),
   wiring a cycle auto-converts to ``PBNodeBackTo`` on the real timer loop, and
   ``pb_sim.test_on_puppet`` respects unwired Fail branches and restores
   template transforms on ``STOP``.
3. ``S3_dock_edit_banner_overlay_and_whole_protein`` — loads real EcoRV
   (1RVA/1RVC), enters transactional 3D Dock Edit on ``ES``, verifies
   ``PB_PT_dock_edit_banner``, ``VIEW3D_HT_header`` Save/Cancel escape hatch,
   Blender 5.2 GPU overlay draw pass, DP2 ``Move: Whole Protein`` selection
   redirection + rigid dimer translation, ``PREVIEW_WORST``, and full rollback
   on ``CANCEL``.
4. ``S4_baked_simulation_outliner_and_event_nav`` — bakes a 40-frame EcoRV
   simulation, verifies DP1 PB Outliner ``Simulation`` + per-cast rows while
   ``scene.outliner_items`` stays strictly molecular, toggles per-cast viewport
   and render visibility, tests ``pb_sim.follow_agent`` child-to-root mapping
   and ``pb_sim.event_nav`` (``NEXT``/``PREV``) node highlighting, and verifies
   clean ``pb_sim.clear`` teardown.
"""
import logging
import runpy
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector

repo = sys.argv[sys.argv.index('--') + 1]
g = runpy.run_path(str(Path(repo) / 'tests/ui/run_ui_scenarios.py'))
H = g['H']

folder = Path(g['report_path']).parent
data = {}

EXPECTED_PB_NODES = {
    'PBNodePose',
    'PBNodeWait',
    'PBNodeProximity',
    'PBNodeChance',
    'PBNodeBind',
    'PBNodeReact',
    'PBNodeRelease',
    'PBNodeBackTo',
}


def idle():
    return None


def capture(name):
    path = folder / name
    bpy.ops.screen.screenshot(filepath=str(path))
    assert path.is_file() and path.stat().st_size > 0, f'screenshot missing: {path}'
    return str(path)


def flatten_layout(items):
    """Yield every dict item from ``UILayout.introspect()`` depth-first."""
    if isinstance(items, dict):
        yield items
        for sub in items.get('items', ()):
            yield from flatten_layout(sub)
    elif isinstance(items, (list, tuple)):
        for item in items:
            yield from flatten_layout(item)


def layout_strings(introspected):
    """All non-empty ``draw_string`` labels / operator strings in an introspected layout."""
    out = []
    for item in flatten_layout(introspected):
        text = item.get('draw_string', '')
        if text:
            out.append(text)
    return out


def tag_all_areas():
    window = g['active_window']()
    if window is not None and window.screen is not None:
        for area in window.screen.areas:
            area.tag_redraw()


def area_override(area_type):
    """Context override targeting an existing area of ``area_type`` without mutating layout."""
    window = g['active_window']()
    assert window is not None and window.screen is not None, 'no foreground window/screen'
    area = next((a for a in window.screen.areas if a.type == area_type), None)
    assert area is not None, f'no {area_type} area in workspace {window.workspace.name!r}'
    region = next((r for r in area.regions if r.type == 'WINDOW'), None)
    assert region is not None, f'{area_type} area has no WINDOW region'
    return bpy.context.temp_override(window=window, screen=window.screen, area=area, region=region)


def press_escape():
    window = g['active_window']()
    window.event_simulate(type='ESC', value='PRESS')
    window.event_simulate(type='ESC', value='RELEASE')


def matrix_max_diff(a, b):
    return max(abs(a[r][c] - b[r][c]) for r in range(4) for c in range(4))


def frame_viewport(objects=None, shading='MATERIAL'):
    """Frame ``objects`` (or all visible scene objects) cleanly in the 3D Viewport."""
    window = g['active_window']()
    area = next((a for a in window.screen.areas if a.type == 'VIEW_3D'), None)
    if area is None:
        return
    space = area.spaces.active
    space.shading.type = shading
    space.overlay.show_overlays = True
    prev_sel = [o.name for o in bpy.context.selected_objects]
    prev_active = bpy.context.view_layer.objects.active.name if bpy.context.view_layer.objects.active else None
    try:
        with area_override('VIEW_3D'):
            bpy.ops.object.select_all(action='DESELECT')
            targets = objects if objects is not None else [
                o for o in bpy.context.view_layer.objects if o.visible_get()
            ]
            for obj in targets:
                if obj is not None and obj.name in bpy.context.view_layer.objects:
                    obj.select_set(True)
            if targets:
                bpy.ops.view3d.view_selected(use_all_regions=False)
            else:
                bpy.ops.view3d.view_all(center=True)
    finally:
        with area_override('VIEW_3D'):
            bpy.ops.object.select_all(action='DESELECT')
            for name in prev_sel:
                obj = bpy.data.objects.get(name)
                if obj is not None and obj.name in bpy.context.view_layer.objects:
                    obj.select_set(True)
            act = bpy.data.objects.get(prev_active) if prev_active else None
            if act is not None and act.name in bpy.context.view_layer.objects:
                bpy.context.view_layer.objects.active = act
    area.tag_redraw()


def frame_brain_editor():
    """Fit all nodes into view inside the Brain Editor."""
    window = g['active_window']()
    area = next((a for a in window.screen.areas if a.type == 'NODE_EDITOR'), None)
    if area is None:
        return
    try:
        with area_override('NODE_EDITOR'):
            bpy.ops.node.view_all()
    except Exception:
        pass
    area.tag_redraw()


def wait_for(label, predicate, max_ticks=60):
    """Yield timer ticks until ``predicate()`` returns True (bounded)."""
    state = {'ticks': 0}

    def poll():
        if predicate():
            return f'{label} ready after {state["ticks"]} tick(s)'
        state['ticks'] += 1
        assert state['ticks'] <= max_ticks, f'Timed out waiting for {label} after {max_ticks} ticks'
        g['steps'][:0] = [(f'wait {label}', poll)]
        return None

    return [(f'wait {label}', poll)]


def assert_canonical_agent_brains():
    """Verify active workspace is ``Agent Brains`` with all 4 canonical areas."""
    from proteinblender.agent_sim import workspace

    window = g['active_window']()
    assert window.workspace is not None and window.workspace.name == workspace.WORKSPACE_NAME, (
        f'Expected workspace {workspace.WORKSPACE_NAME!r}, got {getattr(window.workspace, "name", None)!r}'
    )
    assert workspace.pending_build_count() == 0, f'build still pending: {workspace.pending_build_count()}'
    screen = window.screen
    areas = list(screen.areas)
    types = sorted(a.type for a in areas)
    assert types == workspace.CANONICAL_TYPES, f'Unexpected Agent Brains areas: {types}'

    for area in areas:
        assert area.width > 1 and area.height > 1, f'Area {area.type} not sized: {area.width}x{area.height}'
        space = area.spaces.active
        if area.type == 'PROPERTIES':
            assert space.context == 'SCENE', f'Properties context={space.context!r}, expected SCENE'
        elif area.type == 'NODE_EDITOR':
            assert space.tree_type == 'PBBrainTree', f'Node Editor tree_type={space.tree_type!r}'
            assert space.node_tree is not None and space.node_tree.bl_idname == 'PBBrainTree', (
                f'Node Editor node_tree={space.node_tree!r}'
            )
        elif area.type == 'DOPESHEET_EDITOR':
            assert space.mode == 'TIMELINE', f'Dope Sheet mode={space.mode!r}, expected TIMELINE'

    assert workspace.is_agent_brains_canonical(window, screen, strict=True)
    return f'Agent Brains canonical: {types}'


# ===========================================================================
# S1: PB_PT_agent_simulation panel, zero-selection ADK cast, Agent Brains WS
# ===========================================================================

def s1_install_panel_observer():
    from proteinblender.agent_sim import panels

    H.reset_scene()
    assert panels.SIM_ICON != 'FORCE_BROWNIAN', 'FORCE_BROWNIAN must be completely removed'
    valid_icons = set(bpy.types.UILayout.bl_rna.functions['label'].parameters['icon'].enum_items.keys())
    assert panels.SIM_ICON in valid_icons, f'Invalid SIM_ICON: {panels.SIM_ICON!r}'
    assert 'FORCE_BROWNIAN' not in valid_icons or panels.SIM_ICON != 'FORCE_BROWNIAN'

    cls = panels.PB_PT_agent_simulation
    assert getattr(cls, 'is_registered', False), 'PB_PT_agent_simulation is not registered'
    data['s1_panel_orig_draw'] = cls.draw
    data['s1_panel_draws'] = []

    def observed_draw(self, context):
        data['s1_panel_orig_draw'](self, context)
        data['s1_panel_draws'].append(self.layout.introspect())

    cls.draw = observed_draw
    with g['protein_workspace_override']():
        assert cls.poll(bpy.context), 'PB_PT_agent_simulation.poll returned False'
        assert bpy.ops.pb_sim.create_simulation.poll(), 'pb_sim.create_simulation.poll returned False'
        bpy.context.area.tag_redraw()
    return f'SIM_ICON={panels.SIM_ICON!r} verified; observing PB_PT_agent_simulation.draw'


def s1_verify_panel_drew_and_create_adk():
    from proteinblender.agent_sim import panels, props

    cls = panels.PB_PT_agent_simulation
    orig = data.pop('s1_panel_orig_draw', None)
    try:
        assert data['s1_panel_draws'], 'PB_PT_agent_simulation.draw did not run in Scene Properties'
        drawn_text = layout_strings(data['s1_panel_draws'][-1])
        raw = str(data['s1_panel_draws'][-1])
        assert 'FORCE_BROWNIAN' not in raw, 'FORCE_BROWNIAN appeared in panel layout'
        assert 'Create Agent Simulation' in drawn_text or 'pb_sim.create_simulation' in raw, (
            f'Create Agent Simulation button missing from panel layout: {drawn_text}'
        )
    finally:
        if orig is not None:
            cls.draw = orig

    # Import 4ake.pdb offline from tests/data/ via public import operator.
    with g['ui_override']('VIEW_3D'):
        mid = H.import_local('4ake.pdb', 'ADK_4AKE', style='cartoon')
    H.scene_manager_module().build_outliner_hierarchy(bpy.context)
    scene = bpy.context.scene
    chains = [r for r in scene.outliner_items if r.item_type == 'CHAIN' and r.parent_id == mid]
    assert chains, f'4AKE imported with no chains: {[(r.item_type, r.name) for r in scene.outliner_items]}'

    # Create ADK puppet from Chain A.
    for row in scene.outliner_items:
        row.is_selected = (row.item_id == chains[0].item_id)
    with g['protein_workspace_override']():
        assert bpy.ops.proteinblender.create_puppet('EXEC_DEFAULT', puppet_name='ADK') == {'FINISHED'}

    adk_puppets = [r for r in scene.outliner_items if r.item_type == 'PUPPET' and r.name == 'ADK']
    assert len(adk_puppets) == 1, f'Expected ADK puppet, got {[r.name for r in scene.outliner_items]}'
    data['s1_adk_pid'] = str(adk_puppets[0].item_id)

    # Ensure NOTHING is selected in either the Outliner or 3D Viewport.
    for row in scene.outliner_items:
        row.is_selected = False
    with area_override('VIEW_3D'):
        bpy.ops.object.select_all(action='DESELECT')
        bpy.context.view_layer.objects.active = None
    assert len(bpy.context.selected_objects) == 0, bpy.context.selected_objects
    assert not any(r.is_selected for r in scene.outliner_items)

    # Create simulation with nothing selected -> must auto-include ADK.
    with g['protein_workspace_override']():
        assert bpy.ops.pb_sim.create_simulation('EXEC_DEFAULT') == {'FINISHED'}

    s = props.settings(scene)
    assert s.created is True, 'pb_agent_sim.created was not set'
    assert s.box is not None, 'Simulation Box was not created'
    assert len(s.cast) == 1, f'Expected 1 auto-included cast member, got {len(s.cast)}'
    assert s.cast[0].name == 'ADK' and s.cast[0].puppet_id == data['s1_adk_pid'], (
        s.cast[0].name, s.cast[0].puppet_id, data['s1_adk_pid']
    )
    data['s1_adk_uid'] = int(s.cast[0].uid)
    return f'Panel drew cleanly; ADK auto-added to cast (uid={data["s1_adk_uid"]})'


def s1_open_brain_editor():
    with g['protein_workspace_override']():
        assert bpy.ops.pb_sim.open_brain_editor('EXEC_DEFAULT') == {'FINISHED'}
    return 'Invoked pb_sim.open_brain_editor'


def s1_is_agent_brains_ready():
    from proteinblender.agent_sim import workspace

    window = g['active_window']()
    return (
        workspace.pending_build_count() == 0
        and window is not None
        and window.workspace is not None
        and window.workspace.name == workspace.WORKSPACE_NAME
        and workspace.is_agent_brains_canonical(window, window.screen, strict=True)
    )


def s1_frame_and_verify_agent_brains():
    detail = assert_canonical_agent_brains()
    frame_viewport(shading='MATERIAL')
    frame_brain_editor()
    tag_all_areas()
    return detail


def s1_capture_workspace_shot():
    return capture('01_agent_brains_workspace.png')


def s1_return_to_pb_workspace():
    with area_override('NODE_EDITOR'):
        assert bpy.ops.pb_sim.return_to_pb_workspace('EXEC_DEFAULT') == {'FINISHED'}
    return 'Invoked pb_sim.return_to_pb_workspace'


def s1_is_pb_workspace_active():
    from proteinblender.agent_sim import workspace

    window = g['active_window']()
    return (
        window is not None
        and window.workspace is not None
        and window.workspace.name == workspace.PB_WORKSPACE_NAME
    )


def s1_verify_pb_and_reopen_agent_brains():
    window = g['active_window']()
    assert window.workspace.name == 'Protein Blender', window.workspace.name
    area_types = [a.type for a in window.screen.areas]
    assert 'VIEW_3D' in area_types and 'PROPERTIES' in area_types, area_types
    assert 'OUTLINER' not in area_types, f'Stock Outliner crept into Protein Blender: {area_types}'
    with g['protein_workspace_override']():
        assert bpy.ops.pb_sim.open_brain_editor('EXEC_DEFAULT') == {'FINISHED'}
    return 'Returned cleanly to Protein Blender and re-opened Agent Brains'


# ===========================================================================
# S2: NODE_MT_add scoping, cycle -> BackTo auto-repair, Test on Puppet
# ===========================================================================

class _RecordingOp:
    def __init__(self, op_id, text, icon):
        self.op_id = op_id
        self.text = text
        self.icon = icon
        self.type = None
        self.use_transform = None


class _RecordingLayout:
    def __init__(self):
        self.ops = []
        self.separators = 0

    def separator(self):
        self.separators += 1

    def operator(self, op_id, text='', icon='NONE'):
        op = _RecordingOp(op_id, text, icon)
        self.ops.append(op)
        return op


def s2_open_add_menu_in_brain():
    from proteinblender.agent_sim import brain_tree

    data['s2_add_draws_brain'] = []

    def observe_brain_add(self, context):
        data['s2_add_draws_brain'].append(self.layout.introspect())

    data['s2_add_observer'] = observe_brain_add
    bpy.types.NODE_MT_add.append(observe_brain_add)

    with area_override('NODE_EDITOR'):
        assert bpy.context.space_data.tree_type == 'PBBrainTree'
        # Direct callback verification against the real PBBrainTree context:
        rec = _RecordingLayout()
        dummy = type('DummyMenu', (), {'layout': rec})()
        brain_tree._draw_add_menu(dummy, bpy.context)
        added_types = {op.type for op in rec.ops if op.op_id == 'node.add_node'}
        assert added_types == EXPECTED_PB_NODES, (
            f'PBBrainTree NODE_MT_add mismatch: got {sorted(added_types)}, expected {sorted(EXPECTED_PB_NODES)}'
        )
        # Also open the real Blender NODE_MT_add popup so Blender draws every icon/operator live.
        bpy.ops.wm.call_menu('INVOKE_DEFAULT', name='NODE_MT_add')
    return f'Opened NODE_MT_add in PBBrainTree ({len(added_types)} node types)'


def s2_check_brain_menu_and_open_shader_menu():
    from proteinblender.agent_sim import brain_tree

    press_escape()
    obs = data.pop('s2_add_observer', None)
    if obs is not None:
        try:
            bpy.types.NODE_MT_add.remove(obs)
        except Exception:
            pass

    assert data['s2_add_draws_brain'], 'NODE_MT_add did not draw in PBBrainTree'
    brain_labels = set(layout_strings(data['s2_add_draws_brain'][-1]))
    for _heading, entries in brain_tree.ADD_MENU:
        for _idname, label, _icon in entries:
            assert label in brain_labels, f'Label {label!r} missing from live NODE_MT_add: {sorted(brain_labels)}'

    # Save current Brain tree name, temporarily switch NODE_EDITOR to ShaderNodeTree.
    window = g['active_window']()
    node_area = next(a for a in window.screen.areas if a.type == 'NODE_EDITOR')
    data['s2_saved_tree_name'] = node_area.spaces.active.node_tree.name

    tmp_shader = bpy.data.node_groups.new('__pb_ui_tmp_shader', 'ShaderNodeTree')
    data['s2_tmp_shader_name'] = tmp_shader.name

    data['s2_add_draws_shader'] = []

    def observe_shader_add(self, context):
        data['s2_add_draws_shader'].append(self.layout.introspect())

    data['s2_shader_observer'] = observe_shader_add
    bpy.types.NODE_MT_add.append(observe_shader_add)

    with area_override('NODE_EDITOR'):
        node_area.ui_type = 'ShaderNodeTree'
        node_area.spaces.active.node_tree = tmp_shader
        assert bpy.context.space_data.tree_type == 'ShaderNodeTree'
        rec = _RecordingLayout()
        dummy = type('DummyMenu', (), {'layout': rec})()
        brain_tree._draw_add_menu(dummy, bpy.context)
        assert not rec.ops, f'_draw_add_menu emitted ops inside ShaderNodeTree: {[o.type for o in rec.ops]}'
        bpy.ops.wm.call_menu('INVOKE_DEFAULT', name='NODE_MT_add')
    return 'Verified PBBrainTree NODE_MT_add; opened NODE_MT_add in ShaderNodeTree'


def s2_verify_shader_menu_and_restore_brain():
    press_escape()
    obs = data.pop('s2_shader_observer', None)
    if obs is not None:
        try:
            bpy.types.NODE_MT_add.remove(obs)
        except Exception:
            pass

    assert data['s2_add_draws_shader'], 'NODE_MT_add did not draw in ShaderNodeTree'
    shader_raw = str(data['s2_add_draws_shader'][-1])
    for idname in EXPECTED_PB_NODES:
        assert idname not in shader_raw, f'PB node {idname} leaked into ShaderNodeTree NODE_MT_add'
    shader_labels = set(layout_strings(data['s2_add_draws_shader'][-1]))
    for unique_label in ('Check Proximity & Orientation', 'Check Chance', 'Back To'):
        assert unique_label not in shader_labels, (
            f'PB label {unique_label!r} leaked into ShaderNodeTree NODE_MT_add'
        )

    # Restore NODE_EDITOR back to PBBrainTree and remove temp shader tree.
    window = g['active_window']()
    node_area = next(a for a in window.screen.areas if a.type == 'NODE_EDITOR')
    with area_override('NODE_EDITOR'):
        node_area.ui_type = 'PBBrainTree'
        tree = bpy.data.node_groups.get(data['s2_saved_tree_name'])
        assert tree is not None, 'Saved ADK brain tree disappeared'
        node_area.spaces.active.node_tree = tree
    tmp = bpy.data.node_groups.get(data.pop('s2_tmp_shader_name', ''))
    if tmp is not None:
        bpy.data.node_groups.remove(tmp)
    return 'Confirmed all 8 PB nodes are exclusive to PBBrainTree and absent from ShaderNodeTree'


def s2_wire_cycle_for_auto_repair():
    from proteinblender.agent_sim import geometry, props

    scene = bpy.context.scene
    s = props.settings(scene)
    adk_pid = data['s1_adk_pid']
    adk_cast = props.cast_by_uid(scene, data['s1_adk_uid'])
    assert adk_cast is not None and adk_cast.brain is not None
    tree = adk_cast.brain

    # Capture a second shifted pose for ADK so Pose A != Pose B (and later Test on Puppet moves ADK).
    geometry.backfill_pose_uids(scene)
    poses_before = geometry.poses_for_puppet(scene, adk_pid)
    assert poses_before, 'ADK should already have a Free pose'
    pose_a_uid = str(poses_before[0].uid)

    ctrl = geometry.find_puppet_controller(scene, adk_pid)
    assert ctrl is not None, 'ADK controller not found'
    orig_basis = ctrl.matrix_basis.copy()
    orig_world = ctrl.matrix_world.copy()
    try:
        ctrl.location = ctrl.location + Vector((0.65, 0.0, 0.0))
        bpy.context.view_layer.update()
        with area_override('PROPERTIES'):
            assert bpy.ops.proteinblender.create_pose(
                'EXEC_DEFAULT', pose_name='ADK Shifted', puppet_ids=adk_pid
            ) == {'FINISHED'}
    finally:
        ctrl.matrix_basis = orig_basis
        bpy.context.view_layer.update()
    assert matrix_max_diff(ctrl.matrix_world, orig_world) < 1e-5

    geometry.backfill_pose_uids(scene)
    pose_b = next((p for p in scene.pose_library if p.name == 'ADK Shifted'), None)
    assert pose_b is not None and pose_b.uid, 'ADK Shifted pose missing UID'
    pose_b_uid = str(pose_b.uid)
    data['s2_pose_a_uid'] = pose_a_uid
    data['s2_pose_b_uid'] = pose_b_uid

    # Build Pose A -> Wait -> Pose B -> Pose A cycle.
    for n in list(tree.nodes):
        tree.nodes.remove(n)

    n_a = tree.nodes.new('PBNodePose')
    n_a.location = (0.0, 0.0)
    n_a.label = 'Pose A'
    n_a.pose_uid = pose_a_uid
    n_a.start_here = True
    a_name = n_a.name

    n_w = tree.nodes.new('PBNodeWait')
    n_w.location = (280.0, 0.0)
    assert n_w.wait_mode == 'RANDOM' and (n_w.wait_min_frames, n_w.wait_max_frames) == (1, 40)
    n_w.wait_max_frames = 10
    w_name = n_w.name

    n_b = tree.nodes.new('PBNodePose')
    n_b.location = (560.0, 0.0)
    n_b.label = 'Pose B'
    n_b.pose_uid = pose_b_uid
    n_b.start_here = False
    b_name = n_b.name

    pose_a = tree.nodes[a_name]
    wait_n = tree.nodes[w_name]
    pose_b = tree.nodes[b_name]
    assert pose_a.node_id, 'Pose A should have a stable node_id'
    data['s2_cycle_names'] = (a_name, w_name, b_name)
    data['s2_pose_a_id'] = str(pose_a.node_id)

    tree.links.new(pose_a.outputs['Next'], wait_n.inputs['In'])
    tree.links.new(wait_n.outputs['Then'], pose_b.inputs['In'])
    tree.links.new(pose_b.outputs['Next'], pose_a.inputs['In'])
    # Trigger Blender's PBBrainTree.update() -> real one-shot timer running fix_tree().
    tree.update()
    return f'Wired cycle Pose A ({data["s2_pose_a_id"]}) -> Wait -> Pose B -> Pose A'


def s2_verify_cycle_converted_to_back_to():
    from proteinblender.agent_sim import props

    scene = bpy.context.scene
    adk_cast = props.cast_by_uid(scene, data['s1_adk_uid'])
    tree = adk_cast.brain
    a_name, _w_name, b_name = data['s2_cycle_names']
    pose_a_id = data['s2_pose_a_id']

    direct_back = [
        lk for lk in tree.links
        if lk.from_node.name == b_name and lk.to_node.name == a_name
    ]
    assert not direct_back, 'Backward Pose B -> Pose A wire was not removed by fix_tree timer'

    back_nodes = [n for n in tree.nodes if n.bl_idname == 'PBNodeBackTo']
    assert len(back_nodes) == 1, f'Expected 1 PBNodeBackTo node, got {len(back_nodes)}'
    back = back_nodes[0]
    assert back.target_node_id == pose_a_id, (
        f'BackTo target_node_id={back.target_node_id!r}, expected Pose A node_id {pose_a_id!r}'
    )
    wired_to_back = [
        lk for lk in tree.links
        if lk.from_node.name == b_name and lk.to_node.name == back.name
    ]
    assert len(wired_to_back) == 1, 'Pose B output was not wired into the generated PBNodeBackTo'
    return f'Cycle auto-converted to PBNodeBackTo(target_node_id={back.target_node_id!r})'


def s2_test_on_puppet_unwired_fail_and_restore():
    from proteinblender.agent_sim import geometry, props

    scene = bpy.context.scene
    s = props.settings(scene)
    adk_uid = data['s1_adk_uid']
    adk_pid = data['s1_adk_pid']
    adk_cast = props.cast_by_uid(scene, adk_uid)
    tree = adk_cast.brain

    # Wire: Pose A (start) -> Chance (Pass -> Pose B, Fail -> UNWIRED).
    for n in list(tree.nodes):
        tree.nodes.remove(n)

    n_a = tree.nodes.new('PBNodePose')
    n_a.location = (0.0, 0.0)
    n_a.label = 'Pose A'
    n_a.pose_uid = data['s2_pose_a_uid']
    n_a.start_here = True
    a_name = n_a.name

    n_c = tree.nodes.new('PBNodeChance')
    n_c.location = (280.0, 0.0)
    n_c.label = 'Branch Gate'
    n_c.chance_pct = 50.0
    c_name = n_c.name

    n_b = tree.nodes.new('PBNodePose')
    n_b.location = (560.0, 0.0)
    n_b.label = 'Pose B'
    n_b.pose_uid = data['s2_pose_b_uid']
    n_b.start_here = False
    b_name = n_b.name

    pose_a = tree.nodes[a_name]
    chance = tree.nodes[c_name]
    pose_b = tree.nodes[b_name]
    a_id, c_id, b_id = str(pose_a.node_id), str(chance.node_id), str(pose_b.node_id)

    tree.links.new(pose_a.outputs['Next'], chance.inputs['In'])
    tree.links.new(chance.outputs['Pass'], pose_b.inputs['In'])
    assert len(chance.outputs['Fail'].links) == 0

    ctrl = geometry.find_puppet_controller(scene, adk_pid)
    members, _o2m, _owners = geometry.resolve_puppet_drawables(bpy.context, adk_pid)
    tracked = [ctrl] + list(members)
    orig_mats = {o.name: o.matrix_world.copy() for o in tracked if o is not None}

    with area_override('NODE_EDITOR'):
        # 1. START -> visits Pose A
        assert bpy.ops.pb_sim.test_on_puppet('EXEC_DEFAULT', action='START', cast_uid=adk_uid) == {'FINISHED'}
        assert s.test_puppet_active is True
        assert s.test_puppet_node_id == a_id, (s.test_puppet_node_id, a_id)

        # 2. NEXT -> moves to Branch Gate (Chance)
        assert bpy.ops.pb_sim.test_on_puppet('EXEC_DEFAULT', action='NEXT', cast_uid=adk_uid) == {'FINISHED'}
        assert s.test_puppet_node_id == c_id, (s.test_puppet_node_id, c_id)

        # 3. FAIL on unwired Fail branch -> MUST stay at Chance and NOT fall through to Pass (Pose B)
        assert bpy.ops.pb_sim.test_on_puppet('EXEC_DEFAULT', action='FAIL', cast_uid=adk_uid) == {'FINISHED'}
        assert s.test_puppet_node_id == c_id, (
            f'Unwired FAIL jumped to {s.test_puppet_node_id!r} (expected to stay at Chance {c_id!r})'
        )
        assert s.test_puppet_node_id != b_id

        # 4. PASS -> advances to Pose B and moves template puppet
        assert bpy.ops.pb_sim.test_on_puppet('EXEC_DEFAULT', action='PASS', cast_uid=adk_uid) == {'FINISHED'}
        assert s.test_puppet_node_id == b_id, (s.test_puppet_node_id, b_id)
        bpy.context.view_layer.update()
        shift = (ctrl.matrix_world.translation - orig_mats[ctrl.name].translation).length
        assert shift > 0.3, f'Pose B did not move template puppet (shift={shift:.4f})'

        # 5. STOP -> restores exact original template transforms
        assert bpy.ops.pb_sim.test_on_puppet('EXEC_DEFAULT', action='STOP', cast_uid=adk_uid) == {'FINISHED'}

    bpy.context.view_layer.update()
    assert s.test_puppet_active is False
    assert s.test_puppet_node_id == ''
    for name, before in orig_mats.items():
        obj = bpy.data.objects[name]
        diff = matrix_max_diff(obj.matrix_world, before)
        assert diff < 1e-4, f'Test on Puppet STOP failed to restore {name} (max matrix diff={diff:.6f})'
    return f'Test on Puppet verified: unwired FAIL stayed at gate; PASS shifted {shift:.2f} BU; STOP restored exact transforms'


def s2_colors_on_one_pose():
    """Exercise the share-one-pose workflow in the actual Brain editor."""
    from proteinblender.agent_sim import props
    scene = bpy.context.scene
    tree = props.cast_by_uid(scene, data['s1_adk_uid']).brain
    idx = next(i for i, p in enumerate(scene.pose_library) if p.uid == data['s2_pose_a_uid'])
    data['pose_index'] = idx
    pose = scene.pose_library[idx]
    start, end = [next(n for n in tree.nodes if n.label == f'Pose {x}') for x in ('A', 'B')]
    end.pose_uid = start.pose_uid
    start.label = end.label = ''
    with area_override('NODE_EDITOR'):
        for node, label, rgba in [(start, 'Inactive', (0.03, 0.3, 0.90, 1)),
                                  (end, 'Active', (1, 0.12, 0.05, 1))]:
            swatches = [dict(name=t.puppet_name, slot_id=t.slot_id, color=rgba, enabled=True)
                        for t in pose.transforms if t.has_color and not t.is_controller]
            assert swatches
            assert bpy.ops.proteinblender.save_pose_color(
                pose_index=idx, label=label, tree_name=tree.name, node_id=node.node_id,
                members=swatches) == {'FINISHED'}
            assert node.color_uid == pose.color_variants[-1].uid
        end.color_transition = 'GRADUAL'
        end.color_unit = 'SECONDS'
        end.color_seconds = 0.5
        pose.color_choice = end.color_uid
        assert start.color_choice != end.color_choice
    frame_brain_editor()
    tag_all_areas()


def s2_open_color_dialog():
    capture('02a_pose_color_nodes.png')
    idx = data['pose_index']
    pose = bpy.context.scene.pose_library[idx]
    with area_override('NODE_EDITOR'):
        assert bpy.ops.proteinblender.save_pose_color(
            'INVOKE_DEFAULT', pose_index=idx, color_uid=pose.color_uid) == {'RUNNING_MODAL'}


def s2_open_key_dialog():
    idx = data['pose_index']
    assert len(bpy.context.scene.pose_library[idx].color_variants) == 2
    with area_override('PROPERTIES'):
        assert bpy.ops.proteinblender.keyframe_pose_color(
            'INVOKE_DEFAULT', pose_index=idx, color_transition='GRADUAL',
            color_frames=12) == {'RUNNING_MODAL'}


def s2_reopen_color_key():
    from proteinblender.operators.keyframe_operators import PROTEINBLENDER_OT_create_keyframe
    idx = data['pose_index']
    pose = bpy.context.scene.pose_library[idx]
    with area_override('PROPERTIES'):
        assert bpy.ops.proteinblender.keyframe_pose_color(
            pose_index=idx, color_transition='GRADUAL', color_frames=12) == {'FINISHED'}
        assert bpy.ops.proteinblender.create_keyframe('INVOKE_DEFAULT') == {'RUNNING_MODAL'}
        op = PROTEINBLENDER_OT_create_keyframe._active_instance
        item = next(i for i in op.puppet_items if i.puppet_id == data['s1_adk_pid'])
        assert item.use_puppet and item.keyframe_color and not item.keyframe_pose
        color = op.pose_color_items[item.puppet_id]
        assert color.color_choice == f'{pose.uid}/{pose.color_uid}'
        assert color.color_transition == 'GRADUAL' and color.color_frames == 12


def s2_capture_cancel(filename):
    capture(filename)
    press_escape()


def s2_edit_motion_after_color_change():
    """Editing a location should leave the old fade intact after a palette edit."""
    from proteinblender.operators.keyframe_operators import PROTEINBLENDER_OT_create_keyframe
    scene = bpy.context.scene
    pose = scene.pose_library[data['pose_index']]
    swatch = pose.color_variants[-1].members[0]
    data['saved_target'] = tuple(swatch.color)
    data['color_frame'] = scene.frame_current
    swatch.color = (0, 1, 0, 1)
    with area_override('PROPERTIES'):
        assert bpy.ops.proteinblender.create_keyframe('INVOKE_DEFAULT') == {'RUNNING_MODAL'}
        op = PROTEINBLENDER_OT_create_keyframe._active_instance
        item = next(i for i in op.puppet_items if i.puppet_id == data['s1_adk_pid'])
        item.keyframe_location = True


def s2_confirm_motion():
    window = g['active_window']()
    window.event_simulate(type='RET', value='PRESS')
    window.event_simulate(type='RET', value='RELEASE')


def s2_check_original_fade():
    from proteinblender.core import pose_colors
    from proteinblender.operators.keyframe_operators import get_keyframe_metadata
    scene = bpy.context.scene
    pose = scene.pose_library[data['pose_index']]
    row = next(it for it in scene.outliner_items if it.item_id == data['s1_adk_pid'])
    controller = bpy.data.objects[row.controller_object_name]
    assert get_keyframe_metadata(controller, data['color_frame'])['location']
    scene.frame_set(data['color_frame'] + 12)
    _, obj, _ = next(pose_colors.targets(scene, pose, pose.color_uid))
    actual = pose_colors.read_color(obj)
    assert max(abs(a-b) for a, b in zip(actual, data['saved_target'])) < 1e-5, actual


# ===========================================================================
# S3: EcoRV real-structure Dock Edit, Banner + Header + GPU Overlay + DP2
# ===========================================================================

class _LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append((record.levelno, record.getMessage()))


def s3_load_ecorv_and_open_brains():
    from proteinblender.agent_sim import examples, props

    # Clear active Node Editor tree pointer before scene reset.
    window = g['active_window']()
    for area in window.screen.areas:
        if area.type == 'NODE_EDITOR' and area.spaces.active is not None:
            area.spaces.active.node_tree = None

    H.reset_scene()
    with area_override('VIEW_3D'):
        msg = examples.load_example(bpy.context, 'ECORV')

    scene = bpy.context.scene
    s = props.settings(scene)
    cast_names = [c.name for c in s.cast]
    assert {'EcoRV', 'DNA', 'DNA_P1', 'DNA_P2'} <= set(cast_names), f'Unexpected EcoRV cast: {cast_names}'
    ecorv_cast = next(c for c in s.cast if c.name == 'EcoRV')
    assert ecorv_cast.brain is not None, 'EcoRV cast has no brain'
    data['s3_ecorv_uid'] = int(ecorv_cast.uid)
    data['s3_ecorv_tree_name'] = str(ecorv_cast.brain.name)

    with area_override('PROPERTIES'):
        assert bpy.ops.pb_sim.edit_brain('EXEC_DEFAULT', cast_uid=data['s3_ecorv_uid']) == {'FINISHED'}
    return f'{msg}; cast={cast_names}'


def s3_enter_dock_edit_and_install_observers():
    from proteinblender.agent_sim import docking, geometry, panels, props

    scene = bpy.context.scene
    tree = bpy.data.node_groups[data['s3_ecorv_tree_name']]
    prox = next((n for n in tree.nodes if n.bl_idname == 'PBNodeProximity'), None)
    assert prox is not None, 'EcoRV brain has no PBNodeProximity node'
    es_pose = geometry.find_pose_by_uid(scene, prox.dock_pose_uid)
    assert es_pose is not None and es_pose.name == 'ES', f'Expected ES dock pose, got {getattr(es_pose, "name", None)!r}'

    # Set auto-key ON before entering Dock Edit so CANCEL proves exact auto-key restoration.
    scene.tool_settings.use_keyframe_insert_auto = True
    data['s3_saved_auto_key'] = True

    # Snapshot every template object's transform, visibility, and lock flags before Dock Edit.
    s = props.settings(scene)
    tracked_names = set()
    for c in s.cast:
        if c.is_derived_product or not c.puppet_id:
            continue
        ctrl = geometry.find_puppet_controller(scene, c.puppet_id)
        if ctrl is not None:
            tracked_names.add(ctrl.name)
        members, _o2m, owners = geometry.resolve_puppet_drawables(bpy.context, c.puppet_id)
        for o in list(members) + list(owners):
            tracked_names.add(o.name)

    bpy.context.view_layer.update()
    snap = {}
    for name in sorted(tracked_names):
        obj = bpy.data.objects[name]
        snap[name] = {
            'matrix_world': obj.matrix_world.copy(),
            'hide_viewport': bool(obj.hide_viewport),
            'hide_render': bool(obj.hide_render),
            'hide_select': bool(obj.hide_select),
            'lock_location': tuple(obj.lock_location),
            'lock_rotation': tuple(obj.lock_rotation),
            'lock_scale': tuple(obj.lock_scale),
        }
    data['s3_template_snap'] = snap

    # Install live observers for Banner, VIEW3D_HT_header, docking GPU logger, and POST_VIEW pass.
    banner_cls = panels.PB_PT_dock_edit_banner
    data['s3_banner_orig_draw'] = banner_cls.draw
    data['s3_banner_draws'] = []

    def observe_banner(self, context):
        data['s3_banner_orig_draw'](self, context)
        data['s3_banner_draws'].append(self.layout.introspect())

    banner_cls.draw = observe_banner

    data['s3_header_draws'] = []

    def observe_header(self, context):
        if getattr(getattr(context.scene, 'pb_dock_edit', None), 'active', False):
            data['s3_header_draws'].append(self.layout.introspect())

    data['s3_header_observer'] = observe_header
    bpy.types.VIEW3D_HT_header.append(observe_header)

    log_cap = _LogCapture()
    data['s3_dock_log_prev_level'] = docking.logger.level
    docking.logger.setLevel(logging.DEBUG)
    docking.logger.addHandler(log_cap)
    data['s3_dock_log_cap'] = log_cap

    data['s3_post_view_draws'] = 0

    def count_post_view():
        data['s3_post_view_draws'] += 1

    data['s3_post_view_handle'] = bpy.types.SpaceView3D.draw_handler_add(
        count_post_view, (), 'WINDOW', 'POST_VIEW'
    )

    with area_override('VIEW_3D'):
        assert bpy.ops.pb_sim.dock_enter(
            'EXEC_DEFAULT', tree_name=tree.name, node_name=prox.name
        ) == {'FINISHED'}

    de = props.dock_edit(scene)
    assert de.active is True, 'scene.pb_dock_edit.active is not True after dock_enter'
    assert scene.tool_settings.use_keyframe_insert_auto is False, 'Dock Edit did not disable auto-keying'
    assert docking._DRAW_HANDLER is not None, '_draw_dock_overlay handler was not installed'

    # Frame EcoRV + DNA in 3D Viewport and trigger full redraws across all areas.
    objs = [bpy.data.objects[n] for n in tracked_names if n in bpy.data.objects]
    frame_viewport(objects=objs, shading='MATERIAL')
    frame_brain_editor()
    tag_all_areas()
    return f'Entered Dock Edit on ES ({len(tracked_names)} template objects snapshotted)'


def s3_verify_banner_header_overlay_and_pick_chain():
    from proteinblender.agent_sim import docking, geometry, props

    scene = bpy.context.scene
    de = props.dock_edit(scene)
    assert de.active is True

    # 1. Banner drew cleanly in Scene Properties.
    assert data['s3_banner_draws'], 'PB_PT_dock_edit_banner.draw did not run'
    banner_strings = layout_strings(data['s3_banner_draws'][-1])
    for expected in ('Save Dock', 'Cancel', 'Whole Protein', 'Preview Worst Case'):
        assert expected in banner_strings, f'{expected!r} missing from PB_PT_dock_edit_banner: {banner_strings}'
    assert any(s.startswith('Editing dock:') for s in banner_strings), banner_strings

    # 2. VIEW3D_HT_header escape hatch drew cleanly.
    assert data['s3_header_draws'], 'VIEW3D_HT_header did not draw while Dock Edit active'
    header_strings = layout_strings(data['s3_header_draws'][-1])
    for expected in ('Dock Edit', 'Save Dock', 'Cancel'):
        assert expected in header_strings, f'{expected!r} missing from VIEW3D_HT_header: {header_strings}'

    # 3. GPU POST_VIEW redraw executed with zero shader/overlay failures.
    assert docking._DRAW_HANDLER is not None
    assert data['s3_post_view_draws'] > 0, '3D Viewport POST_VIEW GPU pass did not execute'
    overlay_errors = [
        (lvl, msg) for lvl, msg in data['s3_dock_log_cap'].records
        if 'overlay' in msg.lower() or lvl >= logging.ERROR
    ]
    assert not overlay_errors, f'GPU dock overlay reported errors: {overlay_errors}'

    # 4. DP2 Move: Whole Protein locks + select one EcoRV dimer chain and let 0.05s selection_sync redirect.
    assert de.move_mode == 'WHOLE', f'Expected move_mode WHOLE, got {de.move_mode!r}'
    ctrl_a = geometry.find_puppet_controller(scene, de.anchor_puppet_id)
    enz_members, _o2m, _owners = geometry.resolve_puppet_drawables(bpy.context, de.anchor_puppet_id)
    assert ctrl_a is not None and len(enz_members) == 2, (ctrl_a, [m.name for m in enz_members])
    assert tuple(ctrl_a.lock_location) == (False, False, False), ctrl_a.lock_location
    for m in enz_members:
        assert tuple(m.lock_location) == (True, True, True), (m.name, tuple(m.lock_location))
        assert tuple(m.lock_rotation) == (True, True, True), (m.name, tuple(m.lock_rotation))
        assert tuple(m.lock_scale) == (True, True, True), (m.name, tuple(m.lock_scale))

    bpy.context.view_layer.update()
    data['s3_ctrl_a_name'] = ctrl_a.name
    data['s3_enz_member_names'] = [m.name for m in enz_members]
    data['s3_dimer_rel_before'] = enz_members[0].matrix_world.inverted() @ enz_members[1].matrix_world
    data['s3_enz0_pos_before'] = enz_members[0].matrix_world.translation.copy()

    # Select ONLY the first dimer chain (letting the real 0.05s selection_sync timer redirect to ctrl_a).
    with area_override('VIEW_3D'):
        bpy.ops.object.select_all(action='DESELECT')
        enz_members[0].select_set(True)
        bpy.context.view_layer.objects.active = enz_members[0]
    assert {o.name for o in bpy.context.selected_objects} == {enz_members[0].name}
    assert bpy.context.view_layer.objects.active == enz_members[0]
    return (
        f'Banner, VIEW3D header, and {data["s3_post_view_draws"]} GPU overlay pass(es) clean; '
        f'selected {enz_members[0].name} for DP2 redirect'
    )


def s3_is_selection_redirected():
    ctrl_name = data['s3_ctrl_a_name']
    sel_names = {o.name for o in bpy.context.selected_objects}
    active = bpy.context.view_layer.objects.active
    return sel_names == {ctrl_name} and active is not None and active.name == ctrl_name


def s3_translate_dimer_and_preview_worst():
    from proteinblender.agent_sim import props

    ctrl_name = data['s3_ctrl_a_name']
    sel_names = {o.name for o in bpy.context.selected_objects}
    active = bpy.context.view_layer.objects.active
    assert sel_names == {ctrl_name} and active is not None and active.name == ctrl_name, (
        f'DP2 selection did not redirect to controller {ctrl_name!r}: sel={sel_names}, active={active}'
    )

    delta = Vector((0.35, -0.25, 0.20))
    with area_override('VIEW_3D'):
        assert bpy.ops.transform.translate(value=tuple(delta)) == {'FINISHED'}
    bpy.context.view_layer.update()

    m0 = bpy.data.objects[data['s3_enz_member_names'][0]]
    m1 = bpy.data.objects[data['s3_enz_member_names'][1]]
    moved = m0.matrix_world.translation - data['s3_enz0_pos_before']
    assert (moved - delta).length < 1e-4, f'Dimer did not move rigidly by {delta}: got {moved}'

    rel_after = m0.matrix_world.inverted() @ m1.matrix_world
    rel_diff = matrix_max_diff(rel_after, data['s3_dimer_rel_before'])
    assert rel_diff < 1e-5, f'EcoRV dimer inter-chain relative matrix drifted by {rel_diff:.6e}'

    # Recenter EcoRV back before worst-case preview screenshot so overlay + complex frame cleanly.
    with area_override('VIEW_3D'):
        assert bpy.ops.transform.translate(value=tuple(-delta)) == {'FINISHED'}
    bpy.context.view_layer.update()

    # Toggle PREVIEW_WORST.
    with area_override('PROPERTIES'):
        assert bpy.ops.pb_sim.dock_action('EXEC_DEFAULT', action='PREVIEW_WORST') == {'FINISHED'}
    de = props.dock_edit(bpy.context.scene)
    assert de.previewing_worst_case is True, 'PREVIEW_WORST did not activate previewing_worst_case'

    frame_viewport(
        objects=[bpy.data.objects[n] for n in data['s3_template_snap'] if n in bpy.data.objects],
        shading='MATERIAL',
    )
    tag_all_areas()
    return f'DP2 rigid dimer invariant (diff={rel_diff:.2e}); PREVIEW_WORST active'


def s3_capture_dock_overlay_and_cancel():
    shot = capture('02_dock_edit_overlay.png')
    with area_override('PROPERTIES'):
        assert bpy.ops.pb_sim.dock_action('EXEC_DEFAULT', action='CANCEL') == {'FINISHED'}
    tag_all_areas()
    return f'Captured {shot} and cancelled Dock Edit'


def s3_verify_cancel_rollback_and_cleanup():
    from proteinblender.agent_sim import docking, panels, props

    scene = bpy.context.scene
    de = props.dock_edit(scene)
    try:
        assert de.active is False, 'scene.pb_dock_edit.active stayed True after CANCEL'
        assert de.previewing_worst_case is False, 'previewing_worst_case stayed True after CANCEL'
        assert docking._DRAW_HANDLER is None, '_DRAW_HANDLER was not removed on CANCEL'
        assert panels.PB_PT_dock_edit_banner.poll(bpy.context) is False

        overlay_errors = [
            (lvl, msg) for lvl, msg in data['s3_dock_log_cap'].records
            if 'overlay' in msg.lower() or lvl >= logging.ERROR
        ]
        assert not overlay_errors, f'GPU dock overlay errors during Dock Edit: {overlay_errors}'

        assert scene.tool_settings.use_keyframe_insert_auto == data['s3_saved_auto_key'], (
            'CANCEL did not restore use_keyframe_insert_auto'
        )
        scene.tool_settings.use_keyframe_insert_auto = False

        bpy.context.view_layer.update()
        for name, before in data['s3_template_snap'].items():
            obj = bpy.data.objects.get(name)
            assert obj is not None, f'Template object {name!r} disappeared during Dock Edit'
            diff = matrix_max_diff(obj.matrix_world, before['matrix_world'])
            assert diff < 1e-4, f'{name} matrix_world not restored (diff={diff:.6f})'
            assert bool(obj.hide_viewport) == before['hide_viewport'], (name, 'hide_viewport')
            assert bool(obj.hide_render) == before['hide_render'], (name, 'hide_render')
            assert bool(obj.hide_select) == before['hide_select'], (name, 'hide_select')
            assert tuple(obj.lock_location) == before['lock_location'], (name, 'lock_location')
            assert tuple(obj.lock_rotation) == before['lock_rotation'], (name, 'lock_rotation')
            assert tuple(obj.lock_scale) == before['lock_scale'], (name, 'lock_scale')
    finally:
        orig_banner = data.pop('s3_banner_orig_draw', None)
        if orig_banner is not None:
            panels.PB_PT_dock_edit_banner.draw = orig_banner
        hdr_obs = data.pop('s3_header_observer', None)
        if hdr_obs is not None:
            try:
                bpy.types.VIEW3D_HT_header.remove(hdr_obs)
            except Exception:
                pass
        log_cap = data.pop('s3_dock_log_cap', None)
        if log_cap is not None:
            docking.logger.removeHandler(log_cap)
            docking.logger.setLevel(data.pop('s3_dock_log_prev_level', logging.NOTSET))
        pv = data.pop('s3_post_view_handle', None)
        if pv is not None:
            try:
                bpy.types.SpaceView3D.draw_handler_remove(pv, 'WINDOW')
            except Exception:
                pass

    return f'CANCEL restored {len(data["s3_template_snap"])} template objects, locks, visibility, auto-key, and GPU state'


# ===========================================================================
# S4: Short EcoRV bake, DP1 Outliner rows & visibility, Follow Agent, Event Nav, Clear
# ===========================================================================

def s4_bake_short_ecorv_and_observe_outliner():
    from proteinblender.agent_sim import bake, props

    scene = bpy.context.scene
    s = props.settings(scene)
    problems = list(bake.readiness_problems(scene) or ())
    assert not problems, f'EcoRV not ready to bake after S3 CANCEL: {problems}'

    data['s4_molecular_outliner'] = [
        (r.item_id, r.item_type, r.name) for r in scene.outliner_items
    ]

    # Observe live PROTEINBLENDER_PT_outliner draws.
    outliner_cls = bpy.types.PROTEINBLENDER_PT_outliner
    data['s4_outliner_orig_draw'] = outliner_cls.draw
    data['s4_outliner_draws'] = []

    def observe_outliner(self, context):
        data['s4_outliner_orig_draw'](self, context)
        data['s4_outliner_draws'].append(self.layout.introspect())

    outliner_cls.draw = observe_outliner

    s.frames = 40
    s.skip_idle_wait = False
    s.seed = 1
    s.outliner_expanded = True

    with area_override('PROPERTIES'):
        assert bpy.ops.pb_sim.simulate('EXEC_DEFAULT') == {'FINISHED'}

    assert s.output_collection is not None, 'Bake produced no output_collection'
    assert s.signature, 'Bake produced no signature'
    frame_viewport(objects=list(s.output_collection.all_objects), shading='MATERIAL')
    frame_brain_editor()
    tag_all_areas()
    return f'Baked 40-frame EcoRV sim: {s.summary}'


def s4_verify_outliner_visibility_follow_and_events():
    from proteinblender.agent_sim import brain_tree, panels, props

    scene = bpy.context.scene
    s = props.settings(scene)
    out = s.output_collection
    assert out is not None

    # 1. Verify scene.outliner_items stayed strictly molecular.
    after_molecular = [(r.item_id, r.item_type, r.name) for r in scene.outliner_items]
    assert after_molecular == data['s4_molecular_outliner'], (
        f'Bake mutated scene.outliner_items: {after_molecular} != {data["s4_molecular_outliner"]}'
    )

    # 2. Verify DP1 PB Outliner drew Simulation parent row + all 4 per-cast child rows.
    assert data['s4_outliner_draws'], 'PROTEINBLENDER_PT_outliner did not redraw after bake'
    drawn_labels = layout_strings(data['s4_outliner_draws'][-1])
    assert 'Simulation' in drawn_labels, f'Simulation row missing from PB Outliner: {drawn_labels}'
    for cast_name in ('EcoRV', 'DNA', 'DNA_P1', 'DNA_P2'):
        assert any(lbl.startswith(f'{cast_name} \u00d7') for lbl in drawn_labels), (
            f'DP1 child row for {cast_name!r} missing from PB Outliner: {drawn_labels}'
        )

    typed = panels.cast_type_collections(out)
    by_name = {name: (uid, coll) for uid, name, coll in typed}
    assert {'EcoRV', 'DNA', 'DNA_P1', 'DNA_P2'} <= set(by_name), f'Unexpected DP1 child collections: {by_name}'

    # 3. Toggle pb_sim.toggle_visibility on DNA child collection -> both hide_viewport & hide_render flip.
    dna_uid, dna_coll = by_name['DNA']
    dna_lc = panels._find_layer_collection(bpy.context.view_layer.layer_collection, dna_coll)
    assert dna_lc is not None, 'DNA LayerCollection not found'
    assert dna_lc.hide_viewport is False and dna_coll.hide_render is False

    with area_override('PROPERTIES'):
        assert bpy.ops.pb_sim.toggle_visibility('EXEC_DEFAULT', cast_uid=dna_uid) == {'FINISHED'}
    assert dna_lc.hide_viewport is True and dna_coll.hide_render is True, (
        f'DNA hide failed: lc.hide_viewport={dna_lc.hide_viewport}, coll.hide_render={dna_coll.hide_render}'
    )

    with area_override('PROPERTIES'):
        assert bpy.ops.pb_sim.toggle_visibility('EXEC_DEFAULT', cast_uid=dna_uid) == {'FINISHED'}
    assert dna_lc.hide_viewport is False and dna_coll.hide_render is False, (
        f'DNA restore failed: lc.hide_viewport={dna_lc.hide_viewport}, coll.hide_render={dna_coll.hide_render}'
    )

    # 4. Follow Agent root selection from a child drawable of a simulated EcoRV copy.
    ecorv_uid = data['s3_ecorv_uid']
    ecorv_tree = bpy.data.node_groups[data['s3_ecorv_tree_name']]
    roots = [r for r in brain_tree.follow_roots(scene) if int(r.get('pb_sim_cast_uid', 0)) == ecorv_uid]
    assert roots, 'No followable EcoRV instance roots found'
    target_root = roots[0]
    child = next((c for c in target_root.children_recursive if c.name in bpy.context.view_layer.objects), target_root)

    with area_override('VIEW_3D'):
        bpy.ops.object.select_all(action='DESELECT')
        child.select_set(True)
        bpy.context.view_layer.objects.active = child
    with area_override('NODE_EDITOR'):
        assert bpy.ops.pb_sim.follow_agent('EXEC_DEFAULT', action='SELECTED') == {'FINISHED'}

    assert s.follow_agent_name == target_root.name, (
        f'follow_agent did not resolve child {child.name!r} -> root {target_root.name!r}: got {s.follow_agent_name!r}'
    )
    followed_id = ecorv_tree.get(brain_tree.KEY_FOLLOW, '')
    assert followed_id, 'Follow Agent did not highlight any active node in EcoRV brain'
    hi_node = brain_tree.find_node_by_id(ecorv_tree, followed_id)
    assert hi_node is not None and hi_node.use_custom_color, (followed_id, hi_node)

    # 5. Event navigation (NEXT / PREV) updates frame, follow_agent_name, and active node highlight.
    evs = brain_tree.events(scene)
    assert len(evs) >= 1, f'Expected at least 1 recorded simulation event in 40-frame EcoRV bake (summary={s.summary!r})'

    with area_override('NODE_EDITOR'):
        assert bpy.ops.pb_sim.event_nav('EXEC_DEFAULT', direction='NEXT') == {'FINISHED'}
    idx_next = int(s.active_event_index)
    expected_next = 1 % len(evs)
    assert idx_next == expected_next, (idx_next, expected_next, len(evs))
    ev_next = evs[idx_next]
    assert scene.frame_current == int(ev_next['frame']), (scene.frame_current, ev_next)
    if ev_next.get('agent_name'):
        assert s.follow_agent_name == str(ev_next['agent_name']), (s.follow_agent_name, ev_next)
    want_cast_uid, want_node_id = brain_tree.followed_node_id(scene, scene.frame_current)
    if want_cast_uid == ecorv_uid:
        assert ecorv_tree.get(brain_tree.KEY_FOLLOW, '') == want_node_id, (
            ecorv_tree.get(brain_tree.KEY_FOLLOW, ''), want_node_id
        )

    with area_override('NODE_EDITOR'):
        assert bpy.ops.pb_sim.event_nav('EXEC_DEFAULT', direction='PREV') == {'FINISHED'}
    assert int(s.active_event_index) == 0, s.active_event_index
    assert scene.frame_current == int(evs[0]['frame']), (scene.frame_current, evs[0])
    want_cast_uid, want_node_id = brain_tree.followed_node_id(scene, scene.frame_current)
    if want_cast_uid == ecorv_uid:
        assert ecorv_tree.get(brain_tree.KEY_FOLLOW, '') == want_node_id

    frame_viewport(objects=list(out.all_objects), shading='MATERIAL')
    frame_brain_editor()
    # Scroll Scene Properties slightly so the PB Outliner's DP1 Simulation rows
    # (EcoRV, DNA, DNA_P1, DNA_P2) are visibly framed in 03_baked_simulation_outliner.png.
    with area_override('PROPERTIES'):
        try:
            for _ in range(4):
                bpy.ops.view2d.scroll_down(deltax=0, deltay=-60)
        except Exception:
            pass
    tag_all_areas()
    return (
        f'DP1 Outliner (4 cast rows) & DNA eye toggle verified; Follow Agent -> {target_root.name}; '
        f'event_nav NEXT/PREV stepped across {len(evs)} event(s)'
    )


def s4_capture_baked_shot_and_clear():
    shot = capture('03_baked_simulation_outliner.png')

    outliner_cls = bpy.types.PROTEINBLENDER_PT_outliner
    orig = data.pop('s4_outliner_orig_draw', None)
    if orig is not None:
        outliner_cls.draw = orig

    with area_override('PROPERTIES'):
        assert bpy.ops.pb_sim.clear('EXEC_DEFAULT') == {'FINISHED'}
    tag_all_areas()
    return f'Captured {shot} and invoked pb_sim.clear'


def s4_verify_clean_teardown():
    from proteinblender.agent_sim import bake, geometry, props

    scene = bpy.context.scene
    s = props.settings(scene)
    assert s.output_collection is None, 'output_collection survived pb_sim.clear'
    assert s.signature == '', f'signature not cleared: {s.signature!r}'
    assert s.event_log_json == '', 'event_log_json not cleared'
    assert s.node_timeline_json == '', 'node_timeline_json not cleared'

    stray_objs = [o.name for o in bpy.data.objects if o.get(bake.SIM_TAG)]
    stray_colls = [c.name for c in bpy.data.collections if c.get(bake.SIM_TAG)]
    assert not stray_objs, f'Stray simulated objects left after clear: {stray_objs}'
    assert not stray_colls, f'Stray simulated collections left after clear: {stray_colls}'

    # Template puppets restored visible.
    for c in s.cast:
        if c.is_derived_product or not c.puppet_id:
            continue
        members, _o2m, _owners = geometry.resolve_puppet_drawables(bpy.context, c.puppet_id)
        for m in members:
            assert not m.hide_viewport and not m.hide_render, (
                f'Template member {m.name!r} remained hidden after pb_sim.clear'
            )

    after_molecular = [(r.item_id, r.item_type, r.name) for r in scene.outliner_items]
    assert after_molecular == data['s4_molecular_outliner'], 'scene.outliner_items changed after clear'
    return 'pb_sim.clear removed all simulated objects/collections and restored template puppets'


g['steps'][:] = [
    ('workspace setup', g['setup_morphset_workspace']),
    ('settle workspace', idle),
    # S1: panel, zero-selection ADK cast, Agent Brains workspace build/return/re-open
    ('S1: observe PB_PT_agent_simulation', s1_install_panel_observer),
    ('S1: settle panel redraw 1', idle),
    ('S1: settle panel redraw 2', idle),
    ('S1: verify panel & zero-sel ADK create_simulation', s1_verify_panel_drew_and_create_adk),
    ('S1: open Agent Brains workspace', s1_open_brain_editor),
    *wait_for('Agent Brains workspace build', s1_is_agent_brains_ready, max_ticks=80),
    ('S1: verify canonical Agent Brains & frame', s1_frame_and_verify_agent_brains),
    ('S1: settle Agent Brains redraw 1', idle),
    ('S1: settle Agent Brains redraw 2', idle),
    ('S1: capture 01_agent_brains_workspace.png', s1_capture_workspace_shot),
    ('S1: return to Protein Blender workspace', s1_return_to_pb_workspace),
    *wait_for('Protein Blender workspace', s1_is_pb_workspace_active, max_ticks=40),
    ('S1: verify Protein Blender & re-open Agent Brains', s1_verify_pb_and_reopen_agent_brains),
    *wait_for('Agent Brains re-open', s1_is_agent_brains_ready, max_ticks=60),
    ('S1: confirm re-opened Agent Brains stays canonical', assert_canonical_agent_brains),
    # S2: NODE_MT_add scoping, cycle -> BackTo auto-repair, Test on Puppet
    ('S2: open NODE_MT_add in PBBrainTree', s2_open_add_menu_in_brain),
    ('S2: settle PBBrainTree menu', idle),
    ('S2: verify PB menu & open ShaderNodeTree menu', s2_check_brain_menu_and_open_shader_menu),
    ('S2: settle ShaderNodeTree menu', idle),
    ('S2: verify ShaderNodeTree menu & restore PBBrainTree', s2_verify_shader_menu_and_restore_brain),
    ('S2: wire cycle Pose A -> Wait -> Pose B -> Pose A', s2_wire_cycle_for_auto_repair),
    ('S2: settle fix_tree timer 1', idle),
    ('S2: settle fix_tree timer 2', idle),
    ('S2: verify cycle auto-converted to PBNodeBackTo', s2_verify_cycle_converted_to_back_to),
    ('S2: Test on Puppet START/FAIL/PASS/STOP', s2_test_on_puppet_unwired_fail_and_restore),
    ('S2: use one pose with two colors', s2_colors_on_one_pose),
    ('S2: redraw color nodes', idle),
    ('S2: open Edit Color', s2_open_color_dialog),
    ('S2: cancel Edit Color', lambda: s2_capture_cancel('02b_edit_pose_color.png')),
    ('S2: open Key Color', s2_open_key_dialog),
    ('S2: cancel Key Color', lambda: s2_capture_cancel('02c_key_pose_color.png')),
    ('S2: reopen a timed key in Create/Edit Keyframe', s2_reopen_color_key),
    ('S2: cancel Create/Edit Keyframe', lambda: s2_capture_cancel('02d_edit_color_key.png')),
    ('S2: edit motion after updating a color', s2_edit_motion_after_color_change),
    ('S2: confirm the location key', s2_confirm_motion),
    ('S2: verify original keyed colors', s2_check_original_fade),
    # S3: EcoRV Dock Edit banner, VIEW3D header, GPU overlay, DP2 Whole Protein, PREVIEW_WORST, CANCEL
    ('S3: load EcoRV example & open Brain Editor', s3_load_ecorv_and_open_brains),
    *wait_for('EcoRV Agent Brains ready', s1_is_agent_brains_ready, max_ticks=60),
    ('S3: enter Dock Edit on ES', s3_enter_dock_edit_and_install_observers),
    ('S3: settle Dock Edit redraw 1', idle),
    ('S3: settle Dock Edit redraw 2', idle),
    ('S3: verify banner, header, GPU overlay & select EcoRV chain', s3_verify_banner_header_overlay_and_pick_chain),
    *wait_for('DP2 selection_sync redirect', s3_is_selection_redirected, max_ticks=20),
    ('S3: translate dimer rigidly & toggle PREVIEW_WORST', s3_translate_dimer_and_preview_worst),
    ('S3: settle PREVIEW_WORST redraw 1', idle),
    ('S3: settle PREVIEW_WORST redraw 2', idle),
    ('S3: capture 02_dock_edit_overlay.png & CANCEL', s3_capture_dock_overlay_and_cancel),
    ('S3: settle CANCEL redraw 1', idle),
    ('S3: settle CANCEL redraw 2', idle),
    ('S3: verify CANCEL rollback & GPU cleanup', s3_verify_cancel_rollback_and_cleanup),
    # S4: Short EcoRV bake, DP1 Outliner rows & visibility, Follow Agent, Event Nav, Clear
    ('S4: bake 40-frame EcoRV simulation', s4_bake_short_ecorv_and_observe_outliner),
    ('S4: settle post-bake redraw 1', idle),
    ('S4: settle post-bake redraw 2', idle),
    ('S4: verify DP1 Outliner, DNA eye, Follow Agent & event_nav', s4_verify_outliner_visibility_follow_and_events),
    ('S4: settle event_nav redraw 1', idle),
    ('S4: settle event_nav redraw 2', idle),
    ('S4: capture 03_baked_simulation_outliner.png & clear', s4_capture_baked_shot_and_clear),
    ('S4: settle clear redraw', idle),
    ('S4: verify clean teardown', s4_verify_clean_teardown),
]
