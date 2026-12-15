"""Pose Library Panel for ProteinBlender - Simplified Group-Based System"""

import json

import bpy
from bpy.types import Panel, Operator, PropertyGroup
from bpy.props import StringProperty, IntProperty, BoolProperty
from datetime import datetime
from ..core import pose_colors


def get_puppet_protein_object(context, puppet_id):
    """The protein object a puppet was built from (its members' molecule).

    A puppet's controller is positioned relative to this protein so a pose can
    restore where the controller sits ON the protein, not only the chains
    around the controller. Resolves each member up its outliner parents - a
    domain's parent is its chain, a chain's its molecule - to the first
    molecule the scene knows. Returns None if it can't be determined (e.g.
    orphaned puppet)."""
    from ..utils.scene_manager import ProteinBlenderScene
    scene_manager = ProteinBlenderScene.get_instance()
    molecules = scene_manager.molecules
    puppet = next((it for it in context.scene.outliner_items
                   if it.item_id == puppet_id and it.item_type == 'PUPPET'), None)
    if not puppet or not puppet.puppet_memberships:
        return None
    by_id = {it.item_id: it for it in context.scene.outliner_items
             if "_ref_" not in it.item_id}
    member_obj_names = {o.name for o in get_puppet_objects(context, puppet_id) if o is not None}
    ctrl_name = puppet.controller_object_name or ""
    for member_id in filter(None, puppet.puppet_memberships.split(',')):
        candidates = []
        current, seen = by_id.get(member_id), set()
        if current is None:
            candidates.append(member_id)
        # Walk domain -> chain -> molecule (bounded, cycle-safe).
        while current is not None and current.item_id not in seen and len(seen) < 8:
            seen.add(current.item_id)
            candidates.append(current.item_id)
            if not current.parent_id:
                break
            candidates.append(current.parent_id)
            current = by_id.get(current.parent_id)
        # Ids carry their molecule as a prefix: "<mol>_chain_<n>[...]".
        candidates.append(member_id.split('_chain_')[0])
        for mol_id in candidates:
            molecule = molecules.get(mol_id)
            mol_obj = molecule.object if molecule is not None else None
            if mol_obj is None:
                continue
            # A DNA/RNA builder strand's molecule.object IS the puppet member
            # itself (parented to the puppet controller), not an external parent
            # protein container; returning it would create a circular transform.
            if mol_obj.name in member_obj_names:
                continue
            if ctrl_name and mol_obj.parent is not None and mol_obj.parent.name == ctrl_name:
                continue
            return mol_obj
    return None


# ---------------------------------------------------------------------------
# Stable member slots, anchor-relative partners, pose identity
# ---------------------------------------------------------------------------

CONTROLLER_SLOT = "controller"


def controller_slot_id(puppet_id):
    return f"{puppet_id}:{CONTROLLER_SLOT}"


def _object_rows(scene):
    """``{object name: outliner item id}`` for the scene's own rows (a puppet's
    reference rows repeat its members' object names and are left out)."""
    rows = {}
    for it in getattr(scene, 'outliner_items', ()):
        if not it.object_name or "_ref_" in it.item_id or it.item_type == 'PUPPET':
            continue
        # A chain row names its first piece's object; the piece's own DOMAIN
        # row is the more specific identity, so it wins.
        if it.object_name not in rows or it.item_type == 'DOMAIN':
            rows[it.object_name] = it.item_id
    return rows


def member_slot_id(puppet_id, object_name, index, rows=None):
    """Stable slot of a member object: its outliner row id, else its index."""
    item_id = (rows or {}).get(object_name)
    if item_id:
        return f"{puppet_id}:{item_id}"
    return f"{puppet_id}:#{index}"


def backfill_slot_ids(scene, pose):
    """Give every transform of an older pose its ``slot_id``. Returns how many
    were filled. Member slots come from the outliner row that still names the
    stored object; members without one get their index among the puppet's
    entries."""
    rows = None
    filled = 0
    counters = {}
    for t in pose.transforms:
        index = counters.get(t.puppet_id, 0)
        if not t.is_controller:
            counters[t.puppet_id] = index + 1
        if t.slot_id:
            continue
        if t.is_controller:
            t.slot_id = controller_slot_id(t.puppet_id)
        else:
            if rows is None:
                rows = _object_rows(scene)
            t.slot_id = member_slot_id(t.puppet_id, t.object_name, index, rows)
        filled += 1
    return filled


def find_transform_by_slot(scene, pose, slot_id):
    """The pose entry with ``slot_id`` (backfilling older poses first)."""
    for t in pose.transforms:
        if t.slot_id == slot_id:
            return t
    if any(not t.slot_id for t in pose.transforms):
        backfill_slot_ids(scene, pose)
        for t in pose.transforms:
            if t.slot_id == slot_id:
                return t
    return None


def resolve_transform_object(scene, transform, by_id=None):
    """The live object a pose entry is for: by its slot's outliner row (which
    survives renames), else by the stored object name."""
    slot = transform.slot_id or ""
    item_id = slot.split(":", 1)[1] if ":" in slot else ""
    if item_id and item_id != CONTROLLER_SLOT and not item_id.startswith("#"):
        if by_id is None:
            by_id = {it.item_id: it for it in getattr(scene, 'outliner_items', ())
                     if "_ref_" not in it.item_id}
        row = by_id.get(item_id)
        if row is not None and row.object_name:
            obj = bpy.data.objects.get(row.object_name)
            if obj is not None:
                return obj
    return bpy.data.objects.get(transform.object_name) if transform.object_name else None


def dock_edit_active(scene):
    """Whether Dock Edit mode is running on ``scene``."""
    state = getattr(scene, "pb_dock_edit", None)
    return bool(state is not None and getattr(state, "active", False))


DOCK_EDIT_WARNING = "Finish or cancel Dock Edit first (Save or Cancel in the Dock Edit banner)"


def backfill_pose_uids(scene):
    """Give every pose of ``scene`` a non-empty, unique ``uid``. Returns how
    many poses got a new one."""
    import uuid
    seen = set()
    changed = 0
    for pose in getattr(scene, 'pose_library', ()):
        if not pose.uid or pose.uid in seen:
            pose.uid = uuid.uuid4().hex
            changed += 1
        seen.add(pose.uid)
    return changed


def find_pose_by_uid(scene, uid):
    """The pose of ``scene`` with ``uid``, or None."""
    if not uid:
        return None
    for pose in getattr(scene, 'pose_library', ()):
        if pose.uid == uid:
            return pose
    return None


def _puppet_controller(scene, puppet_id):
    item = next((it for it in getattr(scene, 'outliner_items', ())
                 if it.item_id == puppet_id and it.item_type == 'PUPPET'), None)
    if item is None or not item.controller_object_name:
        return None
    return bpy.data.objects.get(item.controller_object_name)


def anchor_relative_matrix(transform):
    """4x4 Matrix of a partner controller relative to the anchor controller."""
    from mathutils import Matrix, Quaternion, Vector
    quat = Quaternion(tuple(transform.anchor_relative_rotation))
    if quat.magnitude < 1e-9:
        quat = Quaternion()
    quat.normalize()
    return Matrix.Translation(Vector(transform.anchor_relative_location)) @ quat.to_matrix().to_4x4()


def pose_anchor_id(pose):
    """The anchor puppet of a pose: its first puppet."""
    return next(iter(filter(None, (pose.puppet_ids or "").split(','))), "")


def pose_partner_transforms(pose):
    """``{partner puppet id: controller entry}`` for entries that carry an
    anchor-relative transform."""
    return {t.puppet_id: t for t in pose.transforms
            if t.is_controller and t.has_anchor_relative}


def rigid_basis(matrix):
    """The translation+rotation part of a world matrix (scale dropped): the
    frame anchor-relative dock transforms are captured in AND applied in, so
    a scaled anchor never rescales its partners' offsets."""
    from mathutils import Matrix
    return Matrix.LocRotScale(matrix.to_translation(), matrix.to_quaternion(), None)


def anchor_relative_transform(anchor_matrix, partner_matrix):
    """``(location, quaternion)`` of ``partner_matrix`` in the anchor's rigid
    basis (:func:`rigid_basis`). :func:`apply_anchor_relative` inverts it."""
    relative = rigid_basis(anchor_matrix).inverted() @ partner_matrix
    loc, rot, _scale = relative.decompose()
    return loc, rot.normalized()


def store_anchor_relative(scene, pose, puppet_ids=None):
    """Record each partner controller of a multi-puppet pose relative to the
    anchor (first) puppet's controller, in the anchor's rigid basis. With
    ``puppet_ids``, only those puppets' entries are (re)computed; the others
    keep what they stored. Returns how many partners were stored."""
    ids = [p for p in (pose.puppet_ids or "").split(',') if p]
    anchor_id = ids[0] if ids else ""
    anchor_ctrl = _puppet_controller(scene, anchor_id) if len(ids) > 1 else None
    only = set(puppet_ids) if puppet_ids is not None else None
    stored = 0
    for t in pose.transforms:
        if not t.is_controller:
            continue
        if only is not None and t.puppet_id not in only:
            continue
        t.anchor_puppet_id = anchor_id if len(ids) > 1 else ""
        t.has_anchor_relative = False
        if anchor_ctrl is None or t.puppet_id == anchor_id:
            continue
        partner_ctrl = _puppet_controller(scene, t.puppet_id)
        if partner_ctrl is None:
            continue
        loc, rot = anchor_relative_transform(anchor_ctrl.matrix_world,
                                             partner_ctrl.matrix_world)
        t.anchor_relative_location = loc
        t.anchor_relative_rotation = (rot.w, rot.x, rot.y, rot.z)
        t.has_anchor_relative = True
        stored += 1
    return stored


def apply_anchor_relative(context, pose):
    """Stand each partner controller where the pose docked it relative to the
    anchor controller's CURRENT placement (keeping the partner's own scale).
    Returns how many partners were placed."""
    from mathutils import Matrix
    scene = context.scene
    anchor_ctrl = _puppet_controller(scene, pose_anchor_id(pose))
    if anchor_ctrl is None:
        return 0
    placed = 0
    for puppet_id, t in pose_partner_transforms(pose).items():
        partner_ctrl = _puppet_controller(scene, puppet_id)
        if partner_ctrl is None or partner_ctrl == anchor_ctrl:
            continue
        scale = partner_ctrl.matrix_world.to_scale()
        world = rigid_basis(anchor_ctrl.matrix_world) @ anchor_relative_matrix(t)
        partner_ctrl.matrix_world = Matrix.LocRotScale(
            world.to_translation(), world.to_quaternion(), scale)
        placed += 1
    if placed:
        context.view_layer.update()
    return placed


def capture_controller_transform(context, pose, puppet_id, controller_obj):
    """Append a pose entry for the puppet's CONTROLLER.

    When the puppet belongs to an external parent protein object, stores the
    controller relative to that protein so Apply Pose restores where the
    controller sits on the protein. When there is no external parent protein
    (e.g. a DNA/RNA Builder strand or Morphset-only puppet), still writes the
    controller entry with an empty ``protein_object_name`` so multi-puppet
    anchor-relative docking and dock tolerances have a controller slot to live
    on without introducing circular controller-to-child drift."""
    if not controller_obj:
        return
    protein_obj = get_puppet_protein_object(context, puppet_id)
    if protein_obj is not None:
        relative_matrix = protein_obj.matrix_world.inverted() @ controller_obj.matrix_world
        protein_name = protein_obj.name
    else:
        relative_matrix = controller_obj.matrix_world.copy()
        protein_name = ""
    puppet_name = next((it.name for it in context.scene.outliner_items
                        if it.item_id == puppet_id and it.item_type == 'PUPPET'), puppet_id)
    t = pose.transforms.add()
    t.puppet_id = puppet_id
    t.puppet_name = puppet_name
    t.object_name = controller_obj.name
    t.slot_id = controller_slot_id(puppet_id)
    t.is_controller = True
    t.protein_object_name = protein_name
    t.location = relative_matrix.to_translation()
    t.rotation_euler = relative_matrix.to_euler()
    t.scale = relative_matrix.to_scale()


# ---------------------------------------------------------------------------
# Shared puppet/pose helpers
#
# These were previously duplicated as methods on the pose operators: three
# copies of get_puppet_objects (two byte-identical 118-line copies carrying ~45
# debug prints, plus this print-free variant) and two byte-identical copies of
# capture_pose_preview. None of them ever touched self. Keeping one copy means
# a pose is captured and applied through exactly the same resolution rules.
# ---------------------------------------------------------------------------

def get_puppet_objects(context, puppet_id):
    """Get all objects that belong to a puppet (for pose capture/validation).

    Delegates to the canonical :func:`get_puppet_member_objects` so pose
    capture resolves membership through exactly the same rules as keyframing
    and selection sync. Crucially, that helper resolves a CHAIN member via
    ``get_chain_objects``, which collects EVERY domain object of a chain that
    has been split into pieces - so a chain split AFTER the puppet was built
    still contributes all of its chunks to the pose. The previous local
    resolver matched split-domain keys (chain LETTER) against the member's
    chain INDEX and captured at most one piece, silently dropping the rest.
    """
    from ..utils.scene_manager import ProteinBlenderScene
    from ..utils.chain_utils import get_puppet_member_objects

    puppet_item = None
    if hasattr(context.scene, 'outliner_items'):
        for item in context.scene.outliner_items:
            if item.item_id == puppet_id and item.item_type == 'PUPPET':
                puppet_item = item
                break

    if not puppet_item or not puppet_item.puppet_memberships:
        return []

    scene_manager = ProteinBlenderScene.get_instance()
    return get_puppet_member_objects(context.scene, scene_manager, puppet_item)

def _puppet_item(context, puppet_id):
    return next((it for it in context.scene.outliner_items
                 if it.item_id == puppet_id and it.item_type == 'PUPPET'), None)


def _scene_puppets(context):
    """Every puppet in the scene, as ``{'id', 'name'}`` rows."""
    return [{'id': it.item_id, 'name': it.name}
            for it in getattr(context.scene, 'outliner_items', ())
            if it.item_type == 'PUPPET' and it.item_id != "puppets_separator"]


def selected_puppet_ids(context):
    """Puppets the user has picked: ticked in the PB Outliner, or whose
    controller is selected or active, or whose member is the active object."""
    scene = context.scene
    view_layer = getattr(context, 'view_layer', None)
    active = getattr(view_layer.objects, 'active', None) if view_layer else None
    active_name = active.name if active is not None else None
    chosen = []
    for it in getattr(scene, 'outliner_items', ()):
        if it.item_type != 'PUPPET' or it.item_id == "puppets_separator":
            continue
        picked = bool(it.is_selected)
        ctrl = (bpy.data.objects.get(it.controller_object_name)
                if it.controller_object_name else None)
        if not picked and ctrl is not None:
            try:
                picked = ctrl.select_get() or ctrl.name == active_name
            except RuntimeError:  # not in this view layer
                picked = ctrl.name == active_name
        if not picked and active_name:
            picked = any(o.name == active_name for o in get_puppet_objects(context, it.item_id))
        if picked:
            chosen.append(it.item_id)
    return chosen


def default_ticked_puppets(context, available=None):
    """``{puppet id: ticked}`` for the Create Pose dialog: the selected/active
    puppets, or every puppet when none is selected."""
    available = _scene_puppets(context) if available is None else available
    picked = set(selected_puppet_ids(context))
    if not picked & {p['id'] for p in available}:
        return {p['id']: True for p in available}
    return {p['id']: p['id'] in picked for p in available}


def capture_puppet(context, pose, puppet_id):
    """Record one puppet in ``pose``.

    Each member object is stored relative to the puppet's controller (or as
    its own transform when there is no controller), with its color, and the
    controller itself relative to its protein.
    """
    item = _puppet_item(context, puppet_id)
    puppet_name = item.name if item else puppet_id
    controller_obj = (bpy.data.objects.get(item.controller_object_name)
                      if item and item.controller_object_name else None)
    rows = _object_rows(context.scene)
    for index, obj in enumerate(get_puppet_objects(context, puppet_id)):
        transform = pose.transforms.add()
        transform.puppet_id = puppet_id
        transform.puppet_name = puppet_name
        transform.object_name = obj.name
        transform.slot_id = member_slot_id(puppet_id, obj.name, index, rows)
        if controller_obj:
            relative_matrix = controller_obj.matrix_world.inverted() @ obj.matrix_world
            transform.location = relative_matrix.to_translation()
            transform.rotation_euler = relative_matrix.to_euler()
            transform.scale = relative_matrix.to_scale()
        else:
            transform.location = obj.location.copy()
            transform.rotation_euler = obj.rotation_euler.copy()
            transform.scale = obj.scale.copy()
        color = pose_colors.read_color(obj)
        transform.has_color = color is not None
        if color is not None:
            transform.color = color
    capture_controller_transform(context, pose, puppet_id, controller_obj)


#: Authored dock tolerances of a partner's controller entry: kept across a
#: recapture of that partner.
DOCK_TOLERANCE_FIELDS = ("capture_offset_nm", "capture_rotation_deg", "two_fold_symmetry")
#: Caches derived from the docked placement: kept only while the recaptured
#: dock (anchor and anchor-relative transform) is unchanged.
DOCK_CACHE_FIELDS = ("dock_patches_json", "baseline_overlap_json")


def _entry_values(t):
    """Every stored property of a pose entry, as plain Python values."""
    values = {}
    for prop in t.bl_rna.properties:
        key = prop.identifier
        if key == "rna_type" or getattr(prop, "is_readonly", False):
            continue
        value = getattr(t, key)
        if getattr(prop, "is_array", False) or hasattr(value, "__len__") and not isinstance(value, str):
            value = tuple(value)
        values[key] = value
    return values


def _set_entry_values(t, values):
    for key, value in values.items():
        try:
            setattr(t, key, value)
        except (AttributeError, TypeError, ValueError):
            pass


def _same_dock(old, t, tol=1e-5):
    """Whether entry ``t`` docks as the snapshot ``old`` did."""
    from mathutils import Quaternion
    if not (old.get("has_anchor_relative") and t.has_anchor_relative):
        return False
    if old.get("anchor_puppet_id", "") != t.anchor_puppet_id:
        return False
    if any(abs(a - b) > tol for a, b in zip(old["anchor_relative_location"],
                                             t.anchor_relative_location)):
        return False
    qa = Quaternion(old["anchor_relative_rotation"])
    qb = Quaternion(tuple(t.anchor_relative_rotation))
    if qa.magnitude < 1e-9 or qb.magnitude < 1e-9:
        return False
    return abs(abs(qa.normalized().dot(qb.normalized())) - 1.0) <= tol


def capture_pose_into(context, pose, puppet_ids=None, preserve_other_puppets=False):
    """(Re)capture puppets of ``pose``: member slots, controllers, partner
    controllers relative to the anchor, and filament shapes. No thumbnail.

    ``puppet_ids`` None recaptures every puppet of the pose. Otherwise those
    puppets are captured, and:

    - ``preserve_other_puppets=False`` (default): they become the pose's
      puppets, the first one its anchor (Create Pose).
    - ``preserve_other_puppets=True``: the pose keeps its other puppets, with
      their stored transforms untouched, and its puppet order (so its
      anchor); new puppets are appended (saving one dock of a 3+ puppet
      complex).

    A recaptured partner keeps its authored dock tolerances (matched by
    slot), and its cached interface patches / baseline overlap while its dock
    is unchanged.
    """
    old_ids = [p for p in (pose.puppet_ids or "").split(',') if p]
    if puppet_ids is None:
        targets = list(old_ids)
        order = list(old_ids)
    else:
        targets = list(dict.fromkeys(p for p in puppet_ids if p))
        if preserve_other_puppets and old_ids:
            order = old_ids + [p for p in targets if p not in old_ids]
        else:
            order = list(targets)
    target_set = set(targets)

    old_entries = [_entry_values(t) for t in pose.transforms]
    old_controllers = {}
    for values in old_entries:
        if values.get("is_controller"):
            slot = values.get("slot_id") or controller_slot_id(values.get("puppet_id", ""))
            old_controllers.setdefault(slot, values)
    kept = {}
    if preserve_other_puppets:
        for values in old_entries:
            pid = values.get("puppet_id", "")
            if pid in order and pid not in target_set:
                kept.setdefault(pid, []).append(values)

    names = {it.item_id: it.name for it in getattr(context.scene, 'outliner_items', ())
             if it.item_type == 'PUPPET'}
    for values in old_entries:
        names.setdefault(values.get("puppet_id", ""), values.get("puppet_name", ""))

    pose.puppet_ids = ','.join(order)
    if order != old_ids or not pose.puppet_names:
        pose.puppet_names = ', '.join(names.get(pid) or pid for pid in order)
    pose.transforms.clear()
    for puppet_id in order:
        if puppet_id in target_set:
            capture_puppet(context, pose, puppet_id)
        else:
            for values in kept.get(puppet_id, ()):
                _set_entry_values(pose.transforms.add(), values)
    store_anchor_relative(context.scene, pose, targets if kept else None)

    for t in pose.transforms:
        if not t.is_controller or t.puppet_id not in target_set:
            continue
        old = old_controllers.get(t.slot_id or controller_slot_id(t.puppet_id))
        if old is None:
            continue
        for key in DOCK_TOLERANCE_FIELDS:
            if key in old:
                setattr(t, key, old[key])
        if _same_dock(old, t):
            for key in DOCK_CACHE_FIELDS:
                if key in old:
                    setattr(t, key, old[key])
    capture_filaments(context, pose)
    capture_dna_bends(
        context,
        pose,
        target_puppet_ids=targets if kept else None,
        preserve_other_puppets=bool(kept),
    )


def brain_nodes_using_pose(uid, node_groups=None):
    """``[(tree name, node name)]`` of Agent brain nodes that refer to the pose
    ``uid`` (best effort: any string property of a PBBrainTree node equal to it,
    or listing it comma-separated). ``node_groups`` defaults to
    ``bpy.data.node_groups``."""
    if not uid:
        return []
    if node_groups is None:
        node_groups = getattr(bpy.data, 'node_groups', ())
    found = []
    for tree in node_groups:
        if getattr(tree, 'bl_idname', '') != 'PBBrainTree':
            continue
        for node in tree.nodes:
            try:
                props = node.bl_rna.properties
            except AttributeError:
                continue
            for prop in props:
                if prop.type != 'STRING' or prop.identifier in {'name', 'label', 'bl_idname'}:
                    continue
                try:
                    value = getattr(node, prop.identifier)
                except AttributeError:
                    continue
                if value == uid or (isinstance(value, str) and uid in value.split(',')):
                    found.append((tree.name, node.name))
                    break
    return found


def capture_filaments(context, pose):
    """Record the shape of every filament the pose's puppets hold.

    A filament's bend and its subunit count are not chain transforms, so
    without this a pose of a filament puppet kept neither.
    """
    from ..core import filament_animation

    objects = []
    for puppet_id in filter(None, pose.puppet_ids.split(',')):
        objects.extend(get_puppet_objects(context, puppet_id))
    states = {}
    for molecule in filament_animation.filaments_drawn_by(objects):
        state = filament_animation.capture_state(molecule)
        if state:
            states[molecule.identifier] = state
    pose.filament_states = json.dumps(states) if states else ""


def apply_filaments(pose) -> int:
    """Put back the filament shapes a pose recorded. Returns how many."""
    if not pose.filament_states:
        return 0
    from ..core import filament_animation
    from ..utils.scene_manager import ProteinBlenderScene

    try:
        states = json.loads(pose.filament_states)
    except ValueError:
        return 0
    molecules = ProteinBlenderScene.get_instance().molecules
    applied = 0
    for molecule_id, state in states.items():
        molecule = molecules.get(molecule_id)
        if molecule is not None and filament_animation.apply_state(molecule, state):
            applied += 1
    return applied


def capture_dna_bends(context, pose, *, target_puppet_ids=None,
                      preserve_other_puppets=False):
    """Record the spline-bend state of every DNA/RNA builder strand held by
    the pose's puppets."""
    from ..dna_builder import bender

    all_pids = [p for p in (pose.puppet_ids or "").split(',') if p]
    if preserve_other_puppets and target_puppet_ids is not None:
        try:
            states = json.loads(pose.dna_bend_states) if pose.dna_bend_states else {}
            if not isinstance(states, dict):
                states = {}
        except ValueError:
            states = {}
        # Drop any molecules no longer owned by any puppet in this pose.
        all_objects = []
        for pid in all_pids:
            all_objects.extend(get_puppet_objects(context, pid))
        valid_mols = {mid for mid, _obj in bender.dna_molecules_drawn_by(all_objects)}
        states = {mid: st for mid, st in states.items() if mid in valid_mols}
        capture_pids = [p for p in target_puppet_ids if p in all_pids]
    else:
        states = {}
        capture_pids = all_pids

    objects = []
    for puppet_id in capture_pids:
        objects.extend(get_puppet_objects(context, puppet_id))
    for molecule_id, dna_obj in bender.dna_molecules_drawn_by(objects):
        state = bender.capture_pose_state(dna_obj)
        if state:
            states[molecule_id] = state
    pose.dna_bend_states = json.dumps(states) if states else ""


def apply_dna_bends(pose, *, puppet_ids=None, compensate_pivot=True) -> int:
    """Restore the DNA/RNA spline-bend states a pose recorded. Returns how many."""
    if not getattr(pose, "dna_bend_states", ""):
        return 0
    from ..dna_builder import bender
    from ..utils.scene_manager import ProteinBlenderScene

    try:
        states = json.loads(pose.dna_bend_states)
    except ValueError:
        return 0
    if not isinstance(states, dict) or not states:
        return 0

    allowed_mols = None
    if puppet_ids is not None:
        objects = []
        for pid in puppet_ids:
            objects.extend(get_puppet_objects(bpy.context, pid))
        allowed_mols = {mid for mid, _obj in bender.dna_molecules_drawn_by(objects)}

    molecules = ProteinBlenderScene.get_instance().molecules
    applied = 0
    for molecule_id, state in states.items():
        if allowed_mols is not None and molecule_id not in allowed_mols:
            continue
        molecule = molecules.get(molecule_id)
        dna_obj = molecule.object if molecule is not None else None
        if dna_obj is not None and bender.apply_pose_state(
                dna_obj, state, compensate_pivot=compensate_pivot):
            applied += 1
    return applied


def capture_pose_preview(context, pose):
    """Backwards-compatible name for :func:`core.pose_thumbnail.capture_pose_thumbnail`.

    The old body screenshotted the 3D view (``bpy.ops.render.opengl``): from
    the Properties editor that was the scene camera's view of everything, and
    headless it raised. The thumbnail is now rendered from the pose's own
    parts alone; see ``core/pose_thumbnail.py``.
    """
    from ..core.pose_thumbnail import capture_pose_thumbnail
    return capture_pose_thumbnail(context, pose)


def _capture_thumbnail(context, pose, operator):
    """Make ``pose``'s thumbnail without ever failing the pose itself.

    A pose is its transforms; the picture is a convenience. Anything that goes
    wrong making it leaves the pose saved, marked stale, and says so.
    """
    try:
        capture_pose_preview(context, pose)
    except Exception as exc:  # the pose must survive a failed picture
        pose.thumbnail_stale = True
        print(f"Warning: could not make the thumbnail of pose '{pose.name}': {exc}")
    if pose.thumbnail_stale:
        operator.report({'WARNING'},
                        f"Pose '{pose.name}' saved, but its thumbnail could not be made")


def _ensure_uid(pose):
    if not pose.uid:
        import uuid
        pose.uid = uuid.uuid4().hex
    return pose.uid


def _pose_preview_icon(pose):
    """The icon id of the pose's thumbnail, or 0 when there is none to draw.

    Read-only: draw() must not write ID data, so a missing preview is never
    generated here (the capture writes it, at full resolution).
    """
    img = getattr(pose, "thumbnail", None)
    if img is None:
        return 0
    preview = img.preview
    if preview is None:
        return 0
    return preview.icon_id


def _card_layout(context):
    """``(columns, icon_scale)`` for the pose cards in this region.

    ``template_icon`` draws ``scale`` UI units square (one unit is 20 px times
    the interface scale), so the thumbnail is sized from the room each card
    gets: one wide card per row in a narrow Properties editor, two when each
    can still keep a large picture.
    """
    prefs = getattr(context, "preferences", None)
    ui_scale = (getattr(getattr(prefs, "system", None), "ui_scale", 1.0) or 1.0)
    region = getattr(context, "region", None)
    width = (getattr(region, "width", 0) or 360)
    units = width / (20.0 * ui_scale)
    columns = 1 if units < 21.0 else 2
    # Panel, box and card margins take about 3.5 units off each column.
    icon_scale = max(6.0, min(24.0, units / columns - 3.5))
    return columns, icon_scale

class GroupSelectionItem(PropertyGroup):
    """Helper class to store puppet selection state"""
    puppet_id: StringProperty(name="Puppet ID")
    puppet_name: StringProperty(name="Puppet Name")
    selected: BoolProperty(name="Selected", default=False)


class PROTEINBLENDER_OT_create_pose(Operator):
    """Create a new pose from selected puppets"""
    bl_idname = "proteinblender.create_pose"
    bl_label = "Create Pose"
    bl_description = "Save current positions of selected puppets as a new pose"
    bl_options = {'REGISTER', 'UNDO'}
    
    pose_name: StringProperty(
        name="Pose Name",
        description="Name for the new pose",
        default="New Pose"
    )
    # Run without the dialog (scripts, tests): the puppets to include,
    # comma-separated. Empty includes every puppet.
    puppet_ids: StringProperty(name="Puppet IDs", default="",
                               options={'SKIP_SAVE', 'HIDDEN'})

    def invoke(self, context, event):
        if dock_edit_active(context.scene):
            self.report({'WARNING'}, DOCK_EDIT_WARNING)
            return {'CANCELLED'}
        # Set default pose name based on count
        pose_count = 0
        if hasattr(context.scene, 'pose_library'):
            pose_count = len(context.scene.pose_library)
        self.pose_name = f"Pose {pose_count + 1}"
        
        # Store available puppets as a simple list for this operator instance
        self.available_puppets = _scene_puppets(context)
        # The selected/active puppets start ticked (all, if none is selected).
        self.selected_puppets = default_ticked_puppets(context, self.available_puppets)
        
        if not self.available_puppets:
            self.report({'WARNING'}, "No puppets available. Create puppets first.")
            return {'CANCELLED'}
        
        # Store this instance for the toggle operator
        if not hasattr(PROTEINBLENDER_OT_create_pose, '_active_instances'):
            PROTEINBLENDER_OT_create_pose._active_instances = {}
        PROTEINBLENDER_OT_create_pose._active_instances[str(id(self))] = self
        
        return context.window_manager.invoke_props_dialog(self, width=300)
    
    def draw(self, context):
        layout = self.layout
        
        # Pose name
        layout.prop(self, "pose_name")
        
        # Group selection with checkboxes
        layout.separator()
        layout.label(text="Select Groups to Include:", icon='GROUP')
        
        # Create a box for the puppet list
        box = layout.box()
        col = box.column(align=True)
        
        # Display each puppet as a checkbox using operator button toggles
        for puppet in self.available_puppets:
            row = col.row(align=True)
            # Use toggle buttons to simulate checkboxes
            icon = 'CHECKBOX_HLT' if self.selected_puppets.get(puppet['id'], False) else 'CHECKBOX_DEHLT'
            op = row.operator('proteinblender.toggle_puppet_selection', text=puppet['name'], icon=icon, emboss=False)
            op.puppet_id = puppet['id']
            op.operator_instance_id = str(id(self))  # Pass operator instance ID
        
        if not self.available_puppets:
            col.label(text="No puppets available", icon='INFO')
    
    def check(self, context):
        # This method is called when properties change
        return True
    
    def execute(self, context):
        scene = context.scene
        if not hasattr(scene, 'pose_library'):
            self.report({'ERROR'}, "Pose library not initialized")
            return {'CANCELLED'}
        if dock_edit_active(scene):
            self.report({'WARNING'}, DOCK_EDIT_WARNING)
            return {'CANCELLED'}

        available = getattr(self, 'available_puppets', None)
        if available is None:
            # Run without the dialog: tick what puppet_ids names, or all.
            available = _scene_puppets(context)
            wanted = [p for p in self.puppet_ids.split(',') if p]
            ticked = {p['id']: not wanted or p['id'] in wanted for p in available}
        else:
            wanted = []
            ticked = self.selected_puppets
        chosen = [p for p in available if ticked.get(p['id'], False)]
        if not chosen:
            self.report({'WARNING'}, "No puppets selected. Please select at least one puppet.")
            return {'CANCELLED'}
        # The first puppet is the pose's anchor: keep the order puppet_ids
        # gave when it named them.
        if wanted:
            order = {pid: i for i, pid in enumerate(wanted)}
            chosen.sort(key=lambda p: order.get(p['id'], len(order)))

        instances = getattr(PROTEINBLENDER_OT_create_pose, '_active_instances', {})
        instances.pop(str(id(self)), None)

        backfill_pose_uids(scene)
        pose = scene.pose_library.add()
        pose.name = self.pose_name
        _ensure_uid(pose)
        pose.puppet_names = ', '.join(p['name'] for p in chosen)
        pose.created_timestamp = datetime.now().isoformat()
        pose.modified_timestamp = pose.created_timestamp
        capture_pose_into(context, pose, [p['id'] for p in chosen])
        _capture_thumbnail(context, pose, self)

        if hasattr(scene, 'active_pose_index'):
            scene.active_pose_index = len(scene.pose_library) - 1
        self.report({'INFO'}, f"Created pose '{self.pose_name}' with {len(chosen)} puppet(s)")
        return {'FINISHED'}


class PROTEINBLENDER_OT_apply_pose(Operator):
    """Apply a saved pose to restore puppet positions"""
    bl_idname = "proteinblender.apply_pose"
    bl_label = "Apply Pose"
    bl_description = "Restore puppets to their saved positions in this pose"
    bl_options = {'REGISTER', 'UNDO'}
    
    pose_index: IntProperty(name="Pose Index", default=0)
    color_uid: StringProperty(name="Color ID", options={'HIDDEN', 'SKIP_SAVE'})
    colors_only: BoolProperty(name="Colors only", default=False, options={'SKIP_SAVE'})

    @classmethod
    def description(cls, context, properties):
        if properties.colors_only:
            return "Apply only the selected colors, leaving the puppets where they are"
        return "Restore this pose's positions and selected colors"

    use_anchor_relative: BoolProperty(
        name="Keep Dock",
        description=("Place partner puppets relative to the anchor (first) puppet "
                     "rather than each on its own protein"),
        default=False,
    )
    
    def execute(self, context):
        scene = context.scene

        if not hasattr(scene, 'pose_library'):
            self.report({'ERROR'}, "Pose library not initialized")
            return {'CANCELLED'}

        if self.pose_index < 0 or self.pose_index >= len(scene.pose_library):
            self.report({'ERROR'}, "Invalid pose index")
            return {'CANCELLED'}
        if dock_edit_active(scene):
            self.report({'WARNING'}, DOCK_EDIT_WARNING)
            return {'CANCELLED'}

        pose = scene.pose_library[self.pose_index]
        backfill_slot_ids(scene, pose)
        try:
            colors = pose_colors.palette(pose, self.color_uid or pose.color_uid)
        except ValueError as exc:
            self.report({'WARNING'}, str(exc))
            return {'CANCELLED'}
        from ..core.outliner_colors import sync_outliner_colors
        if self.colors_only:
            changes = list(pose_colors.targets(scene, pose, self.color_uid or pose.color_uid))
            if not changes:
                self.report({'WARNING'}, "No matching colorable members in this pose")
                return {'CANCELLED'}
            for _, obj, rgba in changes:
                pose_colors.apply_color(obj, rgba)
            sync_outliner_colors(context)
            return {'FINISHED'}

        rows_by_id = {it.item_id: it for it in scene.outliner_items
                      if "_ref_" not in it.item_id}
        applied_count = 0
        not_found = []

        # Group transforms by puppet to find their controllers
        puppets = {}
        for transform in pose.transforms:
            puppets.setdefault(transform.puppet_id,
                               {'controller': None, 'transforms': []})
            puppets[transform.puppet_id]['transforms'].append(transform)

        # Find controller for each puppet
        for puppet_id in puppets:
            for item in scene.outliner_items:
                if item.item_id == puppet_id and item.item_type == 'PUPPET':
                    if item.controller_object_name:
                        controller_obj = bpy.data.objects.get(item.controller_object_name)
                        if controller_obj:
                            puppets[puppet_id]['controller'] = controller_obj
                            print(f"Debug: Found controller '{controller_obj.name}' for puppet {puppet_id}")
                    break

        # Restore each puppet CONTROLLER first, relative to its parent protein,
        # so the whole puppet returns to where it sat on the protein. The member
        # chains are then restored relative to the controller below. (Older poses
        # have no controller entry, so this pass is a no-op for them.)
        from mathutils import Matrix, Vector, Euler
        for puppet_id, puppet_data in puppets.items():
            controller_obj = puppet_data['controller']
            if not controller_obj:
                continue
            for transform in puppet_data['transforms']:
                if not transform.is_controller:
                    continue
                protein_obj = (bpy.data.objects.get(transform.protein_object_name)
                               if transform.protein_object_name else None)
                if protein_obj is None:
                    print(f"Debug: controller protein '{transform.protein_object_name}' "
                          f"not found; leaving controller in place")
                    continue
                relative_matrix = Matrix.Translation(Vector(transform.location))
                relative_matrix @= Euler(transform.rotation_euler).to_matrix().to_4x4()
                scale_matrix = Matrix()
                for i in range(3):
                    scale_matrix[i][i] = transform.scale[i]
                relative_matrix @= scale_matrix
                controller_obj.matrix_world = protein_obj.matrix_world @ relative_matrix
                print(f"Debug: Restored controller '{controller_obj.name}' relative to "
                      f"protein '{protein_obj.name}'")
        # Push the controller moves through so children read the NEW controller
        # world matrix when we restore them below.
        context.view_layer.update()
        if self.use_anchor_relative:
            apply_anchor_relative(context, pose)

        # Apply transforms
        for puppet_id, puppet_data in puppets.items():
            controller_obj = puppet_data['controller']

            for transform in puppet_data['transforms']:
                if transform.is_controller:
                    continue  # already restored above (relative to the protein)
                print(f"Debug: Looking for object '{transform.object_name}'")
                obj = resolve_transform_object(scene, transform, rows_by_id)
                if obj:
                    print(f"Debug: Found object '{obj.name}'")

                    if controller_obj:
                        # Apply transforms RELATIVE to the puppet controller
                        from mathutils import Matrix, Vector, Euler, Quaternion

                        # Store the previous quaternion BEFORE applying the new pose
                        # This is needed to ensure shortest-path interpolation
                        prev_quat = None
                        if obj.rotation_mode == 'QUATERNION':
                            prev_quat = obj.rotation_quaternion.copy()

                        # Build the relative transformation matrix
                        relative_matrix = Matrix()
                        relative_matrix = Matrix.Translation(Vector(transform.location))
                        relative_matrix @= Euler(transform.rotation_euler).to_matrix().to_4x4()

                        # Apply scale
                        scale_matrix = Matrix()
                        for i in range(3):
                            scale_matrix[i][i] = transform.scale[i]
                        relative_matrix @= scale_matrix

                        # Apply relative to controller's current world position
                        world_matrix = controller_obj.matrix_world @ relative_matrix
                        obj.matrix_world = world_matrix
                        
                        # Ensure quaternion mode
                        if obj.rotation_mode != 'QUATERNION':
                            obj.rotation_mode = 'QUATERNION'
                        
                        # Ensure shortest path: if we have a previous quaternion,
                        # make sure the new one is on the same hemisphere
                        new_quat = obj.rotation_quaternion.copy()
                        if prev_quat is not None:
                            dot = prev_quat.dot(new_quat)
                            if dot < 0:
                                # Flip to same hemisphere as previous
                                obj.rotation_quaternion = Quaternion((-new_quat.w, -new_quat.x, -new_quat.y, -new_quat.z))
                    else:
                        # Fallback to absolute positioning if no controller
                        from mathutils import Quaternion, Euler
                        print(f"  WARNING: No controller found, applying absolute transform")
                        obj.location = transform.location
                        
                        # Convert to quaternion for consistent animation
                        if obj.rotation_mode != 'QUATERNION':
                            obj.rotation_mode = 'QUATERNION'
                        obj.rotation_quaternion = Euler(transform.rotation_euler).to_quaternion()
                        
                        # Normalize to positive W hemisphere
                        if obj.rotation_quaternion.w < 0:
                            q = obj.rotation_quaternion
                            obj.rotation_quaternion = Quaternion((-q.w, -q.x, -q.y, -q.z))
                        
                        obj.scale = transform.scale
                        print(f"  Applied absolute transform - new location: {list(obj.location)}")

                    # Apply color if available
                    if transform.slot_id in colors:
                        pose_colors.apply_color(obj, colors[transform.slot_id])

                    applied_count += 1
                else:
                    print(f"Debug: Object '{transform.object_name}' NOT FOUND")
                    not_found.append(transform.object_name)

        if not_found:
            print(f"Apply Pose: objects no longer in the scene: {not_found}")

        # Filaments and DNA/RNA bends last: their bend rigs hang off the
        # molecule object, so the members must already stand where they will.
        context.view_layer.update()
        filaments = apply_filaments(pose)
        dna_bends = apply_dna_bends(pose)
        if colors:
            sync_outliner_colors(context)
        message = f"Applied pose '{pose.name}' ({applied_count}/{len(pose.transforms)} objects"
        if filaments:
            message += f", {filaments} filament shape{'s' if filaments > 1 else ''}"
        if dna_bends:
            message += f", {dna_bends} DNA/RNA shape{'s' if dna_bends > 1 else ''}"
        self.report({'INFO'}, message + ")")
        return {'FINISHED'}


class PROTEINBLENDER_OT_capture_pose(Operator):
    """Update pose with current puppet positions"""
    bl_idname = "proteinblender.capture_pose"
    bl_label = "Capture Pose"
    bl_description = "Update positions and Captured colors. Named colors stay unchanged"
    bl_options = {'REGISTER', 'UNDO'}
    
    pose_index: IntProperty(name="Pose Index", default=0)
    
    def execute(self, context):
        scene = context.scene
        
        if not hasattr(scene, 'pose_library'):
            self.report({'ERROR'}, "Pose library not initialized")
            return {'CANCELLED'}
        
        if self.pose_index < 0 or self.pose_index >= len(scene.pose_library):
            self.report({'ERROR'}, "Invalid pose index")
            return {'CANCELLED'}
        
        pose = scene.pose_library[self.pose_index]
        if dock_edit_active(scene):
            self.report({'WARNING'}, DOCK_EDIT_WARNING)
            return {'CANCELLED'}

        backfill_pose_uids(scene)
        capture_pose_into(context, pose)

        # Update timestamp
        pose.modified_timestamp = datetime.now().isoformat()

        # A fresh thumbnail of the arrangement just captured.
        _ensure_uid(pose)
        _capture_thumbnail(context, pose, self)
        
        self.report({'INFO'}, f"Captured current positions for pose '{pose.name}'")
        return {'FINISHED'}
    
class PROTEINBLENDER_OT_delete_pose(Operator):
    """Delete a saved pose"""
    bl_idname = "proteinblender.delete_pose"
    bl_label = "Delete Pose"
    bl_description = "Remove this pose from the library"
    bl_options = {'REGISTER', 'UNDO'}
    
    pose_index: IntProperty(name="Pose Index", default=0)
    
    def invoke(self, context, event):
        scene = context.scene
        if dock_edit_active(scene):
            self.report({'WARNING'}, DOCK_EDIT_WARNING)
            return {'CANCELLED'}
        library = getattr(scene, 'pose_library', ())
        users = []
        if 0 <= self.pose_index < len(library):
            users = brain_nodes_using_pose(library[self.pose_index].uid)
        if users:
            message = (f"{len(users)} Agent brain node(s) use this pose "
                       f"({', '.join(f'{t}/{n}' for t, n in users[:3])}). "
                       f"Delete it anyway?")
            self.report({'WARNING'}, message)
            try:
                return context.window_manager.invoke_confirm(
                    self, event, title="Delete Pose Used by Brains",
                    message=message, icon='WARNING')
            except TypeError:  # older invoke_confirm without these keywords
                pass
        # Show confirmation dialog
        return context.window_manager.invoke_confirm(self, event)
    
    def execute(self, context):
        scene = context.scene
        
        if not hasattr(scene, 'pose_library'):
            self.report({'ERROR'}, "Pose library not initialized")
            return {'CANCELLED'}
        if dock_edit_active(scene):
            self.report({'WARNING'}, DOCK_EDIT_WARNING)
            return {'CANCELLED'}
        
        if self.pose_index < 0 or self.pose_index >= len(scene.pose_library):
            self.report({'ERROR'}, "Invalid pose index")
            return {'CANCELLED'}
        
        pose_name = scene.pose_library[self.pose_index].name
        users = brain_nodes_using_pose(scene.pose_library[self.pose_index].uid)

        # Release the pose's own thumbnail image (only if nothing else holds it).
        from ..core.pose_thumbnail import cleanup_pose_thumbnail
        cleanup_pose_thumbnail(scene.pose_library[self.pose_index])

        # Remove the pose
        scene.pose_library.remove(self.pose_index)
        
        # Adjust active index if needed
        if hasattr(scene, 'active_pose_index'):
            if scene.active_pose_index >= len(scene.pose_library):
                scene.active_pose_index = max(0, len(scene.pose_library) - 1)
        
        if users:
            self.report({'WARNING'},
                        f"Deleted pose '{pose_name}'; {len(users)} Agent brain node(s) "
                        f"still refer to it and need a new pose")
        else:
            self.report({'INFO'}, f"Deleted pose '{pose_name}'")
        return {'FINISHED'}


# Placeholder operator to fix animation panel errors


class PROTEINBLENDER_PT_pose_library(Panel):
    """Panel for managing puppet poses"""
    bl_label = "Protein Pose Library"
    bl_idname = "PROTEINBLENDER_PT_pose_library"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "scene"
    bl_options = {'HIDE_HEADER', 'HEADER_LAYOUT_EXPAND'}
    bl_order = 5  # Position after Group Maker
    
    # NO POLL METHOD - ALWAYS SHOW THE PANEL
    
    def draw(self, context):
        layout = self.layout
        scene = context.scene
        
        # Create a box for the entire panel content (matching other panels)
        main_box = layout.box()

        # Add panel title inside the box
        main_box.label(text="Protein Pose Library", icon='ARMATURE_DATA')
        main_box.separator()
        
        has_puppets = bool(_scene_puppets(context))
        header_row = main_box.row()
        header_row.scale_y = 1.2
        header_row.enabled = has_puppets
        header_row.operator("proteinblender.create_pose", text="Create Pose", icon='ADD')
        
        # Check if pose_library exists
        if not hasattr(scene, 'pose_library'):
            error_box = main_box.box()
            error_box.label(text="Pose system not initialized", icon='ERROR')
            return
        
        # Check if there are poses
        if not scene.pose_library or len(scene.pose_library) == 0:
            info_box = main_box.box()
            info_box.label(text="No poses saved yet", icon='INFO')
            if has_puppets:
                info_box.label(text="Click 'Create Pose' to save puppet positions")
            else:
                info_box.label(text="Create a puppet first to save a pose")
            return
        
        main_box.separator()

        columns, icon_scale = _card_layout(context)
        grid = main_box.grid_flow(
            row_major=True,
            columns=columns,
            even_columns=True,
            even_rows=False,
            align=False,
        )
        active_idx = getattr(scene, 'active_pose_index', 0)

        for idx, pose in enumerate(scene.pose_library):
            pose_box = grid.box()
            pose_col = pose_box.column()

            # Header: name, and a magnifier that opens the picture full size.
            header = pose_col.row(align=True)
            header.label(text=pose.name,
                         icon='LAYER_ACTIVE' if idx == active_idx else 'LAYER_USED')
            icon_id = _pose_preview_icon(pose)
            if icon_id:
                zoom = header.operator("proteinblender.preview_pose_thumbnail",
                                       text="", icon='VIEWZOOM', emboss=False)
                zoom.pose_index = idx

            # The thumbnail, as large as the card allows.
            picture = pose_col.box()
            if icon_id:
                row = picture.row()
                row.alignment = 'CENTER'
                row.template_icon(icon_value=icon_id, scale=icon_scale)
                if getattr(pose, "thumbnail_stale", False):
                    note = picture.row()
                    note.alignment = 'CENTER'
                    note.scale_y = 0.7
                    note.label(text="Out of date - Update to recapture", icon='ERROR')
            else:
                row = picture.row()
                row.alignment = 'CENTER'
                row.scale_x = 3.0
                row.scale_y = 3.0
                row.label(text="", icon='IMAGE_DATA')
                note = picture.row()
                note.alignment = 'CENTER'
                note.scale_y = 0.7
                if getattr(pose, "thumbnail_stale", False):
                    note.label(text="No picture - Update to recapture", icon='ERROR')
                else:
                    note.label(text="Update to capture a picture", icon='INFO')

            # Puppets, compactly.
            if pose.puppet_names:
                puppet_names = pose.puppet_names.split(', ')
                for i in range(0, len(puppet_names), 2):
                    row = pose_col.row()
                    row.scale_y = 0.7
                    row.label(text=', '.join(puppet_names[i:i + 2]),
                              icon='ARMATURE_DATA' if i == 0 else 'BLANK1')

            if any(t.has_color for t in pose.transforms) or pose.color_variants:
                colors = pose_col.column(align=True)
                row = colors.row(align=True)
                pose_colors.draw_choice(row, pose, pose)
                add = row.operator("proteinblender.save_pose_color", text="", icon='ADD')
                add.pose_index = idx
                if pose_colors.variant(pose, pose.color_uid):
                    edit = row.operator("proteinblender.save_pose_color", text="", icon='GREASEPENCIL')
                    edit.pose_index = idx
                    edit.color_uid = pose.color_uid
                    remove = row.operator("proteinblender.delete_pose_color", text="", icon='X')
                    remove.pose_index = idx
                    remove.color_uid = pose.color_uid
                row = colors.row(align=True)
                row.enabled = pose.color_uid != pose_colors.KEEP
                apply = row.operator("proteinblender.apply_pose", text="Color Only")
                apply.pose_index = idx
                apply.colors_only = True
                key = row.operator("proteinblender.keyframe_pose_color", text="Key Color", icon='KEY_HLT')
                key.pose_index = idx

            # Action buttons
            button_row = pose_col.row(align=True)
            apply_op = button_row.operator("proteinblender.apply_pose", text="Apply")
            apply_op.pose_index = idx
            capture_op = button_row.operator("proteinblender.capture_pose", text="Update")
            capture_op.pose_index = idx
            delete_op = button_row.operator("proteinblender.delete_pose", text="", icon='TRASH')
            delete_op.pose_index = idx

            if pose.modified_timestamp:
                info_row = pose_col.row()
                info_row.scale_y = 0.6
                info_row.label(text=f"Modified: {pose.modified_timestamp[:10]}")


class PROTEINBLENDER_OT_preview_pose_thumbnail(Operator):
    """Show this pose's thumbnail full size"""
    bl_idname = "proteinblender.preview_pose_thumbnail"
    bl_label = "Pose Thumbnail"
    bl_description = "Show this pose's picture full size"
    bl_options = {'INTERNAL'}

    SCALE = 22.0  # UI units: the picture's side in the popup

    pose_index: IntProperty(name="Pose Index", default=0)

    def _pose(self, context):
        library = getattr(context.scene, "pose_library", ())
        if 0 <= self.pose_index < len(library):
            return library[self.pose_index]
        return None

    def invoke(self, context, event):
        pose = self._pose(context)
        if pose is None or not _pose_preview_icon(pose):
            return {'CANCELLED'}
        # invoke_popup multiplies width by Blender's UI_SCALE_FAC internally,
        # so pass the logical pixel width directly (do not multiply by ui_scale).
        width = int((self.SCALE + 2.0) * 20.0)
        return context.window_manager.invoke_popup(self, width=width)

    def draw(self, context):
        layout = self.layout
        pose = self._pose(context)
        if pose is None:
            return
        layout.label(text=pose.name, icon='ARMATURE_DATA')
        icon_id = _pose_preview_icon(pose)
        if icon_id:
            row = layout.row()
            row.alignment = 'CENTER'
            row.template_icon(icon_value=icon_id, scale=self.SCALE)
        if pose.puppet_names:
            layout.label(text=pose.puppet_names)

    def execute(self, context):
        return {'FINISHED'}


class PROTEINBLENDER_OT_toggle_puppet_selection(Operator):
    """Toggle puppet selection in pose creation dialog"""
    bl_idname = "proteinblender.toggle_puppet_selection"
    bl_label = "Toggle Puppet Selection"
    bl_options = {'INTERNAL'}
    
    puppet_id: StringProperty()
    operator_instance_id: StringProperty()
    
    def execute(self, context):
        # Find the create_pose operator instance by ID
        if hasattr(PROTEINBLENDER_OT_create_pose, '_active_instances'):
            instances = PROTEINBLENDER_OT_create_pose._active_instances
            if self.operator_instance_id in instances:
                instance = instances[self.operator_instance_id]
                # Toggle the selection state
                current = instance.selected_puppets.get(self.puppet_id, False)
                instance.selected_puppets[self.puppet_id] = not current
                # Force redraw
                for area in context.screen.areas:
                    area.tag_redraw()
                return {'FINISHED'}
        
        return {'CANCELLED'}


# Register classes

