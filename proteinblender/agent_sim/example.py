"""EF-Tu and EF-Ts, set up through the same operators a person would use."""

import json

import bpy

from . import build, operators
from .props import settings


def _import(context, pdb):
    from ..utils.scene_manager import ProteinBlenderScene
    mols = ProteinBlenderScene.get_instance().molecules
    before = set(mols)
    props = context.scene.protein_props
    props.import_method, props.pdb_id = 'PDB', pdb
    bpy.ops.molecule.import_protein()
    new = set(mols) - before
    if not new:
        raise ValueError(f"{pdb} did not download")
    return new.pop()


def _chain(scene, mol, letter):
    return next(it for it in scene.outliner_items if it.item_type == 'CHAIN'
                and it.parent_id == mol and it.name == f"Chain {letter}")


def _puppet(scene, rows, name):
    ids = {r.item_id for r in rows}
    for it in scene.outliner_items:
        it.is_selected = it.item_id in ids
    bpy.ops.proteinblender.create_puppet('EXEC_DEFAULT', puppet_name=name)
    for it in scene.outliner_items:
        it.is_selected = False
    return next(p for p in build.puppets(scene) if p.name == name)


def load(context, importer=_import):
    from ..utils.scene_manager import build_outliner_hierarchy
    scene = context.scene
    off, pair, on = (importer(context, p) for p in ('1EFC', '1EFU', '1OB2'))
    build_outliner_hierarchy(context)

    row = _chain(scene, off, 'A')
    layout = [dict(name="Domain 1", start=row.chain_start, end=204, domain_id=""),
              dict(name="Domains 2 and 3", start=205, end=row.chain_end, domain_id="")]
    bpy.ops.proteinblender.edit_chain_domains(
        'EXEC_DEFAULT', item_id=row.item_id, layout_json=json.dumps(layout), chain_name=row.name)
    build_outliner_hierarchy(context)
    chain_id = _chain(scene, off, 'A').item_id
    parts = [it for it in scene.outliner_items if it.item_type == 'DOMAIN' and it.parent_id == chain_id]
    tu = _puppet(scene, parts, "EF-Tu")
    ts = _puppet(scene, [_chain(scene, pair, 'B')], "EF-Ts")
    tu_id, ts_id = tu.item_id, ts.item_id
    bpy.ops.proteinblender.create_pose('EXEC_DEFAULT', pose_name="Off", puppet_ids=tu_id)
    bpy.ops.proteinblender.create_pose('EXEC_DEFAULT', pose_name="EF-Ts", puppet_ids=ts_id)

    a_ts = operators.make_agent(scene, next(p for p in build.puppets(scene) if p.item_id == ts_id))
    a_ts.states[0].name, a_ts.states[0].color = "Free", (0.25, 0.45, 0.85)
    a_ts_uid = a_ts.uid
    busy = a_ts.states.add()
    busy.uid, busy.name, busy.pose = operators.new_uid(scene), "Busy", "EF-Ts"
    busy.color = (0.12, 0.22, 0.55)
    operators.make_agent(scene, next(p for p in build.puppets(scene) if p.item_id == tu_id))
    for name, mol in (("Docked", pair), ("On", on)):
        bpy.ops.pb_sim.pose_from_structure('EXEC_DEFAULT', structure=mol, chain='A', pose_name=name)
    bpy.ops.pb_sim.sites_from_complex('EXEC_DEFAULT', structure=pair, chain='A',
                                      other=str(a_ts_uid), other_chain='B')
    a_tu = operators.active_agent(scene)
    for st, color in zip(a_tu.states, ((0.85, 0.85, 0.87), (0.95, 0.72, 0.12), (0.18, 0.62, 0.30))):
        st.color = color
    busy_id = next(str(st.uid) for a in settings(scene).agents if a.uid == a_ts_uid
                   for st in a.states if st.name == "Busy")
    free_id = next(str(st.uid) for a in settings(scene).agents if a.uid == a_ts_uid
                   for st in a.states if st.name == "Free")
    meet = operators.add_rule(scene, a_tu, "Off", "Docked", 'MEET', partner=str(a_ts_uid))
    meet.partner_state, meet.partner_to, meet.facing = free_id, busy_id, True
    go = operators.add_rule(scene, a_tu, "Docked", "On", wait=60, release=True, partner=str(a_ts_uid))
    go.partner_to = free_id
    operators.add_rule(scene, a_tu, "On", "Off", wait=80)
    operators.add_box(scene)
    s = settings(scene)
    for a in s.agents:
        a.count = 4
    s.box_nm, s.skip_wait, s.frames = 24, True, 250


def load_bump(context, importer=_import):
    """Two one-piece proteins that flash when they bump and then calm down.

    Everything else is left at the menus' defaults, so building it by hand is short.
    """
    from ..utils.scene_manager import build_outliner_hierarchy
    scene = context.scene
    for pdb, name in (("1AKI", "Lysozyme"), ("1UBQ", "Ubiquitin")):
        mol = importer(context, pdb)
        build_outliner_hierarchy(context)
        _puppet(scene, [_chain(scene, mol, 'A')], name)
    s = settings(scene)
    ids = {p.name: p.item_id for p in build.puppets(scene)}
    for name, color in (("Lysozyme", (0.16, 0.40, 0.85)), ("Ubiquitin", None)):
        bpy.ops.pb_sim.add_agent(puppet=ids[name])
        bpy.ops.pb_sim.edit(action='ADD_STATE')
        agent = operators.active_agent(scene)
        agent.states[0].name, agent.states[1].name = "Calm", "Bumped"
        if color:
            agent.states[0].color = color
    lysozyme, ubiquitin = s.agents[0], s.agents[1]
    # Ubiquitin notices the bump and both change; each calms down on its own.
    operators.add_rule(scene, lysozyme, "Bumped", "Calm")
    bump = operators.add_rule(scene, ubiquitin, "Calm", "Bumped", 'MEET', partner=str(lysozyme.uid))
    bump.partner_to, bump.stick = str(lysozyme.states[1].uid), False
    operators.add_rule(scene, ubiquitin, "Bumped", "Calm")
    operators.add_box(scene)
    s.box_nm, s.skip_wait = 14, True
