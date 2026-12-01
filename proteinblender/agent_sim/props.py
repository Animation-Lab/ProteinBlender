"""What the Agents and Simulation menus store on the scene."""

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty,
                       FloatVectorProperty, IntProperty, PointerProperty, StringProperty)
from bpy.types import PropertyGroup

# Blender keeps no reference to the strings a dynamic enum returns.
_kept = {}


def _keep(key, items):
    _kept[key] = items
    return items


def settings(scene):
    return scene.pb_agent_sim


def new_uid(scene):
    s = settings(scene)
    s.last_uid += 1
    return s.last_uid


def by_uid(collection, uid):
    return next((x for x in collection if str(x.uid) == str(uid)), None)


def agent_of(rule):
    """The agent a rule belongs to."""
    s = settings(rule.id_data)
    return next((a for a in s.agents for r in a.rules if r == rule), None)


def _state_items(agent, extra=()):
    return list(extra) + [(str(s.uid), s.name, "", 'NONE', s.uid)
                          for s in (agent.states if agent else ())]


def own_states(self, context):
    return _keep(('own', self.as_pointer()),
                 _state_items(agent_of(self)) or [('0', "No states yet", "", 'NONE', 0)])


def partner_agents(self, context):
    s = settings(self.id_data)
    return _keep(('agents', self.as_pointer()),
                 [('0', "Choose an agent", "", 'NONE', 0)] +
                 [(str(a.uid), a.name, "", 'NONE', a.uid) for a in s.agents])


def partner_states(self, context):
    agent = by_uid(settings(self.id_data).agents, self.partner)
    return _keep(('pstates', self.as_pointer()),
                 _state_items(agent, [('0', "Any state", "", 'NONE', 0)]))


def partner_results(self, context):
    agent = by_uid(settings(self.id_data).agents, self.partner)
    return _keep(('pto', self.as_pointer()),
                 _state_items(agent, [('0', "Stays as it is", "", 'NONE', 0)]))


class PB_SIM_State(PropertyGroup):
    uid: IntProperty()
    name: StringProperty(name="State", default="State")
    pose: StringProperty(name="Pose", description="Saved pose the agent takes in this state")
    use_color: BoolProperty(name="Own Color", default=True,
                            description="Color the whole agent in this state. Off: use the pose's colors")
    color: FloatVectorProperty(name="Color", subtype='COLOR', size=3, min=0, max=1,
                               default=(0.8, 0.8, 0.8))
    blend: IntProperty(name="Change Over", default=12, min=1, max=500,
                       description="Frames the agent takes to change into this state")


class PB_SIM_Rule(PropertyGroup):
    uid: IntProperty()
    from_state: EnumProperty(name="From", items=own_states)
    to_state: EnumProperty(name="To", items=own_states)
    trigger: EnumProperty(name="When", items=[
        ('TIMER', "After a time", "Change after waiting in the state", 'TIME', 0),
        ('MEET', "Touches another agent", "Change on touching a chosen agent", 'PIVOT_INDIVIDUAL', 1)])
    wait: IntProperty(name="Wait (frames)", default=48, min=1, max=100000)
    random_wait: BoolProperty(name="Random", description="Treat the wait as an average, "
                              "so agents do not all change together")
    release: BoolProperty(name="Let go of partner", description="Release the agent it is stuck to")
    partner: EnumProperty(name="Agent", items=partner_agents)
    partner_state: EnumProperty(name="In state", items=partner_states)
    partner_to: EnumProperty(name="Partner becomes", items=partner_results)
    reach: FloatProperty(name="Within (nm)", default=0.6, min=0.1, max=20, precision=2,
                         description="Largest gap between the two surfaces that counts as touching")
    facing: BoolProperty(name="Only if binding sites face each other", default=False)
    cone: FloatProperty(name="Facing within", default=1.0471976, min=0.0873, max=3.14159,
                        subtype='ANGLE', description="How far off a site may point and still bind")
    stick: BoolProperty(name="Stick together", default=True,
                        description="Hold on exactly where the two met")


class PB_SIM_Agent(PropertyGroup):
    uid: IntProperty()
    name: StringProperty(name="Agent")
    puppet_id: StringProperty()
    states: CollectionProperty(type=PB_SIM_State)
    state_index: IntProperty()
    rules: CollectionProperty(type=PB_SIM_Rule)
    rule_index: IntProperty()
    count: IntProperty(name="Number", default=1, min=0, max=200,
                       description="How many of this agent are in the box")
    speed: FloatProperty(name="Speed", default=1.0, min=0.0, max=20,
                         description="Brownian motion of this agent: 1 is its natural speed for its size")
    site: StringProperty(name="Binding Site",
                         description="Residues that bind, such as 20-35,112. Empty: the whole surface")


class PB_SIM_Settings(PropertyGroup):
    last_uid: IntProperty()
    agents: CollectionProperty(type=PB_SIM_Agent)
    agent_index: IntProperty()
    box: PointerProperty(type=bpy.types.Object)
    box_nm: FloatProperty(name="Box Size (nm)", default=24, min=4, max=1000,
                          update=lambda self, context: _resize(self))
    frame_start: IntProperty(name="Start", default=1, min=0)
    frames: IntProperty(name="Frames", default=250, min=2, max=20000)
    seed: IntProperty(name="Seed", default=1, min=0, description="Change it for a different run")
    ns_per_frame: FloatProperty(name="Motion per Frame (ns)", default=0.5, min=0.01, max=100,
                                description="Brownian time each frame covers")
    skip_wait: BoolProperty(name="Skip the Wait", default=False,
                            description="Run the walk unseen until two agents first stick, "
                                        "then keep the stretch around it")
    hide_originals: BoolProperty(name="Hide Originals", default=True,
                                 description="Hide the puppets and structures the agents are copied from")
    hidden: StringProperty()
    output: PointerProperty(type=bpy.types.Collection)
    summary: StringProperty()
    signature: StringProperty()


def _resize(s):
    if s.box:
        s.box.empty_display_size = s.box_nm / 20.0     # half an edge; 10 nm is 1 unit


CLASSES = (PB_SIM_State, PB_SIM_Rule, PB_SIM_Agent, PB_SIM_Settings)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.pb_agent_sim = PointerProperty(type=PB_SIM_Settings)


def unregister():
    if hasattr(bpy.types.Scene, "pb_agent_sim"):
        del bpy.types.Scene.pb_agent_sim
    for cls in reversed(CLASSES):
        if getattr(cls, "is_registered", False):
            bpy.utils.unregister_class(cls)
