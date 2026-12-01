"""The Agents and Simulation menus."""

import bpy
from bpy.types import Panel, UIList

from . import build
from .operators import active_agent
from .props import by_uid, settings


class PB_SIM_UL_agents(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname):
        layout.prop(item, "name", text="", emboss=False, icon='COMMUNITY')
        row = layout.row()
        row.alignment = 'RIGHT'
        row.label(text=f"{len(item.states)} states")


class PB_SIM_UL_states(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index=0):
        split = layout.split(factor=0.12)
        sw = split.row()
        sw.active = item.use_color
        sw.prop(item, "color", text="")
        split = split.split(factor=0.5)
        split.prop(item, "name", text="", emboss=False)
        row = split.row()
        row.label(text="start" if index == 0 else "", icon='PLAY' if index == 0 else 'BLANK1')


class PB_SIM_UL_rules(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname):
        bad = build.rule_problem(settings(context.scene), data, item)
        layout.label(text=build.rule_text(settings(context.scene), data, item),
                     icon='ERROR' if bad else ('TIME' if item.trigger == 'TIMER' else 'PIVOT_INDIVIDUAL'))


def _edit(layout, action, text="", icon='NONE'):
    layout.operator("pb_sim.edit", text=text, icon=icon).action = action


class _Panel:
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "scene"
    bl_options = {'HIDE_HEADER', 'HEADER_LAYOUT_EXPAND'}


class PB_SIM_PT_agents(_Panel, Panel):
    bl_label = "Agents"
    bl_idname = "PB_SIM_PT_agents"
    bl_order = 8

    def draw(self, context):
        scene = context.scene
        s = settings(scene)
        box = self.layout.box()
        box.label(text="Agents", icon='COMMUNITY')
        box.separator()
        row = box.row()
        row.scale_y = 1.2
        row.operator_menu_enum("pb_sim.add_agent", "puppet", text="Make Agent from Puppet", icon='ADD')
        if not s.agents:
            col = box.box().column()
            col.label(text="1. Make a puppet", icon='INFO')
            col.label(text="2. Make the puppet an agent", icon='BLANK1')
            box.operator("pb_sim.bump_example", icon='IMPORT')
            box.operator("pb_sim.example", icon='IMPORT')
            return
        row = box.row()
        row.template_list("PB_SIM_UL_agents", "", s, "agents", s, "agent_index", rows=2)
        _edit(row.column(), 'REMOVE_AGENT', icon='REMOVE')
        a = active_agent(scene)
        if a is None:
            return
        col = box.column(align=True)
        col.prop(a, "speed")
        row = col.row(align=True)
        row.prop(a, "site")
        row.operator("pb_sim.sites_from_complex", text="", icon='EYEDROPPER')
        self.states(context, box.box(), a)
        self.rules(context, box.box(), s, a)

    def states(self, context, box, a):
        box.label(text=f"States of {a.name}", icon='POSE_HLT')
        row = box.row(align=True)
        _edit(row, 'STATES', "Add States from Poses", 'ADD')
        row.operator("pb_sim.pose_from_structure", icon='MOD_ARMATURE')
        row = box.row()
        row.template_list("PB_SIM_UL_states", "", a, "states", a, "state_index", rows=3)
        col = row.column(align=True)
        _edit(col, 'ADD_STATE', icon='ADD')
        _edit(col, 'UP', icon='TRIA_UP')
        _edit(col, 'DOWN', icon='TRIA_DOWN')
        _edit(col, 'REMOVE_STATE', icon='REMOVE')
        if not 0 <= a.state_index < len(a.states):
            return
        st = a.states[a.state_index]
        col = box.column()
        col.use_property_split = True
        col.use_property_decorate = False
        col.prop_search(st, "pose", context.scene, "pose_library", icon='ARMATURE_DATA')
        col.prop(st, "use_color")
        sub = col.row()
        sub.enabled = st.use_color
        sub.prop(st, "color")
        col.prop(st, "blend", text="Change over (frames)")
        _edit(box, 'SHOW', "Show on Puppet", 'HIDE_OFF')

    def rules(self, context, box, s, a):
        box.label(text="Transitions", icon='NODETREE')
        row = box.row()
        row.template_list("PB_SIM_UL_rules", "", a, "rules", a, "rule_index", rows=3)
        col = row.column(align=True)
        _edit(col, 'ADD_RULE', icon='ADD')
        _edit(col, 'REMOVE_RULE', icon='REMOVE')
        if not 0 <= a.rule_index < len(a.rules):
            return
        r = a.rules[a.rule_index]
        col = box.column()
        col.use_property_split = True
        col.use_property_decorate = False
        col.prop(r, "from_state")
        col.prop(r, "to_state")
        col.prop(r, "trigger")
        if r.trigger == 'TIMER':
            col.prop(r, "wait")
            col.prop(r, "random_wait")
            col.prop(r, "release")
            if r.release:
                col.prop(r, "partner", text="Partner")
                if by_uid(s.agents, r.partner):
                    col.prop(r, "partner_to")
            return
        col.prop(r, "partner")
        if by_uid(s.agents, r.partner):
            col.prop(r, "partner_state")
            col.prop(r, "partner_to")
        col.prop(r, "reach")
        col.prop(r, "stick")
        col.prop(r, "facing")
        if r.facing:
            col.prop(r, "cone")
            other = by_uid(s.agents, r.partner)
            for x in (a, other):
                if x is not None and not x.site.strip():
                    col.label(text=f"{x.name} has no binding site: any side binds", icon='INFO')


class PB_SIM_PT_simulation(_Panel, Panel):
    bl_label = "Simulation"
    bl_idname = "PB_SIM_PT_simulation"
    bl_order = 9

    def draw(self, context):
        scene = context.scene
        s = settings(scene)
        box = self.layout.box()
        box.label(text="Simulation", icon='PHYSICS')
        box.separator()
        if s.agents:
            col = box.column(align=True)
            col.label(text="How many of each")
            for a in s.agents:
                col.prop(a, "count", text=a.name)
        row = box.row(align=True)
        if s.box is None or s.box.name not in scene.objects:
            _edit(row, 'BOX', "Add Box", 'MESH_CUBE')
        row.prop(s, "box_nm")
        col = box.column(align=True)
        row = col.row(align=True)
        row.prop(s, "frame_start")
        row.prop(s, "frames")
        row = col.row(align=True)
        row.prop(s, "ns_per_frame")
        row.prop(s, "seed")
        row = box.row()
        row.prop(s, "skip_wait")
        row.prop(s, "hide_originals")
        todo = build.problems(scene)
        if todo:
            col = box.box().column(align=True)
            col.label(text="Before you can simulate")
            for text in todo[:6]:
                col.label(text=text, icon='CHECKBOX_DEHLT')
        row = box.row(align=True)
        row.scale_y = 1.5
        run = row.row(align=True)
        run.enabled = not todo
        run.operator("pb_sim.simulate", text="Simulate Again" if s.output else "Simulate", icon='PLAY')
        if s.output:
            row.operator("pb_sim.clear", text="", icon='TRASH')
            if s.signature and s.signature != build.signature(scene):
                box.label(text="Out of date: simulate again", icon='ERROR')
            for part in s.summary.split(". "):
                box.label(text=part, icon='INFO')
            row = box.row()
            row.operator("screen.animation_play", text="Pause" if context.screen.is_animation_playing
                         else "Play", icon='PAUSE' if context.screen.is_animation_playing else 'PLAY')


CLASSES = (PB_SIM_UL_agents, PB_SIM_UL_states, PB_SIM_UL_rules, PB_SIM_PT_agents, PB_SIM_PT_simulation)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        if getattr(cls, "is_registered", False):
            bpy.utils.unregister_class(cls)
