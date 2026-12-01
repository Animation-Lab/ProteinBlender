"""Puppets and poses in, keyframed copies out."""

import hashlib
import json

import bpy
import numpy as np
from mathutils import Euler, Matrix, Quaternion, Vector

from . import engine
from .props import by_uid, settings

NM_PER_BU = 10.0
BEADS = 40
# A small protein gets more and smaller beads, set into its surface, so two of
# them meet where they are drawn to. It costs little at this size.
SMALL_NM, SMALL_BEADS = 3.2, 160
MATERIAL = "PB Agent Color"
OUTPUT = "Agent Simulation"


# ------------------------------------------------------------------ puppets
def puppets(scene):
    return [it for it in scene.outliner_items
            if it.item_type == 'PUPPET' and it.item_id != 'puppets_separator']


def puppet_of(scene, agent):
    return next((p for p in puppets(scene) if p.item_id == agent.puppet_id), None)


def members(scene, puppet):
    from ..utils.chain_utils import get_puppet_member_objects
    from ..utils.scene_manager import ProteinBlenderScene
    return get_puppet_member_objects(scene, ProteinBlenderScene.get_instance(), puppet)


def poses_of(scene, puppet_id):
    return [p for p in scene.pose_library if puppet_id in p.puppet_ids.split(',')]


def pose_named(scene, agent, name):
    return next((p for p in poses_of(scene, agent.puppet_id) if p.name == name), None)


def pose_entries(pose, puppet_id):
    """{object name: (matrix in the controller's space, color)}"""
    out = {}
    for t in pose.transforms:
        if t.puppet_id == puppet_id and not t.is_controller:
            m = Matrix.LocRotScale(Vector(t.location), Euler(t.rotation_euler), Vector(t.scale))
            out[t.object_name] = (m, tuple(t.color)[:3] if t.has_color else None)
    return out


# ----------------------------------------------------------------- checklist
def problems(scene):
    """What is stopping Simulate, each as a sentence saying what to do."""
    s = settings(scene)
    out = []
    if not s.agents:
        return ["Make a puppet an agent in the Agents menu"]
    if not any(a.count for a in s.agents):
        out.append("Set how many of an agent to put in the box")
    if s.box is None or s.box.name not in scene.objects:
        out.append("Press Add Box")
    for a in s.agents:
        puppet = puppet_of(scene, a)
        if puppet is None:
            out.append(f"{a.name}: its puppet was deleted. Remove this agent")
            continue
        if not a.states:
            out.append(f"{a.name}: press Add States from Poses")
        have = {o.name for o in members(scene, puppet)}
        for st in a.states:
            pose = pose_named(scene, a, st.pose)
            if pose is None:
                out.append(f"{a.name}, {st.name}: choose a pose")
            elif have - set(pose_entries(pose, a.puppet_id)):
                out.append(f"{a.name}, {st.name}: the pose is missing a part. Save it again")
        for r in a.rules:
            text = rule_problem(s, a, r)
            if text:
                out.append(f"{a.name}: {text}")
        if a.site.strip():
            try:
                parse_site(a.site)
            except ValueError:
                out.append(f"{a.name}: type its binding site like 20-35,112")
    return out


def rule_problem(s, agent, rule):
    if not by_uid(agent.states, rule.from_state) or not by_uid(agent.states, rule.to_state):
        return "a transition needs a From and a To state"
    if rule.trigger == 'MEET' and by_uid(s.agents, rule.partner) is None:
        return "choose which agent it touches"
    return ""


def parse_site(text):
    out = set()
    for part in text.replace(' ', '').split(','):
        if part:
            lo, _, hi = part.partition('-')
            out.update(range(int(lo), int(hi or lo) + 1))
    return out


def rule_text(s, agent, rule):
    a, b = by_uid(agent.states, rule.from_state), by_uid(agent.states, rule.to_state)
    head = f"{a.name if a else '?'} → {b.name if b else '?'}"
    if rule.trigger == 'TIMER':
        return (f"{head}  after {'about ' if rule.random_wait else ''}{rule.wait} frames"
                + (", lets go" if rule.release else ""))
    other = by_uid(s.agents, rule.partner)
    if other is None:
        return f"{head}  on touching ?"
    st = by_uid(other.states, rule.partner_state)
    return f"{head}  on touching {other.name}" + (f" ({st.name})" if st else "")


def signature(scene):
    """Everything a run depends on, so the menu can say it is out of date."""
    s = settings(scene)

    def dump(item, skip=()):
        out = {}
        for p in item.bl_rna.properties:
            key = p.identifier
            if key in skip or key in ('rna_type', 'state_index', 'rule_index') or p.type == 'POINTER':
                continue
            v = getattr(item, key)
            if p.type == 'COLLECTION':
                v = [dump(x) for x in v]
            elif getattr(p, 'is_array', False):
                v = [round(float(x), 5) for x in v]
            out[key] = v
        return out
    data = dump(s, ('summary', 'signature', 'hidden', 'agent_index', 'last_uid'))
    poses = []
    for a in s.agents:
        for st in a.states:
            pose = pose_named(scene, a, st.pose)
            if pose:
                poses.append([[n, [round(v, 5) for row in m for v in row], c] for n, (m, c)
                              in sorted(pose_entries(pose, a.puppet_id).items())])
    return hashlib.sha1(json.dumps([data, poses], default=str).encode()).hexdigest()


# -------------------------------------------------------------------- shapes
def _baked_mesh(obj, depsgraph, name):
    """What the object draws, as a plain mesh in the object's own space."""
    ev = obj.evaluated_get(depsgraph)
    mesh = bpy.data.meshes.new_from_object(ev, preserve_all_data_layers=False,
                                           depsgraph=depsgraph)
    # Spheres come out as a point cloud, which a mesh conversion drops.
    geometry = ev.evaluated_geometry()      # owns the cloud: keep it while reading
    cloud = geometry.pointcloud
    if cloud is not None and len(cloud.points):
        mesh = _with_spheres(mesh, cloud)
    if mesh is None or not mesh.polygons:
        if mesh is not None:
            bpy.data.meshes.remove(mesh)
        raise ValueError(f"{obj.name} draws nothing to copy. Make sure its eye is open, and set its "
                         "style to Surface, Cartoon, Ribbon or Spheres")
    mesh.name = name
    mesh.materials.clear()
    mesh.materials.append(_material())
    return mesh


def _with_spheres(mesh, cloud):
    """``mesh`` (or None) with a ball added for every point of ``cloud``."""
    import bmesh
    n = len(cloud.points)
    co, radius = np.empty(n * 3), np.empty(n)
    cloud.attributes['position'].data.foreach_get('vector', co)
    if 'radius' in cloud.attributes:
        cloud.attributes['radius'].data.foreach_get('value', radius)
    else:
        radius[:] = 0.015
    co = co.reshape(-1, 3)
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=2 if n < 8000 else 1, radius=1.0)
    bm.verts.ensure_lookup_table()
    unit = np.array([v.co for v in bm.verts])
    tris = np.array([[v.index for v in f.verts] for f in bm.faces])
    bm.free()
    verts = (co[:, None] + radius[:, None, None] * unit).reshape(-1, 3)
    faces = (np.arange(n)[:, None, None] * len(unit) + tris).reshape(-1, 3)
    if mesh is not None and mesh.vertices:
        # Keep what else is drawn, such as sticks: triangles after the balls.
        mesh.calc_loop_triangles()
        extra = np.empty(len(mesh.loop_triangles) * 3, np.int32)
        mesh.loop_triangles.foreach_get('vertices', extra)
        faces = np.concatenate([faces, extra.reshape(-1, 3) + len(verts)])
        verts = np.concatenate([verts, _verts(mesh)])
    if mesh is not None:
        bpy.data.meshes.remove(mesh)
    out = bpy.data.meshes.new("spheres")
    out.vertices.add(len(verts))
    out.vertices.foreach_set('co', verts.ravel())
    out.loops.add(len(faces) * 3)
    out.loops.foreach_set('vertex_index', faces.ravel().astype(np.int32))
    out.polygons.add(len(faces))
    out.polygons.foreach_set('loop_start', np.arange(0, len(faces) * 3, 3, dtype=np.int32))
    out.update(calc_edges=True)
    out.validate()
    out.shade_smooth()
    return out


def _material():
    mat = bpy.data.materials.get(MATERIAL)
    if mat is None:
        mat = bpy.data.materials.new(MATERIAL)
        tree = mat.node_tree
        bsdf = next(n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED')
        bsdf.inputs["Roughness"].default_value = 0.55
        info = tree.nodes.new("ShaderNodeObjectInfo")
        info.location = (bsdf.location.x - 250, bsdf.location.y)
        bsdf = next(n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED')
        info = next(n for n in tree.nodes if n.type == 'OBJECT_INFO')
        tree.links.new(info.outputs["Color"], bsdf.inputs["Base Color"])
    return mat


def beads_of(points, count=BEADS, rounds=8):
    """Cluster points into beads. Returns centres and one radius covering the mesh."""
    rng = np.random.default_rng(0)
    if len(points) > 3000:
        points = points[rng.choice(len(points), 3000, replace=False)]
    count = min(count, len(points))
    centres = [points[0]]
    near = ((points - centres[0]) ** 2).sum(1)
    for _ in range(count - 1):
        centres.append(points[int(near.argmax())])
        near = np.minimum(near, ((points - centres[-1]) ** 2).sum(1))
    centres = np.array(centres)
    for _ in range(rounds):
        d = ((points[:, None] - centres[None]) ** 2).sum(-1)
        label = d.argmin(1)
        for k in range(count):
            if (label == k).any():
                centres[k] = points[label == k].mean(0)
    dist = np.sqrt(((points[:, None] - centres[None]) ** 2).sum(-1).min(1))
    return centres, float(np.percentile(dist, 80))


def _inset(centres, depth):
    """Move beads on a surface inward, so the beads' tops lie on it."""
    middle = centres.mean(0)
    away = centres - middle
    length = np.linalg.norm(away, axis=1, keepdims=True)
    return middle + away * np.maximum(0.0, 1 - depth / np.maximum(length, 1e-9))


def _verts(mesh):
    co = np.empty(len(mesh.vertices) * 3)
    mesh.vertices.foreach_get('co', co)
    return co.reshape(-1, 3)


def _site_points(obj, residues):
    """Drawn positions, in the object's space, of its residues' alpha carbons."""
    from ..core.domain_space import get_pivot
    attrs = obj.data.attributes
    if 'res_id' not in attrs or 'is_alpha_carbon' not in attrs:
        return np.zeros((0, 3))
    n = len(obj.data.vertices)
    res, ca, chain = np.zeros(n, np.int32), np.zeros(n, bool), np.zeros(n, np.int32)
    attrs['res_id'].data.foreach_get('value', res)
    attrs['is_alpha_carbon'].data.foreach_get('value', ca)
    attrs['chain_id'].data.foreach_get('value', chain)
    keep = ca & np.isin(res, list(residues))
    part = part_of(obj)
    if part:
        _mol, letter, start, end = part
        keep &= (res >= start) & (res <= end)
        names = list(obj.get('chain_ids') or [])
        if letter in names:
            keep &= chain == names.index(letter)
    return _verts(obj.data)[keep] - np.array(get_pivot(obj))


def part_of(obj):
    """(molecule wrapper, chain letter, first, last residue) of a chain or domain."""
    from ..utils.scene_manager import ProteinBlenderScene
    for mol in ProteinBlenderScene.get_instance().molecules.values():
        for d in mol.domains.values():
            if d.object == obj:
                return mol, str(d.chain_id), d.start, d.end
    return None


class Shape:
    """One agent type ready to simulate and copy."""

    def __init__(self, scene, agent, depsgraph):
        self.agent = agent
        puppet = puppet_of(scene, agent)
        objs = members(scene, puppet)
        self.names = [o.name for o in objs]
        self.meshes = [_baked_mesh(o, depsgraph, f"{agent.name} {o.name}") for o in objs]
        self.states = list(agent.states)
        self.poses = [pose_entries(pose_named(scene, agent, st.pose), agent.puppet_id)
                      for st in self.states]
        if not objs:
            raise ValueError(f"{agent.name}: its puppet has no parts")
        drawn = np.concatenate([self._to(0, o.name, _verts(m)) for o, m in zip(objs, self.meshes)])
        reach = np.linalg.norm(drawn - drawn.mean(0), axis=1).max() * NM_PER_BU
        small = reach < SMALL_NM
        per = max(6, (SMALL_BEADS if small else BEADS) // len(objs))
        parts = [beads_of(_verts(m), per) for m in self.meshes]
        radius = max(r for _c, r in parts) * NM_PER_BU
        if small:
            parts = [(_inset(c, radius / NM_PER_BU), r) for c, r in parts]
        # Every state is drawn about its own middle: the root is the agent's centre.
        mean = [np.concatenate([self._to(st, n, c) for n, (c, _r) in zip(self.names, parts)]).mean(0)
                for st in range(len(self.states))]
        self.offset = Vector(mean[0]) if mean else Vector()
        beads = tuple(np.concatenate([self._to(st, n, c) for n, (c, _r) in zip(self.names, parts)])
                      * NM_PER_BU - np.array(self.offset) * NM_PER_BU
                      for st in range(len(self.states)))
        site = None
        if agent.site.strip():
            residues = parse_site(agent.site)
            pts = [self._to(0, o.name, _site_points(o, residues)) for o in objs]
            pts = np.concatenate(pts) if pts else np.zeros((0, 3))
            if not len(pts):
                raise ValueError(f"{agent.name}: none of its binding site residues are in the puppet")
            site = tuple(pts.mean(0) - np.array(self.offset))
        self.beads, self.radius, self.site = beads, radius, site

    def _to(self, state, name, points):
        m = np.array(self.poses[state][name][0])
        return points @ m[:3, :3].T + m[:3, 3]

    def local(self, state, i):
        return Matrix.Translation(-self.offset) @ self.poses[state][self.names[i]][0]

    def color(self, state, i):
        st = self.states[state]
        own = self.poses[state][self.names[i]][1]
        c = tuple(st.color) if st.use_color or own is None else own
        return (*c, 1.0)

    def index(self, uid):
        return next((i for i, s in enumerate(self.states) if str(s.uid) == str(uid)), -1)


def agent_types(scene, shapes):
    s = settings(scene)
    index = {str(sh.agent.uid): i for i, sh in enumerate(shapes)}
    out = []
    for sh in shapes:
        rules = []
        for r in sh.agent.rules:
            pt = index.get(r.partner, -1)
            if r.trigger == 'MEET' and pt < 0:
                continue
            other = shapes[pt] if pt >= 0 else None
            if r.trigger == 'TIMER':
                # What the released partner becomes is asked of whichever it holds.
                rules.append(engine.Rule(sh.index(r.from_state), sh.index(r.to_state),
                                         wait=r.wait, random_wait=r.random_wait, release=r.release,
                                         partner_type=pt,
                                         partner_to=other.index(r.partner_to) if other and r.release else -1))
            else:
                rules.append(engine.Rule(
                    sh.index(r.from_state), sh.index(r.to_state), engine.MEET, partner_type=pt,
                    partner_state=other.index(r.partner_state), partner_to=other.index(r.partner_to),
                    reach=r.reach, facing=r.facing, cone_deg=float(np.degrees(r.cone)),
                    stick=r.stick))
        out.append(engine.AgentType(sh.agent.name, sh.agent.count, sh.beads, sh.radius,
                                    tuple(rules), sh.agent.speed, sh.site))
    return out


# -------------------------------------------------------------------- output
def _curve(action, obj, path, index, frames, values, kind='LINEAR'):
    fc = action.fcurve_ensure_for_datablock(obj, path, index=index)
    n = len(frames)
    fc.keyframe_points.add(n)
    co = np.empty(n * 2)
    co[0::2], co[1::2] = frames, values
    fc.keyframe_points.foreach_set('co', co)
    code = bpy.types.Keyframe.bl_rna.properties['interpolation'].enum_items[kind].value
    fc.keyframe_points.foreach_set('interpolation', np.full(n, code, np.int32))
    fc.update()


def _action(obj):
    obj.animation_data_create()
    obj.animation_data.action = bpy.data.actions.new(obj.name)
    return obj.animation_data.action


def _continuous(quats):
    q = np.array(quats, float)
    for i in range(1, len(q)):
        if q[i] @ q[i - 1] < 0:
            q[i] = -q[i]
    return q


def clear(scene):
    """Remove the last run's copies and show what was hidden for it."""
    s = settings(scene)
    coll = s.output
    if coll is not None:
        data, actions = set(), set()
        for obj in list(coll.objects):
            if obj.animation_data and obj.animation_data.action:
                actions.add(obj.animation_data.action)
            if obj.data:
                data.add(obj.data)
            bpy.data.objects.remove(obj, do_unlink=True)
        for a in actions:
            if not a.users or a.users == a.use_fake_user:
                bpy.data.actions.remove(a)
        for d in data:
            if not d.users:
                bpy.data.meshes.remove(d)
        bpy.data.collections.remove(coll)
    show_originals(scene)
    s.output, s.summary, s.signature = None, "", ""


def show_originals(scene):
    s = settings(scene)
    for name, hidden, render in json.loads(s.hidden or "[]"):
        obj = bpy.data.objects.get(name)
        if obj is not None and obj.name in bpy.context.view_layer.objects:
            obj.hide_set(hidden)
            obj.hide_render = render
    s.hidden = ""
    _refresh_outliner()


def _refresh_outliner():
    """The outliner's eyes follow what was just hidden or shown."""
    from ..utils.scene_manager import ProteinBlenderScene, build_outliner_hierarchy
    # Just after a file opens, the proteins are not registered yet, and a
    # rebuild then would drop their rows.
    if ProteinBlenderScene.get_instance().molecules:
        build_outliner_hierarchy(bpy.context)


def _hide_originals(scene):
    from ..utils.scene_manager import ProteinBlenderScene
    roots = [m.object for m in ProteinBlenderScene.get_instance().molecules.values() if m.object]
    objs = {o for r in roots for o in (r, *r.children_recursive)}
    for p in puppets(scene):
        c = bpy.data.objects.get(p.controller_object_name)
        if c:
            objs |= {c, *c.children_recursive}
    for m in ProteinBlenderScene.get_instance().molecules.values():
        objs |= {d.object for d in m.domains.values() if d.object}
    saved = []
    for o in objs:
        if o.name in bpy.context.view_layer.objects:
            saved.append([o.name, o.hide_get(), o.hide_render])
            o.hide_set(True)
            o.hide_render = True
    settings(scene).hidden = json.dumps(saved)
    _refresh_outliner()


def simulate(context):
    scene = context.scene
    s = settings(scene)
    todo = problems(scene)
    if todo:
        raise ValueError(todo[0])
    clear(scene)
    context.view_layer.update()
    depsgraph = context.evaluated_depsgraph_get()
    shapes = []
    try:
        for a in s.agents:
            shapes.append(Shape(scene, a, depsgraph))
        sim = engine.Simulation(agent_types(scene, shapes), s.box_nm, s.seed, s.ns_per_frame)
        result = sim.run(s.frames, skip_wait=s.skip_wait)
    except Exception:
        for sh in shapes:
            for m in sh.meshes:
                bpy.data.meshes.remove(m)
        raise
    write(context, shapes, result)
    if s.hide_originals:
        _hide_originals(scene)
    for screen in (w.screen for w in context.window_manager.windows):
        for area in screen.areas:
            if area.type == 'VIEW_3D' and area.spaces.active.shading.type == 'SOLID':
                area.spaces.active.shading.color_type = 'OBJECT'
    scene.frame_start, scene.frame_end = s.frame_start, s.frame_start + s.frames - 1
    scene.frame_set(s.frame_start)
    s.summary = summarize(shapes, result)
    s.signature = signature(scene)
    return result


def write(context, shapes, result):
    scene = context.scene
    s = settings(scene)
    coll = bpy.data.collections.new(OUTPUT)
    scene.collection.children.link(coll)
    s.output = coll
    frames = np.arange(len(result.position)) + s.frame_start
    changes = {}
    for e in result.events:
        if e.kind == 'STATE':
            changes.setdefault(e.agent, []).append((e.frame, e.state))
    number = {}
    for i, k in enumerate(result.agent_type):
        sh = shapes[k]
        number[k] = number.get(k, 0) + 1
        root = bpy.data.objects.new(f"{sh.agent.name} {number[k]}", None)
        root.empty_display_size = 0.05
        root.rotation_mode = 'QUATERNION'
        root.parent = s.box
        coll.objects.link(root)
        act = _action(root)
        for c in range(3):
            _curve(act, root, 'location', c, frames, result.position[:, i, c] / NM_PER_BU)
        q = _continuous(result.rotation[:, i])
        for c in range(4):
            _curve(act, root, 'rotation_quaternion', c, frames, q[:, c])
        steps = _steps(int(result.state[0, i]), changes.get(i, []),
                       [st.blend for st in sh.states], len(frames))
        for m, mesh in enumerate(sh.meshes):
            part = bpy.data.objects.new(f"{root.name} part {m + 1}", mesh)
            part.parent = root
            part.rotation_mode = 'QUATERNION'
            coll.objects.link(part)
            act = _action(part)
            at = [f + s.frame_start for f, _st in steps]
            mats = [sh.local(st, m) for _f, st in steps]
            loc = np.array([x.to_translation() for x in mats])
            rot = _continuous([x.to_quaternion() for x in mats])
            scale = np.array([x.to_scale() for x in mats])
            col = np.array([sh.color(st, m) for _f, st in steps])
            for path, values in (('location', loc), ('rotation_quaternion', rot),
                                 ('scale', scale), ('color', col)):
                for c in range(values.shape[1]):
                    _curve(act, part, path, c, at, values[:, c])


def _steps(first, changes, blends, length):
    """[(frame, state)] keys: hold, then change over the new state's frames."""
    keys, now = [(0, first)], first
    # Two changes in one frame: the last one is the state it is in.
    changes = list({f: st for f, st in changes if f > 0 or st == first}.items())
    for k, (f, st) in enumerate(changes):
        if f <= 0:
            continue
        end = f + blends[st]
        if k + 1 < len(changes):
            end = min(end, changes[k + 1][0] - 1)
        begin = min(f, end - 1) if end > f else f - 1
        begin = max(begin, keys[-1][0])
        if begin > keys[-1][0]:
            keys.append((begin, now))
        if max(end, f) > keys[-1][0]:
            keys.append((max(end, f), st))
        else:
            keys[-1] = (keys[-1][0], st)
        now = st
    return keys


def summarize(shapes, result):
    n = {k: sum(e.kind == k for e in result.events) for k in ('STATE', 'BIND', 'RELEASE', 'TOUCH')}
    if n['TOUCH'] and not n['BIND']:
        text = f"{n['TOUCH']} bump{'s' * (n['TOUCH'] != 1)}"
    else:
        text = f"{n['STATE']} state changes, {n['BIND']} bindings, {n['RELEASE']} releases"
    if result.skipped:
        text += f". Skipped {result.skipped} frames of waiting"
    if not result.found:
        text += ". Nothing met in the wait, so this is the start of the walk"
    return text


# ---------------------------------------------------------- pose from structure
def _fit(source, target):
    from ..core.structural_alignment import rigid_fit
    keep = np.ones(len(source), bool)
    for _ in range(6):
        rot, shift = rigid_fit(target[keep], source[keep])
        err = np.linalg.norm(source @ rot + shift - target, axis=1)
        new = err < max(2.0, 2.0 * float(np.median(err[keep])))
        if new.sum() < 10 or (new == keep).all():
            break
        keep = new
    return rot, shift, float(np.sqrt((err[keep] ** 2).mean())), int(keep.sum())


def pose_from_structure(context, agent_puppet, molecule, chain, name):
    """Save a pose of the puppet with each part fitted on another structure."""
    from ..core.domain_space import get_pivot
    from ..core.structural_alignment import match_structures, positions
    from ..panels.pose_library_panel import capture_puppet, capture_filaments, capture_pose_preview
    from datetime import datetime
    scene = context.scene
    objs = members(scene, agent_puppet)
    fits = []
    for obj in objs:
        part = part_of(obj)
        if part is None:
            raise ValueError(f"{obj.name} is not a chain or domain of an imported protein")
        mol, letter, start, end = part
        m = match_structures(mol, molecule, letter, chain, 'NONE',
                             source_region=f"{letter}:{start}-{end}")
        src, tgt = positions(mol.object)[m.source_indices], positions(molecule.object)[m.target_indices]
        if len(src) < 30:
            raise ValueError(f"{obj.name} does not match chain {chain} of that structure")
        rot, shift, rmsd, n = _fit(src, tgt)
        f = Matrix(rot.T.tolist()).to_4x4()      # rows of rot act on row vectors
        f.translation = Vector(shift.tolist()) * 0.01            # angstrom to Blender units
        pivot = Matrix.Translation(get_pivot(obj))
        fits.append((obj, f, pivot, rmsd))
    # The first part stays where it is; the others move as they do in the structure.
    first, f0, p0, _ = fits[0]
    world = first.matrix_world @ p0.inverted() @ f0.inverted()
    before = [(o, o.matrix_world.copy()) for o, *_ in fits]
    try:
        for obj, f, pivot, _r in fits:
            obj.matrix_world = world @ f @ pivot
        context.view_layer.update()
        pose = scene.pose_library.add()
        pose.name = name
        pose.puppet_ids, pose.puppet_names = agent_puppet.item_id, agent_puppet.name
        pose.created_timestamp = pose.modified_timestamp = datetime.now().isoformat()
        capture_puppet(context, pose, agent_puppet.item_id)
        capture_filaments(context, pose)
        capture_pose_preview(context, pose)
    finally:
        for o, m in before:
            o.matrix_world = m
        context.view_layer.update()
    return pose, max(r for *_x, r in fits)


def interface(molecule, chain_a, chain_b, cutoff=8.0):
    """Residues of each chain with an alpha carbon near the other's atoms."""
    from ..core.structural_alignment import positions, protein_chains, read_identity
    chains = protein_chains(read_identity(molecule))
    xyz = positions(molecule.object)
    ca = {c: ([r['key'][1] for r in chains[c]], xyz[[r['ca'] for r in chains[c]]])
          for c in (chain_a, chain_b)}
    d = np.linalg.norm(ca[chain_a][1][:, None] - ca[chain_b][1][None], axis=-1)
    a = [r for r, near in zip(ca[chain_a][0], (d < cutoff).any(1)) if near]
    b = [r for r, near in zip(ca[chain_b][0], (d < cutoff).any(0)) if near]
    return a, b


def ranges_text(numbers):
    out, run = [], []
    for n in sorted(set(numbers)):
        if run and n == run[-1] + 1:
            run.append(n)
        else:
            if run:
                out.append(run)
            run = [n]
    if run:
        out.append(run)
    return ','.join(f"{r[0]}-{r[-1]}" if len(r) > 1 else str(r[0]) for r in out)
