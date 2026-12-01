"""Buttons of the Agents and Simulation menus."""

import bpy
from bpy.props import EnumProperty, IntProperty, StringProperty
from bpy.types import Operator

from . import build
from .props import _keep, by_uid, new_uid, settings

# State colors that tell apart at a glance: grey, yellow, green, then others.
PALETTE = [(0.75, 0.75, 0.78), (0.95, 0.72, 0.12), (0.18, 0.62, 0.30), (0.20, 0.42, 0.85),
           (0.85, 0.25, 0.28), (0.55, 0.35, 0.75)]


def active_agent(scene):
    s = settings(scene)
    return s.agents[s.agent_index] if 0 <= s.agent_index < len(s.agents) else None


def add_states(scene, agent):
    have = {st.pose for st in agent.states}
    made = 0
    for pose in build.poses_of(scene, agent.puppet_id):
        if pose.name in have:
            continue
        st = agent.states.add()
        st.uid, st.name, st.pose = new_uid(scene), pose.name, pose.name
        st.color = PALETTE[(len(agent.states) - 1) % len(PALETTE)]
        have.add(pose.name)
        made += 1
    return made


def make_agent(scene, puppet):
    s = settings(scene)
    agent = s.agents.add()
    agent.uid, agent.name, agent.puppet_id = new_uid(scene), puppet.name, puppet.item_id
    s.agent_index = len(s.agents) - 1
    if not build.poses_of(scene, agent.puppet_id):
        # A puppet with no pose yet starts as it stands.
        bpy.ops.proteinblender.create_pose('EXEC_DEFAULT', pose_name=puppet.name,
                                           puppet_ids=agent.puppet_id)
    add_states(scene, agent)
    return agent


def add_rule(scene, agent, frm=None, to=None, trigger='TIMER', **values):
    r = agent.rules.add()
    r.uid = new_uid(scene)
    names = {st.name: str(st.uid) for st in agent.states}
    r.from_state = names.get(frm, str(agent.states[0].uid))
    r.to_state = names.get(to, str(agent.states[min(1, len(agent.states) - 1)].uid))
    r.trigger = trigger
    for key, value in values.items():
        setattr(r, key, value)
    agent.rule_index = len(agent.rules) - 1
    return r


def add_box(scene):
    s = settings(scene)
    if s.box is None or s.box.name not in scene.objects:
        box = bpy.data.objects.new("Simulation Box", None)
        box.empty_display_type = 'CUBE'
        scene.collection.objects.link(box)
        s.box = box
    s.box.empty_display_size = s.box_nm / 20.0
    return s.box


class PB_SIM_OT_add_agent(Operator):
    bl_idname = "pb_sim.add_agent"
    bl_label = "Make Agent"
    bl_description = "Make a puppet an agent, with a state for each of its poses"
    bl_options = {'REGISTER', 'UNDO'}

    def _puppets(self, context):
        used = {a.puppet_id for a in settings(context.scene).agents}
        items = [(p.item_id, p.name, "") for p in build.puppets(context.scene)
                 if p.item_id not in used]
        return _keep('add_agent', items or [('NONE', "No more puppets", "Make one in the Puppet Maker")])

    puppet: EnumProperty(name="Puppet", items=_puppets)

    def execute(self, context):
        puppet = next((p for p in build.puppets(context.scene) if p.item_id == self.puppet), None)
        if puppet is None:
            self.report({'WARNING'}, "Make a puppet in the Puppet Maker first")
            return {'CANCELLED'}
        agent = make_agent(context.scene, puppet)
        self.report({'INFO'}, f"{agent.name} is an agent with {len(agent.states)} states")
        return {'FINISHED'}


class PB_SIM_OT_edit(Operator):
    bl_idname = "pb_sim.edit"
    bl_label = "Edit Agents"
    bl_options = {'REGISTER', 'UNDO'}
    action: StringProperty()

    @classmethod
    def description(cls, context, p):
        return {'REMOVE_AGENT': "Remove this agent. Its puppet and poses stay",
                'STATES': "Add a state for each saved pose that has none yet",
                'REMOVE_STATE': "Remove this state",
                'ADD_STATE': "Add a state with the same shape, to give another color",
                'UP': "Move up. The first state is the one agents start in", 'DOWN': "Move down",
                'ADD_RULE': "Add a transition between two states",
                'REMOVE_RULE': "Remove this transition",
                'SHOW': "Show this state on the puppet",
                'BOX': "Add the box agents move in"}.get(p.action, "")

    def execute(self, context):
        scene = context.scene
        s, a, act = settings(scene), active_agent(scene), self.action
        if act == 'BOX':
            add_box(scene)
            return {'FINISHED'}
        if a is None:
            return {'CANCELLED'}
        if act == 'REMOVE_AGENT':
            s.agents.remove(s.agent_index)
            s.agent_index = max(0, s.agent_index - 1)
        elif act == 'STATES':
            made = add_states(scene, a)
            if not made:
                self.report({'INFO'}, "Every pose of this puppet is already a state. "
                            "Save more with Create Pose or Pose from Structure")
        elif act == 'ADD_STATE' and a.states:
            pose = a.states[min(max(a.state_index, 0), len(a.states) - 1)].pose
            st = a.states.add()
            st.uid, st.name, st.pose = new_uid(scene), f"State {len(a.states)}", pose
            st.color = PALETTE[(len(a.states) - 1) % len(PALETTE)]
            a.state_index = len(a.states) - 1
        elif act in ('REMOVE_STATE', 'UP', 'DOWN', 'SHOW') and 0 <= a.state_index < len(a.states):
            i = a.state_index
            if act == 'REMOVE_STATE':
                a.states.remove(i)
                a.state_index = max(0, i - 1)
            elif act == 'SHOW':
                return self._show(context, a, a.states[i])
            else:
                j = i + (-1 if act == 'UP' else 1)
                if 0 <= j < len(a.states):
                    a.states.move(i, j)
                    a.state_index = j
        elif act == 'ADD_RULE':
            if len(a.states) < 2:
                self.report({'WARNING'}, "A transition needs two states")
                return {'CANCELLED'}
            # Connect states in order: from the last transition's end to the next.
            order = [str(st.uid) for st in a.states]
            at = order.index(a.rules[-1].to_state) if a.rules and a.rules[-1].to_state in order else 0
            add_rule(scene, a, a.states[at].name, a.states[(at + 1) % len(order)].name)
        elif act == 'REMOVE_RULE' and 0 <= a.rule_index < len(a.rules):
            a.rules.remove(a.rule_index)
            a.rule_index = max(0, a.rule_index - 1)
        return {'FINISHED'}

    def _show(self, context, agent, st):
        from ..core.visual_style import apply_color_to_object
        scene = context.scene
        pose = build.pose_named(scene, agent, st.pose)
        if pose is None:
            self.report({'WARNING'}, f"Choose a pose for {st.name}")
            return {'CANCELLED'}
        if settings(scene).hidden:
            build.show_originals(scene)
        # This pose's entries for this puppet only: a pose can hold others too.
        bpy.ops.proteinblender.apply_pose(pose_index=list(scene.pose_library).index(pose))
        if st.use_color:
            for obj in build.members(scene, build.puppet_of(scene, agent)):
                apply_color_to_object(obj, (*st.color, 1.0))
        return {'FINISHED'}


class PB_SIM_OT_pose_from_structure(Operator):
    bl_idname = "pb_sim.pose_from_structure"
    bl_label = "Pose from Structure"
    bl_description = ("Save a pose of this agent's puppet with its parts arranged as they are "
                      "in another imported structure")
    bl_options = {'REGISTER', 'UNDO'}

    def _structures(self, context):
        from ..utils.scene_manager import ProteinBlenderScene
        mols = ProteinBlenderScene.get_instance().molecules
        agent = active_agent(context.scene)
        puppet = build.puppet_of(context.scene, agent) if agent else None
        own = set()
        if puppet:
            own = {p[0].identifier for p in map(build.part_of, build.members(context.scene, puppet)) if p}
        return _keep('structures', [(k, k.rsplit('_', 1)[0], "") for k in mols if k not in own]
                     or [('NONE', "Import another structure first", "")])

    structure: EnumProperty(name="Structure", items=_structures)
    chain: StringProperty(name="Chain", default="A")
    pose_name: StringProperty(name="Pose Name", default="On")

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        from ..utils.scene_manager import ProteinBlenderScene
        scene, agent = context.scene, active_agent(context.scene)
        mol = ProteinBlenderScene.get_instance().molecules.get(self.structure)
        puppet = build.puppet_of(scene, agent) if agent else None
        if mol is None or puppet is None:
            self.report({'WARNING'}, "Import the structure to copy the pose from first")
            return {'CANCELLED'}
        if build.pose_named(scene, agent, self.pose_name):
            self.report({'ERROR'}, f'This puppet already has a pose "{self.pose_name}"')
            return {'CANCELLED'}
        try:
            pose, rmsd = build.pose_from_structure(context, puppet, mol, self.chain.strip(), self.pose_name)
        except (ValueError, RuntimeError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        add_states(scene, agent)
        self.report({'INFO'}, f'Saved pose "{pose.name}": parts match within {rmsd:.1f} Å')
        return {'FINISHED'}


class PB_SIM_OT_sites_from_complex(Operator):
    bl_idname = "pb_sim.sites_from_complex"
    bl_label = "Binding Sites from Complex"
    bl_description = ("Fill in both agents' binding sites from an imported structure of the two "
                      "bound together")
    bl_options = {'REGISTER', 'UNDO'}

    def _structures(self, context):
        from ..utils.scene_manager import ProteinBlenderScene
        return _keep('complexes', [(k, k.rsplit('_', 1)[0], "")
                                   for k in ProteinBlenderScene.get_instance().molecules]
                     or [('NONE', "Import a complex first", "")])

    def _others(self, context):
        agent = active_agent(context.scene)
        return _keep('others', [(str(a.uid), a.name, "") for a in settings(context.scene).agents
                                if a != agent] or [('0', "Make another agent first", "")])

    structure: EnumProperty(name="Complex", items=_structures)
    chain: StringProperty(name="This Agent's Chain", default="A")
    other: EnumProperty(name="Binds", items=_others)
    other_chain: StringProperty(name="Its Chain", default="B")

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        from ..utils.scene_manager import ProteinBlenderScene
        agent = active_agent(context.scene)
        other = by_uid(settings(context.scene).agents, self.other)
        mol = ProteinBlenderScene.get_instance().molecules.get(self.structure)
        if agent is None or other is None or mol is None:
            self.report({'WARNING'}, "This needs two agents and an imported complex")
            return {'CANCELLED'}
        try:
            a, b = build.interface(mol, self.chain.strip(), self.other_chain.strip())
        except KeyError as exc:
            self.report({'ERROR'}, f"That structure has no protein chain {exc}")
            return {'CANCELLED'}
        if not a or not b:
            self.report({'ERROR'}, "Those chains do not touch in that structure")
            return {'CANCELLED'}
        agent.site, other.site = build.ranges_text(a), build.ranges_text(b)
        self.report({'INFO'}, f"{agent.name}: {len(a)} residues, {other.name}: {len(b)} residues")
        return {'FINISHED'}


def frame_box(context):
    """Select the box alone and bring it into view."""
    box = settings(context.scene).box
    for obj in context.selected_objects:
        obj.select_set(False)
    box.select_set(True)
    context.view_layer.objects.active = box
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            region = next((r for r in area.regions if r.type == 'WINDOW'), None)
            if area.type == 'VIEW_3D' and region is not None:
                with context.temp_override(window=window, area=area, region=region):
                    bpy.ops.view3d.view_selected()


class PB_SIM_OT_simulate(Operator):
    bl_idname = "pb_sim.simulate"
    bl_label = "Simulate"
    bl_description = "Run the agents and make keyframed copies. Replaces only the last run's copies"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        context.window.cursor_set('WAIT') if context.window else None
        try:
            build.simulate(context)
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        finally:
            context.window.cursor_set('DEFAULT') if context.window else None
        frame_box(context)
        self.report({'INFO'}, settings(context.scene).summary)
        return {'FINISHED'}


class PB_SIM_OT_clear(Operator):
    bl_idname = "pb_sim.clear"
    bl_label = "Clear"
    bl_description = "Remove the simulated copies and show the originals again"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        build.clear(context.scene)
        return {'FINISHED'}


class PB_SIM_OT_bump_example(Operator):
    bl_idname = "pb_sim.bump_example"
    bl_label = "Load Bump Example"
    bl_description = ("Download two small proteins and set them up to change color when they "
                      "bump into each other")
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        from .example import load_bump
        try:
            load_bump(context)
        except Exception as exc:      # a failed download, most likely
            self.report({'ERROR'}, f"Could not load the example: {exc}")
            return {'CANCELLED'}
        self.report({'INFO'}, "Ready: press Simulate, then Play")
        return {'FINISHED'}


class PB_SIM_OT_example(Operator):
    bl_idname = "pb_sim.example"
    bl_label = "Load EF-Tu Example"
    bl_description = ("Download E. coli EF-Tu and EF-Ts and set up puppets, poses and brains, "
                      "using the same steps as the menus")
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        from .example import load
        try:
            load(context)
        except Exception as exc:      # a failed download, most likely
            self.report({'ERROR'}, f"Could not load the example: {exc}")
            return {'CANCELLED'}
        self.report({'INFO'}, "EF-Tu and EF-Ts are ready: press Simulate")
        return {'FINISHED'}


CLASSES = (PB_SIM_OT_add_agent, PB_SIM_OT_edit, PB_SIM_OT_pose_from_structure,
           PB_SIM_OT_sites_from_complex, PB_SIM_OT_simulate, PB_SIM_OT_clear, PB_SIM_OT_bump_example,
           PB_SIM_OT_example)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        if getattr(cls, "is_registered", False):
            bpy.utils.unregister_class(cls)
