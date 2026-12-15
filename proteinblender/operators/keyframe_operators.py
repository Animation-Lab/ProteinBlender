"""Keyframe operators for animation functionality"""

import bpy
import json
from functools import lru_cache
from bpy.types import Operator, PropertyGroup
from bpy.props import BoolProperty, IntProperty, CollectionProperty, StringProperty, EnumProperty
from ..utils.scene_manager import ProteinBlenderScene
from .morphset_operators import PBMorphKeyframeRow, populate_keyframe_rows
from ..core import morphsets
from ..core import assembly as assembly_core
from ..core import filament_animation
from ..core import pose_colors, pose_color_animation
from ..utils.chain_utils import get_puppet_member_objects as _resolve_puppet_member_objects
from ..utils.animation import (
    keyframe_transforms,
    delete_transform_keyframes,
    keyframe_color_properties,
    remove_color_keyframes,
    has_color_keyframe,
    color_key_frames,
    get_fcurves_from_action,
    ensure_quaternion_mode,
    capture_unkeyed_edits,
    restore_unkeyed_edits,
)
from ..utils.brownian import (
    get_brownian_metadata,
    save_brownian_metadata,
    find_previous_keyframe,
)


# ============================================================================
# Keyframe Metadata Storage Functions
# ============================================================================

def get_keyframe_metadata(controller_obj, frame):
    """Retrieve stored keyframe settings for a specific frame.

    Args:
        controller_obj: The puppet controller Empty object
        frame: The frame number to retrieve metadata for

    Returns:
        Dictionary with keyframe settings, or None if not found
    """
    if not controller_obj or 'pb_keyframe_metadata' not in controller_obj:
        return None

    try:
        metadata_str = controller_obj['pb_keyframe_metadata']
        metadata = json.loads(metadata_str)
        return metadata.get(str(frame), None)
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        print(f"Warning: Failed to load keyframe metadata: {e}")
        return None


def save_keyframe_metadata(controller_obj, frame, settings, color_row=None):
    """Save keyframe settings to controller object as custom property.

    Args:
        controller_obj: The puppet controller Empty object
        frame: The frame number to save metadata for
        settings: PuppetKeyframeSettings object with checkbox states
    """
    data = {
        'use_puppet': settings.use_puppet,
        'location': settings.keyframe_location,
        'rotation': settings.keyframe_rotation,
        'scale': settings.keyframe_scale,
        'pose': settings.keyframe_pose,
        'color': settings.keyframe_color,
    }
    if settings.keyframe_color and color_row and color_row.color_choice != "CURRENT":
        choice = color_row.color_choice
        if choice == "KEYED":
            choice = color_row["saved_choice"]
        pose_uid, uid = choice.split("/", 1)
        data.update(color_pose_uid=pose_uid, color_uid=uid)
        data.update((k, getattr(color_row, k)) for k in pose_color_animation.TIMING_FIELDS)
    store_keyframe_metadata(controller_obj, frame, data)


def store_keyframe_metadata(controller_obj, frame, data):
    if not controller_obj:
        return
    try:
        metadata = json.loads(controller_obj.get('pb_keyframe_metadata', '{}'))
    except (ValueError, TypeError):
        metadata = {}
    metadata[str(frame)] = data
    controller_obj['pb_keyframe_metadata'] = json.dumps(metadata)


def check_existing_keyframes(controller_obj, domain_objects, frame):
    """Check which properties actually have keyframes at the specified frame.

    This queries Blender's F-Curves to detect what's actually keyframed,
    which can be used to validate stored metadata.

    Args:
        controller_obj: The puppet controller Empty object
        domain_objects: List of domain objects belonging to this puppet
        frame: The frame number to check

    Returns:
        Dictionary with boolean values for each property type
    """
    keyframe_state = {
        'location': False,
        'rotation': False,
        'scale': False,
        'pose': False,
        'color': False
    }

    # Check controller object F-Curves
    if controller_obj and controller_obj.animation_data and controller_obj.animation_data.action:
        action = controller_obj.animation_data.action
        fcurves = get_fcurves_from_action(action, controller_obj.animation_data)
        for fcurve in fcurves:
            # Check if any keyframe exists at this frame
            for kf in fcurve.keyframe_points:
                if abs(kf.co.x - frame) < 0.01:  # Frame match (with float tolerance)
                    if 'location' in fcurve.data_path:
                        keyframe_state['location'] = True
                    elif 'rotation' in fcurve.data_path:
                        keyframe_state['rotation'] = True
                    elif 'scale' in fcurve.data_path:
                        keyframe_state['scale'] = True
                    break

    # Check domain objects for pose keyframes (local transforms)
    for domain_obj in domain_objects:
        if domain_obj.animation_data and domain_obj.animation_data.action:
            action = domain_obj.animation_data.action
            fcurves = get_fcurves_from_action(action, domain_obj.animation_data)
            for fcurve in fcurves:
                for kf in fcurve.keyframe_points:
                    if abs(kf.co.x - frame) < 0.01:
                        # Any keyframe on domain objects indicates pose keyframing
                        keyframe_state['pose'] = True
                        break
                if keyframe_state['pose']:
                    break
        if keyframe_state['pose']:
            break

    # Check for color keyframes in geometry nodes
    for domain_obj in domain_objects:
        if has_color_keyframe(domain_obj, frame):
            keyframe_state['color'] = True
            break

    return keyframe_state




def validate_keyframe_metadata(controller_obj, domain_objects, frame, stored_settings):
    """Validate stored metadata against actual F-Curves.

    Args:
        controller_obj: The puppet controller Empty object
        domain_objects: List of domain objects
        frame: Frame number to validate
        stored_settings: Dictionary of stored settings

    Returns:
        List of discrepancy messages (empty if everything matches)
    """
    if not stored_settings:
        return []

    actual_state = check_existing_keyframes(controller_obj, domain_objects, frame)
    discrepancies = []

    # Check each property
    for key in ['location', 'rotation', 'scale', 'pose', 'color']:
        stored_value = stored_settings.get(key, False)
        actual_value = actual_state.get(key, False)

        if stored_value and not actual_value:
            discrepancies.append(f"{key.capitalize()} metadata indicates keyframe, but none found in timeline")
        elif not stored_value and actual_value:
            discrepancies.append(f"{key.capitalize()} keyframe found in timeline, but metadata says unchecked")

    return discrepancies


# ============================================================================
# Keyframe target discovery (single source of truth)
# ============================================================================

def get_keyframe_targets(context):
    """Return ``[(label, object, kind, item_id)]`` for everything ProteinBlender
    can keyframe: puppet controllers (kind ``'PUPPET'``), DNA/RNA molecule
    objects (kind ``'MOLECULE'``, keyframed directly), membrane roots
    (kind ``'MEMBRANE'`` — root transform + holes + lattice deformation) and
    helical filaments (kind ``'FILAMENT'`` — molecule transform + bend rig +
    the numbers it is built from, see ``core.filament_animation``).

    Shared by the Create dialog, the keyframe list and keyframe deletion so all
    three agree on what is animatable.
    """
    scene = context.scene
    sm = ProteinBlenderScene.get_instance()
    targets, seen = [], set()
    for item in scene.outliner_items:
        if (item.item_type == 'PUPPET' and item.item_id != "puppets_separator"
                and item.controller_object_name):
            obj = bpy.data.objects.get(item.controller_object_name)
            if obj and obj.name not in seen:
                seen.add(obj.name)
                targets.append((item.name, obj, 'PUPPET', item.item_id))
    for item in scene.outliner_items:
        if item.item_type == 'DNA_RNA':
            mol = sm.molecules.get(item.item_id)
            obj = (mol.object if mol else None) or bpy.data.objects.get(item.object_name)
            if obj and obj.name not in seen:
                seen.add(obj.name)
                targets.append((item.name, obj, 'MOLECULE', item.item_id))
    for item in scene.outliner_items:
        if item.item_type == 'MEMBRANE':
            obj = bpy.data.objects.get(item.object_name)
            if obj and obj.name not in seen and obj.get("pb_is_membrane", False):
                seen.add(obj.name)
                targets.append((item.name, obj, 'MEMBRANE', item.item_id))
    for molecule in list(sm.molecules.values()):
        try:
            obj = molecule.object
        except ReferenceError:
            continue
        if (obj is None or obj.name in seen
                or not filament_animation.is_filament(molecule)):
            continue
        seen.add(obj.name)
        targets.append((_protein_label(scene, molecule), obj, 'FILAMENT',
                        molecule.identifier))
    for label, objects, item_id in _hetero_targets(scene):
        # A protein's ligands together: each is listed on its own as well.
        if _is_ligands_group(scene, item_id):
            continue
        for obj in objects:
            if obj.name not in seen:
                seen.add(obj.name)
                targets.append((label, obj, 'HETERO', item_id))
    for morph in morphsets.morphs(scene):
        targets.append((morph.name, morph, 'MORPHSET', morph[morphsets.MORPH]))
    return targets


#: How the id that keys a protein's ligands together ends: the protein's id
#: comes before it, and each ligand's row id is it and the ligand's number.
_LIGANDS_ID = "_hetero_ligand"


def _ligands_id(item_id):
    """The id that keys the ligands of a ligand's protein together, for that
    ligand's row id, or '' for any other row."""
    group = item_id.rpartition("_")[0]
    return group if group.endswith(_LIGANDS_ID) else ""


def _is_ligands_group(scene, item_id):
    """Whether an id from :func:`_hetero_targets` keys a protein's ligands
    together. A file saved while a protein's ligands were one object lists
    that object under this id: then it is that object's own row."""
    return (item_id.endswith(_LIGANDS_ID)
            and not any(row.item_id == item_id for row in scene.outliner_items))


def _hetero_targets(scene):
    """``[(label, objects, item_id)]`` for each protein's ligands together, for
    each ligand, and for its ions and its water.

    Each protein's ligands come first, together as "4BV3 Ligands" and then one
    by one by their own names, wherever the outliner lists them; its ions and
    water follow, as "4BV3 Ions" and "4BV3 Water".
    """
    from ..core.hetero_groups import row_objects
    rows = {item.item_id: item for item in scene.outliner_items}
    ligands, others = {}, {}
    for item in scene.outliner_items:
        if item.item_type != 'HETERO' or item.reference_target_id or "_ref_" in item.item_id:
            continue
        objects = row_objects(item)
        if not objects:
            continue
        group = _ligands_id(item.item_id)
        if group:
            ligands.setdefault(group[:-len(_LIGANDS_ID)], []).append(
                (item.name, objects, item.item_id))
            continue
        protein = rows.get(item.parent_id)
        label = f"{protein.name if protein else ''} {item.name.split(' (')[0]}".strip()
        others.setdefault(item.parent_id, []).append((label, objects, item.item_id))
    found = []
    for protein_id in dict.fromkeys([*ligands, *others]):
        mine = ligands.get(protein_id, [])
        if mine:
            protein = rows.get(protein_id)
            label = f"{protein.name if protein else protein_id} Ligands"
            found.append((label, [obj for _name, objects, _id in mine for obj in objects],
                          protein_id + _LIGANDS_ID))
            found.extend(mine)
        found.extend(others.get(protein_id, []))
    return found


def _protein_label(scene, molecule):
    """What the PB Outliner calls a protein - "Microtubule", not an id."""
    row = next((item for item in scene.outliner_items
                if item.item_type == 'PROTEIN'
                and item.item_id == molecule.identifier), None)
    return row.name if row is not None else molecule.identifier


def get_filament_bend_objects(obj):
    """The bend curve plus its control nodes for a filament's molecule object.

    Keyed with full transforms, like a DNA bend, so a node that was turned
    as well as moved plays back as it was left."""
    if obj is None:
        return []
    from ..core import bend_rig, symmetry_bend
    curve = bend_rig.get_curve(symmetry_bend.SPEC, obj)
    objs = [curve] if curve is not None else []
    objs.extend(bend_rig.get_nodes(symmetry_bend.SPEC, obj))
    return objs


def _filament_molecule(item_id):
    return ProteinBlenderScene.get_instance().molecules.get(item_id)


def get_membrane_holes(mem_obj):
    """Hole-controller empties belonging to a membrane (or [] if none). Each
    hole's transform IS what shapes the hole — its world position is the hole
    centre, its scale the radius — so all of them must be keyframed for a
    membrane animation to capture hole movement."""
    if mem_obj is None:
        return []
    return [c for c in mem_obj.children
            if c.get("pb_is_membrane_hole", False) and c.users_collection]


def get_membrane_lattice(mem_obj):
    """Lattice deformer child of a membrane, or None if it has none. The
    surface deformation lives in the lattice DATA's ``points[i].co_deform``,
    NOT in the lattice OBJECT's transform — keyframes for deformation must
    target the data block, not the object."""
    if mem_obj is None:
        return None
    for c in mem_obj.children:
        if c.type == "LATTICE":
            return c
    return None


def get_dna_bend_nodes(dna_obj):
    """Bend control-node empties for a DNA/RNA object, or [] if it has no bend
    rig. These empties drive the bend curve, so they must be keyframed for a
    bend to animate — the molecule's own transform does NOT capture the shape."""
    if dna_obj is None:
        return []
    try:
        from ..dna_builder.bender import get_bend_nodes
        return get_bend_nodes(dna_obj)
    except Exception:
        return []


def get_dna_bend_objects(dna_obj):
    """The bend curve plus its control-node empties — every object whose
    transform shapes a DNA/RNA bend (empty list if there's no bend rig). All
    must be keyframed with FULL transforms: a hook responds to a node's
    rotation and scale, not only its location, so location-only keys would drop
    any twist the user dialed in."""
    if dna_obj is None:
        return []
    objs = []
    try:
        from ..dna_builder.bender import get_bend_curve
        curve = get_bend_curve(dna_obj)
        if curve is not None:
            objs.append(curve)
    except Exception:
        pass
    objs.extend(get_dna_bend_nodes(dna_obj))
    return objs


def get_keyframe_animated_objects(obj, kind):
    """Every object whose transform F-curves make up one keyframe target's
    animation. The target object itself, plus — for a DNA/RNA molecule (kind
    'MOLECULE') — its bend curve and control nodes, and for a membrane (kind
    'MEMBRANE') — its hole controllers. A single keyframe in the Animate panel
    captures the full target (bend / holes) automatically, no extra step.

    The membrane LATTICE is intentionally NOT in this list: its deformation
    keys live on ``lattice.data.animation_data``, not on the object — see
    :func:`get_keyframe_frames` and the create/delete operators, which handle
    that separate data-block path explicitly.
    """
    objs = [obj]
    if kind == 'MOLECULE':
        objs.extend(get_dna_bend_objects(obj))
    elif kind == 'MEMBRANE':
        objs.extend(get_membrane_holes(obj))
    elif kind == 'FILAMENT':
        objs.extend(get_filament_bend_objects(obj))
    return objs


def _iter_lattice_data_fcurves(mem_obj):
    """F-curves on a membrane's lattice DATA block (``points[i].co_deform``
    channels), or an empty iterator if the membrane has no lattice / no keys.
    Surface-deformation keys never appear on the lattice object itself, so
    every place that scans for membrane keyframes must also visit this."""
    lat = get_membrane_lattice(mem_obj)
    if lat is None or lat.data is None:
        return
    ad = lat.data.animation_data
    if not ad or not ad.action:
        return
    for fc in get_fcurves_from_action(ad.action, ad):
        yield fc


def _target_owned_object_names(context, obj, kind, item_id):
    """Every Blender object a user could plausibly click in the viewport to
    *mean* this keyframe target — the target itself plus the children whose
    transforms the target's animation captures. Used by
    ``get_filtered_keyframe_targets`` to decide whether the current selection
    matches a given target."""
    names = {obj.name}
    if kind == 'MORPHSET':
        names.update(o.name for o in morphsets.outputs(context.scene, obj[morphsets.MORPH]))
        if obj.parent:
            names.add(obj.parent.name)
        names.update(m['object'].name for m in morphsets.records(obj) if m.get('object'))
    if kind == 'PUPPET':
        # Use the local wrapper (context, item_id), NOT the raw chain_utils
        # function — that one has signature (scene, scene_manager, puppet_item)
        # and a wrong-arity call breaks the panel as soon as a puppet exists.
        for o in get_puppet_member_objects(context, item_id):
            if o is not None:
                names.add(o.name)
                if o.get("pb_is_nucleic_acid", False):
                    for bo in get_dna_bend_objects(o):
                        if bo is not None:
                            names.add(bo.name)
    elif kind == 'MOLECULE':
        for o in get_dna_bend_objects(obj):
            if o is not None:
                names.add(o.name)
    elif kind == 'MEMBRANE':
        for o in get_membrane_holes(obj):
            if o is not None:
                names.add(o.name)
        lat = get_membrane_lattice(obj)
        if lat is not None:
            names.add(lat.name)
    elif kind == 'FILAMENT':
        names.update(o.name for o in get_filament_bend_objects(obj))
        molecule = _filament_molecule(item_id)
        if molecule is not None:
            names.update(d.object.name for d in molecule.domains.values()
                         if d.object is not None)
    return names


def get_filtered_keyframe_targets(context):
    """Return ``(targets, n_selected)`` — the subset of keyframe targets that
    the user's current selection implies, plus how many selected objects we
    matched against. If nothing relevant is selected, return ALL targets
    with ``n_selected = 0`` so the panel keeps showing every keyframe.

    A target is included if any of its owned objects (target itself + its
    members / holes / bend nodes / lattice) is in the selection — so a user
    can click a puppet member chain, or a single membrane hole, to scope
    the keyframe view to that target."""
    all_targets = get_keyframe_targets(context)
    selected_names = {o.name for o in context.selected_objects}
    if not selected_names:
        return all_targets, 0

    filtered = []
    matched_sel_names = set()
    for tgt in all_targets:
        label, obj, kind, item_id = tgt
        owned = _target_owned_object_names(context, obj, kind, item_id)
        hits = owned & selected_names
        if hits:
            filtered.append(tgt)
            matched_sel_names |= hits

    # If the selection didn't intersect ANY keyframe target, fall back to all
    # — selecting an unrelated light/camera shouldn't blank the panel.
    if not filtered:
        return all_targets, 0
    return filtered, len(matched_sel_names)


def get_keyframe_frames(context, targets=None):
    """Sorted unique integer frames with a keyframe on any keyframe target
    (puppet controllers, DNA/RNA molecules + bend nodes, membrane roots +
    holes + lattice-point deformation).

    Pass ``targets`` to restrict the scan to a specific subset — e.g. the
    selection-filtered list returned by
    :func:`get_filtered_keyframe_targets`.

    Brownian-baked keyframes (type ``'JITTER'``) are excluded — they're an
    internal effect, not user keyframes, and would otherwise flood the
    Keyframes list with the dozens of jitter steps per segment. The bake
    intentionally skips a segment's start/end frames (those stay user
    keyframes), so dropping JITTER never hides a frame the user created."""
    if targets is None:
        targets = get_keyframe_targets(context)
    frames = set()
    for _label, obj, kind, _item_id in targets:
        for o in get_keyframe_animated_objects(obj, kind):
            ad = o.animation_data
            if ad and ad.action:
                for fc in get_fcurves_from_action(ad.action, ad):
                    for kp in fc.keyframe_points:
                        if kp.type == 'JITTER':
                            continue
                        frames.add(int(round(kp.co[0])))
        if kind == 'MEMBRANE':
            for fc in _iter_lattice_data_fcurves(obj):
                for kp in fc.keyframe_points:
                    if kp.type == 'JITTER':
                        continue
                    frames.add(int(round(kp.co[0])))
        if kind == 'HETERO':
            # Color and size keys sit on the group's node tree, not the object.
            from ..core.hetero_groups import keyed_frames
            frames.update(keyed_frames(obj))
        if kind == 'PUPPET':
            for member in get_puppet_member_objects(context, _item_id):
                frames.update(color_key_frames(member))
    return sorted(frames)


def keyframe_lattice_deformation(mem_obj, frame):
    """Keyframe every lattice point's ``co_deform`` for a membrane at *frame*.
    Returns the number of points keyed (0 if the membrane has no lattice).

    The lattice itself is a single data block animated point-by-point — one
    F-curve per point per axis — so even a small 5x5x5 lattice produces 375
    F-curves. That's by design: every deformation handle needs its own
    interpolation timeline."""
    lat = get_membrane_lattice(mem_obj)
    if lat is None or lat.data is None:
        return 0
    n = 0
    for i in range(len(lat.data.points)):
        try:
            lat.data.keyframe_insert(
                data_path=f"points[{i}].co_deform", frame=frame)
            n += 1
        except Exception:
            pass
    return n


def delete_lattice_deformation_keyframes(mem_obj, frame):
    """Remove every lattice-point ``co_deform`` key for *mem_obj* at *frame*.
    Inverse of :func:`keyframe_lattice_deformation`; called from the unified
    Delete Keyframe operator so membrane deletion mirrors object transforms."""
    lat = get_membrane_lattice(mem_obj)
    if lat is None or lat.data is None:
        return
    ad = lat.data.animation_data
    if not ad or not ad.action:
        return
    for fc in list(get_fcurves_from_action(ad.action, ad)):
        # Walk a copy of keyframe_points so we can mutate while iterating.
        for kp in list(fc.keyframe_points):
            if abs(kp.co.x - frame) < 0.01:
                try:
                    fc.keyframe_points.remove(kp)
                except Exception:
                    pass


def get_puppet_member_objects(context, puppet_id):
    """Every Blender object belonging to a puppet, resolved by item_id.

    Thin wrapper over the shared resolver in chain_utils (the single source of
    truth, also used by selection sync) that looks the puppet row up by id."""
    scene = context.scene
    puppet_item = next(
        (it for it in scene.outliner_items
         if it.item_id == puppet_id and it.item_type == 'PUPPET'), None)
    if not puppet_item:
        return []
    return _resolve_puppet_member_objects(
        scene, ProteinBlenderScene.get_instance(), puppet_item)


def delete_keyframe_metadata(controller_obj, frame):
    """Remove a single frame's entry from an object's pb_keyframe_metadata."""
    if not controller_obj or 'pb_keyframe_metadata' not in controller_obj:
        return
    try:
        meta = json.loads(controller_obj['pb_keyframe_metadata'])
    except (ValueError, TypeError):
        return
    if str(frame) in meta:
        del meta[str(frame)]
        controller_obj['pb_keyframe_metadata'] = json.dumps(meta)


# ============================================================================
# Property Groups and Operators
# ============================================================================

@lru_cache(maxsize=256)
def _color_menu(choices):
    return [("CURRENT", "Current colors", "Key the displayed colors", 'COLOR', 0)] + [
        (uid, label, "Start a color change at this frame", 'COLOR', i)
        for i, (uid, label) in enumerate(choices, 1)]


def _key_color_items(self, context):
    choices = []
    if "saved_choice" in self:
        choices.append(("KEYED", "Keyed colors"))
    for pose in (context or bpy.context).scene.pose_library:
        if not pose.uid or self.name not in pose.puppet_ids.split(","):
            continue
        for uid, label, *_ in pose_colors.choice_items(pose, context):
            included = pose_colors.palette(pose, uid)
            if any(t.puppet_id == self.name and t.slot_id in included for t in pose.transforms):
                choices.append((f"{pose.uid}/{uid}", f"{pose.name} · {label}"))
    return _color_menu(tuple(choices))


def _library_colors(scene, puppet_id, choice):
    pose_uid, _, uid = choice.partition("/")
    pose = next((p for p in scene.pose_library if p.uid == pose_uid), None)
    if pose is None or (uid != pose_colors.CAPTURED and not pose_colors.variant(pose, uid)):
        return {}
    return {obj: color for _, obj, color in pose_colors.targets(scene, pose, uid, puppet_id)}


def _restore_color_choice(context, row, objects, frame, settings):
    """Editing a transform must not silently recolor an older animation."""
    choice = settings["color_pose_uid"] + "/" + settings["color_uid"]
    saved = pose_color_animation.keyed_colors(objects, frame)
    if not saved:
        return
    if saved != _library_colors(context.scene, row.name, choice):
        # Keep the original link for subsequent edits and expose both options
        # when a saved swatch has changed or disappeared.
        row["saved_choice"] = choice
        row["saved_frame"] = frame
        choice = "KEYED"
    row.color_choice = choice
    for key in pose_color_animation.TIMING_FIELDS:
        setattr(row, key, settings[key])


class PBPoseColorKeyframeRow(pose_colors.ColorTiming, PropertyGroup):
    """Optional, keyed by puppet ID. Keep scripted puppet_items compatible.

    Blender requires every field in collection rows passed to bpy.ops. This
    menu is transient. Its stored metadata uses the two UIDs, never an index.
    """
    color_choice: EnumProperty(name="Color", items=_key_color_items)


class PuppetKeyframeSettings(PropertyGroup):
    """Property group for puppet keyframe settings"""
    puppet_id: StringProperty(name="Puppet ID")
    puppet_name: StringProperty(name="Puppet Name")
    controller_object_name: StringProperty(name="Controller Object")
    # 'PUPPET'   – controller Empty + domain poses;
    # 'MOLECULE' – a DNA/RNA molecule object, keyframed directly (no controller
    #              or poses; its bend rig is captured automatically);
    # 'MEMBRANE' – a lipid bilayer root: root transform + hole controllers
    #              + lattice point deformation (each through its own path).
    item_kind: StringProperty(name="Item Kind", default='PUPPET')
    
    # Main checkbox to enable/disable this item (puppet OR DNA/RNA strand)
    use_puppet: BoolProperty(
        name="Include",
        description="Include this item in keyframing",
        default=False
    )

    # Transform checkboxes - all default to True. For a puppet these affect the
    # controller Empty; for a DNA/RNA strand they keyframe the molecule object
    # directly (and its bend curve + control nodes if a bend rig is attached).
    keyframe_location: BoolProperty(
        name="Location",
        description="Keyframe location (puppet controller, or DNA/RNA object + bend rig)",
        default=True
    )
    keyframe_rotation: BoolProperty(
        name="Rotation",
        description="Keyframe rotation (puppet controller, or DNA/RNA object + bend rig)",
        default=True
    )
    keyframe_scale: BoolProperty(
        name="Scale",
        description="Keyframe scale (puppet controller, or DNA/RNA object + bend rig)",
        default=True
    )
    keyframe_color: BoolProperty(
        name="Color",
        description="Keyframe domain colors",
        default=True
    )
    keyframe_pose: BoolProperty(
        name="Pose",
        description="Keyframe domain poses (relative positions within puppet)",
        default=True
    )

    # Brownian motion settings
    brownian_enabled: BoolProperty(
        name="Brownian Motion",
        description="Enable Brownian motion for this keyframe segment",
        default=False
    )


class PBHeteroKeyframeRow(PropertyGroup):
    """One ligand, all of a protein's, its ions or its water in Create Keyframe.

    A collection of its own rather than more columns on
    :class:`PuppetKeyframeSettings`: Blender requires every field of a row
    passed as a dict, so new fields there broke every script that already
    builds puppet rows.
    """
    item_id: StringProperty(name="Row")
    name: StringProperty(name="Name")
    object_name: StringProperty(name="Object")
    use_group: BoolProperty(
        name="Keyframe",
        description="Record this group at this frame; unchecked rows keep their existing animation",
        default=False)
    keyframe_visibility: BoolProperty(
        name="Visibility", default=True,
        description="Keyframe whether these atoms are shown, as the outliner eye has them now")
    keyframe_color: BoolProperty(
        name="Color", default=True, description="Keyframe their color")
    keyframe_size: BoolProperty(
        name="Size", default=True, description="Keyframe the size of their atoms and bonds")


class PBLigandsKeyframeFolder(PropertyGroup):
    """Whether a protein's ligands are listed one by one in Create Keyframe.

    Apart from :class:`PBHeteroKeyframeRow`, which scripts pass whole.
    """
    item_id: StringProperty(name="Row")
    is_open: BoolProperty(name="Each Ligand", default=False,
                          description="List each ligand, to keyframe it on its own")


class PROTEINBLENDER_OT_create_keyframe(Operator):
    """Create keyframes for puppet animations"""
    bl_idname = "proteinblender.create_keyframe"
    bl_label = "Create Keyframe"
    bl_options = {'REGISTER', 'UNDO'}

    # Live handle to the currently-open dialog instance. Modal operators
    # invoked via invoke_props_dialog don't appear in wm.operators until
    # they finish, so the Select All / Select None buttons inside the
    # dialog can't find this instance through the usual operator history.
    # invoke() stashes self here; execute()/cancel() clear it. The Select
    # helpers read it directly to mutate puppet_items on the live form.
    _active_instance = None

    frame_number: IntProperty(
        name="Frame",
        description="Frame number for keyframe",
        default=1,
        min=1
    )

    pose_color_items: CollectionProperty(type=PBPoseColorKeyframeRow)
    morph_items: CollectionProperty(type=PBMorphKeyframeRow)
    hetero_items: CollectionProperty(type=PBHeteroKeyframeRow)
    hetero_folders: CollectionProperty(type=PBLigandsKeyframeFolder)

    puppet_items: CollectionProperty(
        type=PuppetKeyframeSettings,
        name="Puppet Items",
        description="Collection of puppets to keyframe"
    )



    def get_puppet_objects(self, context, puppet_id):
        """Every Blender object belonging to a puppet (see
        :func:`get_puppet_member_objects`)."""
        return get_puppet_member_objects(context, puppet_id)

    def _keyframe_targets_of(self, context, puppet_items):
        """Every datablock ``execute`` will write animation to for these rows -
        controllers, puppet members, DNA bend rigs, membrane holes, and the
        membrane LATTICE DATA (whose ``co_deform`` keys live on the data block,
        not the object). Used to protect un-keyed edits across a frame change.
        """
        targets = []
        for item in puppet_items:
            obj = bpy.data.objects.get(item.controller_object_name)
            if obj is None:
                continue
            targets.extend(get_keyframe_animated_objects(obj, item.item_kind))
            if item.item_kind == 'PUPPET':
                members = self.get_puppet_objects(context, item.puppet_id)
                targets.extend(members)
                targets.extend(o for molecule in filament_animation.filaments_drawn_by(members)
                               for o in filament_animation.bend_objects(molecule))
                for m in members:
                    if m is not None and m.get("pb_is_nucleic_acid", False):
                        targets.extend(get_dna_bend_objects(m))
            elif item.item_kind == 'MEMBRANE':
                lattice = get_membrane_lattice(obj)
                if lattice is not None and lattice.data is not None:
                    targets.append(lattice.data)
        return targets

    def invoke(self, context, event):
        scene = context.scene

        # Clear previous items
        self.puppet_items.clear()
        self.pose_color_items.clear()

        # Set frame to current frame
        self.frame_number = scene.frame_current

        # Add all puppets from the outliner
        if hasattr(scene, 'outliner_items'):
            for item in scene.outliner_items:
                # Only include actual puppets (not separator)
                if item.item_type == 'PUPPET' and item.item_id != "puppets_separator":
                    # Only include puppets with a controller object
                    if item.controller_object_name:
                        puppet_item = self.puppet_items.add()
                        puppet_item.puppet_id = item.item_id
                        color_row = self.pose_color_items.add()
                        color_row.name = item.item_id
                        puppet_item.puppet_name = item.name
                        puppet_item.controller_object_name = item.controller_object_name

                        # Try to load existing keyframe metadata for this frame
                        controller_obj = bpy.data.objects.get(item.controller_object_name)
                        existing_settings = get_keyframe_metadata(controller_obj, self.frame_number)

                        if existing_settings:
                            # Restore previous settings from metadata
                            puppet_item.use_puppet = existing_settings.get('use_puppet', False)
                            puppet_item.keyframe_location = existing_settings.get('location', True)
                            puppet_item.keyframe_rotation = existing_settings.get('rotation', True)
                            puppet_item.keyframe_scale = existing_settings.get('scale', True)
                            puppet_item.keyframe_color = existing_settings.get('color', True)
                            puppet_item.keyframe_pose = existing_settings.get('pose', True)
                            # Validate metadata against actual F-Curves
                            domain_objects = self.get_puppet_objects(context, item.item_id)
                            if existing_settings.get("color_pose_uid"):
                                _restore_color_choice(context, color_row, domain_objects,
                                                      self.frame_number, existing_settings)
                            discrepancies = validate_keyframe_metadata(
                                controller_obj, domain_objects, self.frame_number, existing_settings
                            )

                            if discrepancies:
                                print(f"⚠ Keyframe metadata validation warnings for '{item.name}' at frame {self.frame_number}:")
                                for msg in discrepancies:
                                    print(f"  - {msg}")
                        else:
                            # No metadata found - use defaults
                            puppet_item.use_puppet = False  # Unchecked by default
                            puppet_item.keyframe_location = True
                            puppet_item.keyframe_rotation = True
                            puppet_item.keyframe_scale = True
                            puppet_item.keyframe_color = True
                            puppet_item.keyframe_pose = True

                        # Load Brownian motion settings
                        brownian_metadata = get_brownian_metadata(controller_obj)
                        frame_key = str(self.frame_number)
                        if frame_key in brownian_metadata:
                            puppet_item.brownian_enabled = brownian_metadata[frame_key].get('enabled', False)
                        else:
                            puppet_item.brownian_enabled = False

        # Add DNA/RNA molecules as directly-keyframable items. Unlike puppets
        # (controller Empty + domain poses), a nucleic-acid molecule is
        # keyframed on its own object's transform — no controller, no poses.
        sm = ProteinBlenderScene.get_instance()
        for item in scene.outliner_items:
            if item.item_type != 'DNA_RNA':
                continue
            mol = sm.molecules.get(item.item_id)
            obj = (mol.object if mol else None) or bpy.data.objects.get(item.object_name)
            if not obj:
                continue
            mol_item = self.puppet_items.add()
            mol_item.item_kind = 'MOLECULE'
            mol_item.puppet_id = item.item_id
            mol_item.puppet_name = item.name
            mol_item.controller_object_name = obj.name
            existing = get_keyframe_metadata(obj, self.frame_number)
            mol_item.use_puppet = existing.get('use_puppet', False) if existing else False
            mol_item.keyframe_location = existing.get('location', True) if existing else True
            mol_item.keyframe_rotation = existing.get('rotation', True) if existing else True
            mol_item.keyframe_scale = existing.get('scale', True) if existing else True
            mol_item.keyframe_pose = False    # nucleic acids have no domain poses
            mol_item.keyframe_color = False   # per-base color handled elsewhere
            mol_item.brownian_enabled = False

        # Add membrane roots. Each membrane is one row; ticking it captures the
        # root transform PLUS every hole controller (as full transforms) and
        # every lattice-point co_deform — see execute(). The user gets one
        # checkbox for the whole bilayer rather than one per sub-piece.
        for item in scene.outliner_items:
            if item.item_type != 'MEMBRANE':
                continue
            obj = bpy.data.objects.get(item.object_name)
            if not obj or not obj.get("pb_is_membrane", False):
                continue
            mem_item = self.puppet_items.add()
            mem_item.item_kind = 'MEMBRANE'
            mem_item.puppet_id = item.item_id
            mem_item.puppet_name = item.name
            mem_item.controller_object_name = obj.name
            existing = get_keyframe_metadata(obj, self.frame_number)
            mem_item.use_puppet = existing.get('use_puppet', False) if existing else False
            mem_item.keyframe_location = existing.get('location', True) if existing else True
            mem_item.keyframe_rotation = existing.get('rotation', True) if existing else True
            mem_item.keyframe_scale = existing.get('scale', True) if existing else True
            mem_item.keyframe_pose = False
            mem_item.keyframe_color = False
            mem_item.brownian_enabled = False

        # Helical filaments - a Create New Cytoskeleton build or a helix from
        # Create New Assembly. One row each: ticking it keys where the
        # filament stands, its bend and every number it is built from.
        for label, obj, kind, item_id in get_keyframe_targets(context):
            if kind != 'FILAMENT':
                continue
            fil_item = self.puppet_items.add()
            fil_item.item_kind = 'FILAMENT'
            fil_item.puppet_id = item_id
            fil_item.puppet_name = label
            fil_item.controller_object_name = obj.name
            existing = get_keyframe_metadata(obj, self.frame_number)
            fil_item.use_puppet = existing.get('use_puppet', False) if existing else False
            fil_item.keyframe_location = existing.get('location', True) if existing else True
            fil_item.keyframe_rotation = existing.get('rotation', True) if existing else True
            fil_item.keyframe_scale = existing.get('scale', True) if existing else True
            fil_item.keyframe_pose = False
            fil_item.keyframe_color = False
            fil_item.brownian_enabled = False

        self.hetero_items.clear()
        self.hetero_folders.clear()
        for label, objects, item_id in _hetero_targets(scene):
            row = self.hetero_items.add()
            row.item_id, row.name = item_id, label
            if _is_ligands_group(scene, item_id):
                self.hetero_folders.add().item_id = item_id
            else:
                row.object_name = objects[0].name

        populate_keyframe_rows(self, context)
        self._morph_frame = self.frame_number

        # Publish self so the in-dialog Select All / Select None buttons
        # can mutate puppet_items on this live instance.
        type(self)._active_instance = self

        # Show popup dialog
        return context.window_manager.invoke_props_dialog(self, width=660)

    def check(self, context):
        # Rebuild enabled state / expanded member rows after widget changes.
        if getattr(self, '_morph_frame', self.frame_number) != self.frame_number:
            populate_keyframe_rows(self, context)
            self._morph_frame = self.frame_number
        return True

    def draw(self, context):
        layout = self.layout
        
        # Frame number input
        row = layout.row()
        row.label(text="Frame:")
        row.prop(self, "frame_number", text="")
        
        layout.separator()
        
        from ..core.model_morphsets import neighbors
        if self.morph_items:
            layout.label(text='Morphsets', icon='IPO_EASE_IN_OUT')
        for item in self.morph_items:
            morph_box = layout.box()
            row = morph_box.row(align=True)
            row.prop(item, 'use_morph', text='')
            row.label(text=item.name)
            controls = row.row(align=True)
            controls.enabled = item.use_morph
            controls.prop(item, 'state', text='')
            controls.prop(item, 'visible', text='', icon='HIDE_OFF' if item.visible else 'HIDE_ON')
            controls.prop(item, 'show_visibility', text='', icon='TRIA_DOWN' if item.show_visibility else 'TRIA_RIGHT', emboss=False)
            if str(self.frame_number) in morphsets.morph_keys(context.scene, item.morph_id):
                op = row.operator('proteinblender.remove_morph_key', text='', icon='KEYFRAME_HLT')
                op.morph_id, op.frame = item.morph_id, self.frame_number
            if item.show_visibility:
                members = morph_box.column()
                members.enabled = item.use_morph and item.visible
                members.label(text='Visible members at this frame:')
                for member in item.members:
                    members.prop(member, 'visible', text=member.name)
            if item.use_morph:
                morph = morphsets.find(context.scene, item.morph_id)
                cycle = morph_box.operator('proteinblender.cycle_conformations',
                                           text='Cycle through Conformations…', icon='TIME')
                cycle.morph_id = item.morph_id
                before, after = neighbors(context.scene, morph, self.frame_number)
                if before:
                    morph_box.label(text='Previous key: ' + before)
                if after:
                    morph_box.label(text='Next key: ' + after)
                if not before and not after:
                    morph_box.label(text='Add a key at another frame to create a transition.', icon='INFO')
        if morphsets.sets(context.scene) and not self.morph_items:
            layout.label(text='Create a Morphset with protein chains/domains in Builders.', icon='INFO')

        if self.hetero_items:
            layout.label(text='Ligands, Ions & Water', icon='PHYSICS')
            group_box = layout.box()
            folders = {folder.item_id: folder for folder in self.hetero_folders}
            rows = {item.item_id: item for item in self.hetero_items}
            for item in self.hetero_items:
                # A ligand's row id is its protein's ligands' id and its number.
                folder = folders.get(_ligands_id(item.item_id))
                if folder is not None and not folder.is_open:
                    continue
                row = group_box.row(align=False)
                if folder is not None:
                    # Keyed with the rest of them while Ligands is ticked.
                    row.enabled = not rows[folder.item_id].use_group
                    row.label(text='', icon='BLANK1')
                row.prop(item, 'use_group', text='')
                row.label(text=item.name)
                if item.item_id in folders:
                    row.prop(folders[item.item_id], 'is_open', text='', emboss=False,
                             icon='TRIA_DOWN' if folders[item.item_id].is_open
                             else 'TRIA_RIGHT')
                channels = row.row(align=True)
                channels.enabled = item.use_group
                channels.prop(item, 'keyframe_visibility', text='', icon='HIDE_OFF')
                channels.prop(item, 'keyframe_color', text='', icon='COLOR')
                channels.prop(item, 'keyframe_size', text='', icon='FULLSCREEN_ENTER')

        # Puppet rows
        has_morphsets = bool(morphsets.sets(context.scene))
        nothing = not self.puppet_items and not has_morphsets and not self.hetero_items
        box = layout.box() if self.puppet_items or nothing else layout

        if not self.puppet_items:
            if nothing:
                box.label(text="Nothing to keyframe", icon='INFO')
                box.label(text="Create a Morphset, puppet, DNA/RNA strand, membrane or filament first")
        else:
            # Create a subtle header with icons
            header_row = box.row(align=False)
            header_row.scale_y = 0.8
            header_row.label(text="")  # Empty space for checkbox column

            # Header label — covers both puppets and DNA/RNA strands shown below
            header_row.label(text="Item")

            # Spacer to push transform icons to the right
            header_row.separator(factor=2.0)

            # Transform type icons - Pose first (leftmost)
            header_row.label(text="", icon='ARMATURE_DATA')  # Pose icon
            header_row.label(text="", icon='CON_LOCLIKE')  # Location icon
            header_row.label(text="", icon='CON_ROTLIKE')  # Rotation icon
            header_row.label(text="", icon='CON_SIZELIKE')  # Scale icon
            header_row.label(text="", icon='COLOR')  # Color icon
            header_row.label(text="", icon='MOD_NOISE')  # Brownian icon
            header_row.label(text="", icon='BLANK1')  # Space for settings button

            box.separator(factor=0.5)

            for item in self.puppet_items:
                row = box.row(align=False)
                row.scale_y = 1.2  # Make rows slightly taller for better readability

                # Checkbox for selecting the item
                row.prop(item, "use_puppet", text="")

                # Name with kind-specific icon
                is_puppet = item.item_kind == 'PUPPET'
                is_membrane = item.item_kind == 'MEMBRANE'
                if is_puppet:
                    item_icon = 'GROUP'
                elif is_membrane:
                    item_icon = 'MOD_FLUIDSIM'
                elif item.item_kind == 'FILAMENT':
                    item_icon = 'CURVE_PATH'
                else:
                    item_icon = 'RNA'
                name_col = row.column()
                name_col.alignment = 'LEFT'
                name_row = name_col.row(align=True)
                name_row.label(text=item.puppet_name, icon=item_icon)

                # Add spacer to push transform checkboxes to the right
                row.separator(factor=2.0)

                # Transform checkboxes - enabled only when the row is selected.
                # Pose is puppet-only (DNA/membrane have no domain poses; the
                # membrane's per-hole / lattice keys are captured automatically
                # alongside the root and don't get a separate column).
                pose_row = row.row()
                pose_row.enabled = item.use_puppet and is_puppet
                pose_row.prop(item, "keyframe_pose", text="")

                loc_row = row.row()
                loc_row.enabled = item.use_puppet
                loc_row.prop(item, "keyframe_location", text="")

                rot_row = row.row()
                rot_row.enabled = item.use_puppet
                rot_row.prop(item, "keyframe_rotation", text="")

                scale_row = row.row()
                scale_row.enabled = item.use_puppet
                scale_row.prop(item, "keyframe_scale", text="")

                # Color and Brownian are puppet-only (per-domain features).
                color_row = row.row()
                color_row.enabled = item.use_puppet and is_puppet
                color_row.prop(item, "keyframe_color", text="")

                # Brownian motion is a puppet-only feature (per-domain noise
                # bake). For DNA/RNA and membranes the checkbox + settings
                # gear are hidden entirely — replaced by blank placeholders
                # so the row's column alignment with the header stays intact.
                if is_puppet:
                    brownian_row = row.row()
                    brownian_row.enabled = item.use_puppet
                    brownian_row.prop(item, "brownian_enabled", text="")

                    settings_row = row.row()
                    settings_row.enabled = item.use_puppet
                    settings_op = settings_row.operator(
                        "proteinblender.brownian_settings",
                        text="",
                        icon='PREFERENCES'
                    )
                    settings_op.puppet_id = item.puppet_id
                    settings_op.puppet_name = item.puppet_name
                    settings_op.controller_object_name = item.controller_object_name
                    settings_op.frame_number = self.frame_number
                else:
                    row.label(text="", icon='BLANK1')  # brownian column placeholder
                    row.label(text="", icon='BLANK1')  # settings column placeholder

                if is_puppet and item.use_puppet and item.keyframe_color:
                    source = self.pose_color_items.get(item.puppet_id)
                    if source and len(_key_color_items(source, context)) > 1:
                        colors = box.split(factor=0.43, align=True) if source.color_choice != 'CURRENT' else box.row()
                        colors.prop(source, "color_choice", text="", icon='COLOR')
                        if source.color_choice != 'CURRENT':
                            pose_colors.draw_timing(colors.row(align=True), source)

        layout.separator()

        # Select all/none buttons
        if self.puppet_items:
            row = layout.row(align=True)
            row.operator("proteinblender.keyframe_select_all_puppets", text="Select All")
            row.operator("proteinblender.keyframe_select_none_puppets", text="Select None")

    def cancel(self, context):
        """Esc-dismiss path: drop the live-instance handle so the next
        invoke gets a clean slot."""
        if type(self)._active_instance is self:
            type(self)._active_instance = None

    def execute(self, context):
        # Dialog is closing — drop the live-instance handle.
        if type(self)._active_instance is self:
            type(self)._active_instance = None

        scene = context.scene

        # Get selected items (puppets and/or DNA/RNA molecules)
        selected_puppets = [item for item in self.puppet_items if item.use_puppet]

        selected_morphs = [item for item in self.morph_items if item.use_morph]
        selected_groups = [item for item in self.hetero_items if item.use_group]
        if not selected_puppets and not selected_morphs and not selected_groups:
            self.report({'WARNING'}, "Nothing selected to keyframe")
            return {'CANCELLED'}

        color_poses = {}
        keyed_pose_colors = set()
        for item in selected_puppets:
            source = self.pose_color_items.get(item.puppet_id)
            if source and item.keyframe_color and source.color_choice != 'CURRENT':
                if source.color_choice == "KEYED":
                    objects = self.get_puppet_objects(context, item.puppet_id)
                    colors = pose_color_animation.keyed_colors(objects, source["saved_frame"])
                else:
                    colors = _library_colors(scene, item.puppet_id, source.color_choice)
                if not colors:
                    self.report({'WARNING'}, f"Choose a color again for '{item.puppet_name}'")
                    return {'CANCELLED'}
                color_poses[item.puppet_id] = (colors, source)

        if selected_morphs:
            try:
                rows = {}
                for item in selected_morphs:
                    morph = morphsets.find(scene, item.morph_id)
                    count = len(morphsets.records(morph)) if morph else 0
                    visible = [m.visible and item.visible for m in item.members] if item.members else [item.visible] * count
                    rows[item.morph_id] = dict(state=item.state, visible=visible)
                pending_keys = morphsets.keyframes(scene)
                pending_keys.setdefault(str(self.frame_number), {}).update(rows)
                morphsets.validate(scene, pending_keys)
            except ValueError as exc:
                self.report({'WARNING'}, str(exc))
                return {'CANCELLED'}
            if not selected_puppets and not selected_groups:
                morphsets.compile_animation(context, pending_keys)
                return {'FINISHED'}

        # Store current frame
        original_frame = scene.frame_current

        # Only change frame if necessary.
        #
        # Moving the playhead re-evaluates animation, which wipes any edit the
        # user has made but not keyed yet - so keying a *different* frame than
        # the one they are looking at used to record the pre-drag value and
        # their move vanished (reported as "keyframes don't seem to be
        # recorded", most visibly on DNA bend deformers). Carry those pending
        # edits across the frame change so we key what the user actually sees.
        if original_frame != self.frame_number:
            pending_edits = capture_unkeyed_edits(
                self._keyframe_targets_of(context, selected_puppets)
                + _hetero_datablocks(selected_groups),
                original_frame,
            )
            # A filament's numbers are its build, not a property Blender
            # would carry: the frame change plays its animation back over
            # them, so what is on screen is put back after it.
            pending_builds = {}
            for item in selected_puppets:
                if item.item_kind == 'FILAMENT':
                    held = [_filament_molecule(item.puppet_id)]
                elif item.item_kind == 'PUPPET' and item.keyframe_pose:
                    held = filament_animation.filaments_drawn_by(
                        self.get_puppet_objects(context, item.puppet_id))
                else:
                    held = []
                for molecule in held:
                    if molecule is not None:
                        pending_builds[molecule.identifier] = (
                            assembly_core.built_build_params(molecule))
            scene.frame_set(self.frame_number)
            restore_unkeyed_edits(pending_edits)
            for molecule_id, params in pending_builds.items():
                molecule = _filament_molecule(molecule_id)
                if molecule is not None and params:
                    from .assembly_operators import build_generated_symmetry
                    build_generated_symmetry(molecule, params)

        keyframed_puppets = []
        total_keyframed = 0
        
        for puppet_item in selected_puppets:
            puppet_name = puppet_item.puppet_name
            puppet_id = puppet_item.puppet_id
            
            print(f"\nProcessing puppet: {puppet_name}")
            
            # Get the Empty controller object
            controller_obj = None
            if puppet_item.controller_object_name:
                controller_obj = bpy.data.objects.get(puppet_item.controller_object_name)
                if not controller_obj:
                    print(f"  Warning: Controller object '{puppet_item.controller_object_name}' not found")
            
            # Domain objects only apply to real puppets; a MOLECULE item (DNA/RNA)
            # is keyframed on its own object transform, with no domains or poses.
            domain_objects = (self.get_puppet_objects(context, puppet_id)
                              if puppet_item.item_kind == 'PUPPET' else [])
            
            if not domain_objects and not controller_obj:
                print(f"  Warning: No objects found for puppet '{puppet_name}'")
                continue
            
            # Apply any active poses for the puppet's domains
            # This preserves domain arrangements
            for item in scene.molecule_list_items:
                if hasattr(item, 'active_pose_index') and hasattr(item, 'poses'):
                    if item.active_pose_index >= 0 and item.active_pose_index < len(item.poses):
                        active_pose = item.poses[item.active_pose_index]
                        
                        # Apply pose transforms to matching domains
                        for transform in active_pose.domain_transforms:
                            for domain_obj in domain_objects:
                                if domain_obj.name == transform.domain_id or \
                                   domain_obj.name.endswith(f"_{transform.domain_id}"):
                                    print(f"  Applying pose transform to {domain_obj.name}")
                                    domain_obj.location = transform.location
                                    # Use quaternion mode for proper keyframe interpolation
                                    ensure_quaternion_mode(domain_obj)
                                    domain_obj.rotation_quaternion = transform.rotation.to_quaternion()
                                    domain_obj.scale = transform.scale
            
            # Keyframe the Empty controller based on checkboxes
            # Only process if puppet is selected
            if controller_obj and puppet_item.use_puppet:
                keyframed_properties = []

                # Location
                if puppet_item.keyframe_location:
                    keyframe_transforms(controller_obj, self.frame_number, location=True, rotation=False, scale=False)
                    keyframed_properties.append("location")
                    print(f"  ✓ Keyframed controller location at frame {self.frame_number}")
                else:
                    delete_transform_keyframes(controller_obj, self.frame_number, location=True, rotation=False, scale=False)
                    print(f"  ✗ Removed controller location keyframe at frame {self.frame_number}")

                # Rotation
                if puppet_item.keyframe_rotation:
                    keyframe_transforms(controller_obj, self.frame_number, location=False, rotation=True, scale=False)
                    keyframed_properties.append("rotation")
                    print(f"  ✓ Keyframed controller rotation at frame {self.frame_number}")
                else:
                    delete_transform_keyframes(controller_obj, self.frame_number, location=False, rotation=True, scale=False)
                    print(f"  ✗ Removed controller rotation keyframe at frame {self.frame_number}")

                # Scale
                if puppet_item.keyframe_scale:
                    keyframe_transforms(controller_obj, self.frame_number, location=False, rotation=False, scale=True)
                    keyframed_properties.append("scale")
                    print(f"  ✓ Keyframed controller scale at frame {self.frame_number}")
                else:
                    delete_transform_keyframes(controller_obj, self.frame_number, location=False, rotation=False, scale=True)
                    print(f"  ✗ Removed controller scale keyframe at frame {self.frame_number}")

                if keyframed_properties:
                    print(f"  Controller: Keyframed {', '.join(keyframed_properties)}")
                    total_keyframed += 1

            # Membrane: capture every hole controller + every lattice point's
            # ``co_deform``. Hole transforms shape the carving (position +
            # scale), and lattice deformation lives on the lattice DATA, not
            # the lattice object — see :func:`keyframe_lattice_deformation`.
            # All of this is grouped under the single membrane row so one tick
            # captures the whole bilayer.
            if (puppet_item.item_kind == 'MEMBRANE' and puppet_item.use_puppet
                    and controller_obj):
                from ..membrane_builder.holes import settle as settle_hole
                holes = get_membrane_holes(controller_obj)
                for hole in holes:
                    # Keyed where it is shown, not where the mouse let go.
                    settle_hole(hole)
                    keyframe_transforms(hole, self.frame_number)
                n_lattice = keyframe_lattice_deformation(
                    controller_obj, self.frame_number)
                if holes:
                    print(f"  ✓ Keyframed {len(holes)} membrane hole(s)"
                          f" at frame {self.frame_number}")
                    total_keyframed += 1
                if n_lattice:
                    print(f"  ✓ Keyframed {n_lattice} lattice point(s)"
                          f" at frame {self.frame_number}")
                    total_keyframed += 1

            # DNA/RNA: also capture the bend rig automatically. The bend is
            # driven by separate control-node empties, not the molecule's own
            # transform, so without this the strand's SHAPE would not animate
            # between keyframes — only its position would. Captured in the same
            # "Create Keyframe" action, so the user never leaves the panel.
            if (puppet_item.item_kind == 'MOLECULE' and puppet_item.use_puppet
                    and controller_obj):
                bend_objs = get_dna_bend_objects(controller_obj)
                for bend_obj in bend_objs:
                    # Full transform (location + rotation + scale) so a twisted
                    # bend — a rotated/scaled control node — is captured too, not
                    # just node positions.
                    keyframe_transforms(bend_obj, self.frame_number)
                if bend_objs:
                    print(f"  ✓ Keyframed {len(bend_objs)} DNA bend object(s) at frame {self.frame_number}")
                    total_keyframed += 1

            # Filament: its bend, and the numbers it is built from. Each
            # number is keyed at the value it was built with, so the copies
            # play back from them (core.filament_animation).
            if (puppet_item.item_kind == 'FILAMENT' and puppet_item.use_puppet
                    and controller_obj):
                for bend_obj in get_filament_bend_objects(controller_obj):
                    keyframe_transforms(bend_obj, self.frame_number)
                molecule = _filament_molecule(puppet_item.puppet_id)
                if molecule is not None and filament_animation.keyframe_parameters(
                        molecule, self.frame_number):
                    print(f"  ✓ Keyframed {puppet_name}'s build at frame {self.frame_number}")
                    total_keyframed += 1

            # A puppet that holds a filament keys the filament's shape with its
            # pose: the bend and the numbers are not chain transforms, so
            # keying the chains alone left a posed filament unanimated.
            # Unticking Pose leaves them alone; the filament's own row owns
            # deleting them.
            if puppet_item.item_kind == 'PUPPET' and puppet_item.keyframe_pose:
                for molecule in filament_animation.filaments_drawn_by(domain_objects):
                    for bend_obj in filament_animation.bend_objects(molecule):
                        keyframe_transforms(bend_obj, self.frame_number)
                    if filament_animation.keyframe_parameters(molecule, self.frame_number):
                        total_keyframed += 1

            # A puppet that holds a DNA/RNA builder strand keys its bend rig
            # with its pose too, so bent DNA/RNA poses animate cleanly.
            if puppet_item.item_kind == 'PUPPET' and puppet_item.keyframe_pose:
                for domain_obj in domain_objects:
                    if domain_obj is not None and domain_obj.get("pb_is_nucleic_acid", False):
                        bend_objs = get_dna_bend_objects(domain_obj)
                        for bend_obj in bend_objs:
                            keyframe_transforms(bend_obj, self.frame_number)
                        if bend_objs:
                            total_keyframed += 1

            if puppet_id in color_poses:
                colors, source = color_poses[puppet_id]
                pose_color_animation.key_colors(context, colors, self.frame_number, source)
                keyed_pose_colors.update(obj.name for obj in colors)

            # Keyframe domain relative transforms (local space) based on pose checkbox
            for domain_obj in domain_objects:
                if puppet_item.keyframe_pose:
                    # Keyframe local transforms when pose checkbox is checked
                    keyframe_transforms(domain_obj, self.frame_number)
                    print(f"  ✓ Keyframed domain '{domain_obj.name}' pose (local transforms)")
                else:
                    # Remove existing keyframes if pose checkbox is unchecked
                    delete_transform_keyframes(domain_obj, self.frame_number)
                    print(f"  ✗ Removed domain '{domain_obj.name}' pose keyframes")
                
                # Keyframe color if requested (skip DNA/RNA builder strands, whose
                # per-base colors live in vertex attributes, not a uniform color node).
                if puppet_id in color_poses or domain_obj.get("pb_is_nucleic_acid", False):
                    pass
                elif puppet_item.keyframe_color:
                    # Keyframe the actual geometry node color inputs
                    if not keyframe_color_properties(domain_obj, self.frame_number):
                        # Try to apply color if it failed (meaning node probably didn't exist)
                        try:
                            from ..core.visual_style import get_object_color, apply_color_to_object
                            color = get_object_color(domain_obj)
                            if color:
                                apply_color_to_object(domain_obj, color)
                                keyframe_color_properties(domain_obj, self.frame_number)
                        except ImportError:
                            pass
                else:
                    # Remove color keyframes if checkbox is unchecked
                    remove_color_keyframes(domain_obj, self.frame_number)
                
                total_keyframed += 1
            
            keyframed_puppets.append(puppet_name)

        # Save keyframe metadata for all processed puppets
        for puppet_item in self.puppet_items:
            controller_obj = bpy.data.objects.get(puppet_item.controller_object_name)
            if controller_obj:
                save_keyframe_metadata(controller_obj, self.frame_number, puppet_item,
                                       self.pose_color_items.get(puppet_item.puppet_id))
                print(f"💾 Saved keyframe metadata for '{puppet_item.puppet_name}' at frame {self.frame_number}")

                # Handle Brownian motion settings
                # The system bakes JITTER keyframes at even intervals
                if puppet_item.brownian_enabled:
                    # Ensure quaternion mode before Brownian motion
                    ensure_quaternion_mode(controller_obj)

                    # Find previous keyframe for start frame
                    prev_frame = find_previous_keyframe(controller_obj, self.frame_number)
                    if prev_frame is not None:
                        # Get existing Brownian settings or use defaults
                        brownian_metadata = get_brownian_metadata(controller_obj)
                        frame_key = str(self.frame_number)

                        if frame_key in brownian_metadata:
                            # Preserve existing settings, just ensure enabled and update start_frame
                            settings = brownian_metadata[frame_key].copy()
                            settings['enabled'] = True
                            settings['start_frame'] = prev_frame
                        else:
                            # Create default settings (user should open settings popup to customize)
                            settings = {
                                'enabled': True,
                                'jitter_interval': 3,
                                'jitter_max_distance': 1.0,
                                'jitter_max_rotation': 30.0,
                                'use_random_seed': True,
                                'seed': None,
                                'start_frame': prev_frame,
                                'puppet_id': puppet_item.puppet_id,
                                'use_physical_params': False,
                                'molecular_weight': 50.0,
                                'temperature': 300.0,
                                'viscosity_factor': 1.0,
                            }
                        # save_brownian_metadata bakes JITTER keyframes at even intervals
                        save_brownian_metadata(controller_obj, self.frame_number, settings)
                        print(f"  Brownian motion enabled for frames {prev_frame}-{self.frame_number}")
                        print(f"     (JITTER keyframes baked)")
                    else:
                        print(f"  Cannot enable Brownian motion: no previous keyframe found")
                else:
                    # Disable Brownian motion for this frame
                    # This removes the baked JITTER keyframes for the segment
                    brownian_metadata = get_brownian_metadata(controller_obj)
                    frame_key = str(self.frame_number)
                    if frame_key in brownian_metadata:
                        # Create disabled settings to remove baked keyframes
                        settings = brownian_metadata[frame_key].copy()
                        settings['enabled'] = False
                        # save_brownian_metadata handles clearing JITTER keyframes when disabled
                        save_brownian_metadata(controller_obj, self.frame_number, settings)
                        print(f"  Brownian motion disabled for frame {self.frame_number}")

        # Ligands / Ions / Water: each channel keyed, or cleared when unticked.
        if selected_groups:
            from ..core import hetero_groups
            done = set()
            for item in selected_groups:
                # A protein's ligands together come before each of them, so
                # that row speaks for them.
                objects = [o for o in _hetero_row_objects(item) if o.name not in done]
                keyed = 0
                for obj in objects:
                    done.add(obj.name)
                    # A ligand may also be a member of a keyed puppet.
                    # Its explicit pose choice owns the color for this frame.
                    group_color = obj.name not in keyed_pose_colors
                    hetero_groups.delete_keyframes(
                        obj, self.frame_number,
                        visibility=not item.keyframe_visibility,
                        color=group_color and not item.keyframe_color,
                        size=not item.keyframe_size)
                    keyed += bool(hetero_groups.keyframe(
                        obj, self.frame_number,
                        visibility=item.keyframe_visibility,
                        color=group_color and item.keyframe_color,
                        size=item.keyframe_size))
                if keyed:
                    keyframed_puppets.append(item.name)
                    total_keyframed += keyed

        # Restore original frame
        if original_frame != self.frame_number:
            scene.frame_set(original_frame)

        if selected_morphs:
            morphsets.compile_animation(context, pending_keys)

        if keyframed_puppets:
            puppet_names = ", ".join(keyframed_puppets)
            self.report({'INFO'}, f"Keyframed {total_keyframed} objects from puppets: {puppet_names} at frame {self.frame_number}")
        else:
            self.report({'WARNING'}, "No objects were keyframed")

        return {'FINISHED'}


def _hetero_row_objects(item):
    """The objects one of the dialog's ligand, ion or water rows keys: every
    ligand of a protein for the row that keys them together."""
    from ..core import hetero_groups
    if item.object_name:
        obj = bpy.data.objects.get(item.object_name)
        return [obj] if obj is not None else []
    if item.item_id.endswith(_LIGANDS_ID):
        wrapper = ProteinBlenderScene.get_instance().molecules.get(
            item.item_id[:-len(_LIGANDS_ID)])
        return (hetero_groups.group_objects(wrapper).get(hetero_groups.LIGAND, [])
                if wrapper is not None else [])
    return hetero_groups.row_objects(next((row for row in bpy.context.scene.outliner_items
                                           if row.item_id == item.item_id), None))


def _hetero_datablocks(rows):
    """The objects and node trees a group key is written to."""
    found = []
    for obj in (obj for item in rows for obj in _hetero_row_objects(item)):
        found.append(obj)
        mod = obj.modifiers.get("DomainNodes")
        if mod is not None and mod.node_group is not None:
            found.append(mod.node_group)
    return found


def _set_create_keyframe_selection(context, target_value: bool) -> bool:
    """Toggle use_puppet on every row of the active Create Keyframe dialog.

    Modal invoke_props_dialog operators are absent from wm.operators until
    they finish, so we read the live instance from the class-level slot
    set by PROTEINBLENDER_OT_create_keyframe.invoke. Returns True if a
    dialog was found and mutated.
    """
    op = PROTEINBLENDER_OT_create_keyframe._active_instance
    if op is None:
        return False
    for item in op.puppet_items:
        item.use_puppet = target_value
    if context.area:
        context.area.tag_redraw()
    return True


class PROTEINBLENDER_OT_keyframe_select_all_puppets(Operator):
    """Tick the leftmost checkbox on every row in the Create Keyframe dialog"""
    bl_idname = "proteinblender.keyframe_select_all_puppets"
    bl_label = "Select All"

    def execute(self, context):
        if not _set_create_keyframe_selection(context, True):
            self.report({'WARNING'}, "No active Create Keyframe dialog.")
            return {'CANCELLED'}
        return {'FINISHED'}


class PROTEINBLENDER_OT_keyframe_select_none_puppets(Operator):
    """Untick the leftmost checkbox on every row in the Create Keyframe dialog"""
    bl_idname = "proteinblender.keyframe_select_none_puppets"
    bl_label = "Select None"

    def execute(self, context):
        if not _set_create_keyframe_selection(context, False):
            self.report({'WARNING'}, "No active Create Keyframe dialog.")
            return {'CANCELLED'}
        return {'FINISHED'}


# Keep old operators for backwards compatibility but deprecated
