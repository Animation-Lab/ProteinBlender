"""Throwaway prototype of the brain editor (not part of the add-on).

Registers a custom node tree with Pose, Wait, Check Proximity & Orientation,
Check (chance) and Action nodes and lays out the enzyme flowchart from
../enzyme-flowchart.png. Pose pictures come from ./img.

Run:  blender --factory-startup --python brain_editor_prototype.py
Opens a window, shows the tree full screen, screenshots it and quits.
With -b it saves, reopens and edits the tree instead. Outputs go to the
system temp folder.
"""
import bpy,os,sys,traceback,tempfile
from bpy.props import *
H=os.path.dirname(os.path.abspath(__file__)); OUT=tempfile.gettempdir(); import bpy.utils.previews
PC=bpy.utils.previews.new()
for f in os.listdir(H+'/img'): PC.load(f[:-4],os.path.join(H,'img',f),'IMAGE')
def fix():
    for t in bpy.data.node_groups:
        if t.bl_idname=='PBBrainTree':
            for l in t.links: l.is_valid=True
    for w in bpy.context.window_manager.windows:
        for a in w.screen.areas:
            if a.type=='NODE_EDITOR': a.tag_redraw()
class Tree(bpy.types.NodeTree):
    bl_idname='PBBrainTree'; bl_label='Brain Editor'; bl_icon='NODETREE'
    def update(self):
        if not bpy.app.timers.is_registered(fix): bpy.app.timers.register(fix,first_interval=.01)
class Flow(bpy.types.NodeSocket):
    bl_idname='PBFlow'; bl_label='Flow'
    kind: StringProperty(default='')
    def draw(self,c,l,n,t): l.label(text=t)
    def draw_color(self,c,n): return {'Pass':(.45,.75,.25,1),'Fail':(.9,.25,.2,1)}.get(self.name,(.8,.8,.85,1))
    @classmethod
    def draw_color_simple(cls): return (.8,.8,.85,1)
class Base:
    @classmethod
    def poll(cls,t): return t.bl_idname=='PBBrainTree'
    def ins(self):
        s=self.inputs.new('PBFlow','In'); s.link_limit=0
class Pose(Base,bpy.types.Node):
    bl_idname='PBPose'; bl_label='Pose'
    img: StringProperty()
    start: BoolProperty(name='Start here')
    def init(self,c): self.ins(); o=self.outputs.new('PBFlow','Next'); self.width=150
    def draw_buttons(self,c,l):
        if self.img: l.template_icon(icon_value=PC[self.img].icon_id,scale=6)
        l.prop(self,'start')
class Wait(Base,bpy.types.Node):
    bl_idname='PBWait'; bl_label='Wait'
    half: FloatProperty(name='Half-life (frames)',default=40)
    def init(self,c): self.ins(); self.outputs.new('PBFlow','Then'); self.width=170
    def draw_buttons(self,c,l): l.prop(self,'half')
class Meet(Base,bpy.types.Node):
    bl_idname='PBMeet'; bl_label='Check Proximity & Orientation'
    partner: StringProperty(name='Partner',default='Substrate'); within: FloatProperty(name='Within (nm)',default=.6); ang: FloatProperty(name='Facing within',default=60)
    def init(self,c): self.ins(); self.outputs.new('PBFlow','Pass'); self.outputs.new('PBFlow','Fail'); self.width=215
    def draw_buttons(self,c,l):
        for p in('partner','within','ang'): l.prop(self,p)
class Chance(Base,bpy.types.Node):
    bl_idname='PBChance'; bl_label='Check'
    k: FloatProperty(name='Rate k (per frame)',default=.05,precision=3)
    def init(self,c): self.ins(); self.outputs.new('PBFlow','Pass'); self.outputs.new('PBFlow','Fail'); self.width=190
    def draw_buttons(self,c,l): l.prop(self,'k'); l.label(text='P(t) = 1 - e^(-kt)')
class Act(Base,bpy.types.Node):
    bl_idname='PBAct'; bl_label='Action'
    def init(self,c): self.ins(); self.outputs.new('PBFlow','Then'); self.width=150
CL=(Tree,Flow,Pose,Wait,Meet,Chance,Act)
for c in CL: bpy.utils.register_class(c)
t=bpy.data.node_groups.new('Enzyme brain','PBBrainTree'); t.use_fake_user=True
def N(ty,label,x,y,**k):
    n=t.nodes.new(ty); n.label=label; n.location=(x,y)
    for a,b in k.items(): setattr(n,a,b)
    return n
def col(n,c): n.use_custom_color=True; n.color=c
s1=N('PBPose','State 1',0,0,img='s1',start=True); s2=N('PBPose','State 2',0,-330,img='s2')
w1=N('PBWait','Half-life 1 to 2',230,60); w2=N('PBWait','Half-life 2 to 1',230,-120)
m=N('PBMeet','Check Proximity & Orientation',230,-330); k1=N('PBChance','Check Binding (kon)',500,-330)
b=N('PBAct','Bind',740,-330); es=N('PBPose','State 2*: Complex ES',740,-60,img='es')
k2=N('PBChance','Check Binding (koff)',940,-60); rel=N('PBAct','Release',940,-330)
a1=N('PBPose','Transition 1',1180,60,img='ts1'); a2=N('PBPose','Transition 2',1370,60,img='ts2'); a3=N('PBPose','Transition 3',1560,60,img='ts3')
k3=N('PBChance','Check Reaction (kcat)',1760,60); ep=N('PBPose','Complex EP',2000,60,img='ep'); rp=N('PBAct','Release Product',2000,-230); rn=N('PBAct','Release (No Rxn)',1760,-230)
for n in (rel,rp,rn,b): col(n,(.25,.28,.36))
for n in (m,k1,k2,k3): col(n,(.16,.22,.42))
f=t.nodes.new('NodeFrame'); f.label='Transition states (point of no return)'
for n in(a1,a2,a3): n.parent=f
L=lambda o,i,s=0: t.links.new(o.outputs[s],i.inputs[0])
L(s1,w1);L(w1,s2);L(s2,w2);L(w2,s1);L(s2,m);L(m,k1);L(m,s1,1);L(k1,b);L(k1,s1,1);L(b,es);L(es,k2);L(k2,a1);L(k2,rel,1);L(rel,s1);L(a1,a2);L(a2,a3);L(a3,k3);L(k3,ep);L(k3,rn,1);L(ep,rp);L(rp,s1);L(rn,s1)
out=[]
def rep(tag): out.append('%s %s links %d invalid %s'%(tag,bpy.app.version_string,len(t.links),[(l.from_node.label,l.to_node.label) for l in t.links if not l.is_valid]))
rep('made')
# one output to several targets, one input from several
out.append('links kept') ; out.append('s1 inputs %d, s2 outputs %d'%(len(s1.inputs[0].links),len(s2.outputs[0].links)))
def save(): open(os.path.join(OUT,'brain_prototype_%s.txt'%bpy.app.version_string[:3]),'w').write('\n'.join(out))
if bpy.app.background:
    bpy.context.view_layer.update(); rep('updated')
    p=os.path.join(OUT,'brain_prototype.blend'); bpy.ops.wm.save_as_mainfile(filepath=p); bpy.ops.wm.open_mainfile(filepath=p); t=bpy.data.node_groups['Enzyme brain']; rep('reopened'); t.links.remove(t.links[-1]); t.links.new(t.nodes['Pose'].outputs[0],t.nodes['Wait'].inputs[0]); t.nodes.new('PBAct'); rep('after edit'); save()
else:
    st=[0]
    def run():
        st[0]+=1
        try:
            w=bpy.context.window_manager.windows[0]
            if st[0]==2:
                a=max(w.screen.areas,key=lambda a:a.width*a.height); a.ui_type='PBBrainTree'; a.spaces.active.node_tree=t
            if st[0]==3:
                a=max(w.screen.areas,key=lambda a:a.width*a.height)
                with bpy.context.temp_override(window=w,area=a,region=next(r for r in a.regions if r.type=='WINDOW')):
                    bpy.ops.screen.screen_full_area()
            if st[0]==5:
                a=w.screen.areas[0]
                with bpy.context.temp_override(window=w,area=a,region=next(r for r in a.regions if r.type=='WINDOW')): bpy.ops.node.select_all(action='DESELECT'); bpy.ops.node.view_all()
            if st[0]==7: t.links.remove(next(l for l in t.links if l.from_node.label=='Release')); L(next(n for n in t.nodes if n.label=='Release'),s1); a=w.screen.areas[0]; a.spaces.active.show_region_ui=False
            if st[0]==8: bpy.ops.screen.screenshot(filepath=os.path.join(OUT,'brain_prototype.png')); rep('gui')
            if st[0]==9: save(); bpy.ops.wm.quit_blender(); return None
        except Exception: out.append(traceback.format_exc()); save(); bpy.ops.wm.quit_blender(); return None
        return 1
    bpy.app.timers.register(run,first_interval=1.5)
