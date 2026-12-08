"""Puppet components and parenting, shared by create and edit dialogs."""
import bpy
from mathutils import Matrix


def is_component(item):
    if item.reference_target_id or '_ref_' in item.item_id:
        return False
    if item.item_type == 'HETERO':
        # One ligand, or a protein's ions or water.
        return bool(item.object_name)
    # A Morphset owns its source chains and generated geometry as one unit;
    # a DNA/RNA Builder strand has no chain domains and moves as one unit.
    return item.item_type in {'CHAIN', 'DOMAIN', 'MORPHSET', 'DNA_RNA'}


def component_objects(item):
    if item.item_type in {'MORPHSET', 'HETERO'}:
        obj = bpy.data.objects.get(item.object_name)
        return [obj] if obj else []
    from .outliner_targets import resolve_target
    return resolve_target(item.item_id)[1]


def components(scene):
    return [item for item in scene.outliner_items if is_component(item)]


def validate_members(scene, ids, puppet_id=''):
    """Resolve and validate the entire edit before mutating the scene."""
    by_id = {item.item_id: item for item in components(scene)}
    rows = []
    for uid in dict.fromkeys(ids):
        item = by_id.get(uid)
        if item is None:
            raise ValueError('Choose chains, domains, DNA/RNA, ligands, ions, water or whole '
                             'Morphsets as puppet members.')
        objects = component_objects(item)
        if not objects:
            raise ValueError(f'{item.name}: no objects available.')
        if item.item_type != 'MORPHSET' and any(o.get('pb_morphset_owner') for o in objects):
            raise ValueError(f'{item.name} contains Morphset members. Choose the whole Morphset '
                             'or the remaining individual domains.')
        for puppet in scene.outliner_items:
            if puppet.item_type != 'PUPPET' or puppet.item_id in {puppet_id, 'puppets_separator'}:
                continue
            if (uid in puppet.puppet_memberships.split(',') or
                    any(o.parent and o.parent.name == puppet.controller_object_name for o in objects)):
                raise ValueError(f'{item.name} is already in puppet "{puppet.name}".')
        rows.append(item)
    return rows


#: On a puppet's controller Empty: the puppet's id.
CONTROLLER_PROP = "pb_puppet_controller"


def is_group_object(obj):
    """A ligand, or a protein's ions or water: hetero_groups parents these."""
    from .hetero_groups import kind_of
    return kind_of(obj) is not None


def controllers(scene=None):
    """{controller object name: the item ids of its puppet's members}, for the
    puppets whose controller is in the scene."""
    scene = scene or bpy.context.scene
    found = {}
    for row in getattr(scene, 'outliner_items', ()):
        if row.item_type != 'PUPPET' or row.item_id == 'puppets_separator':
            continue
        controller = bpy.data.objects.get(row.controller_object_name)
        if controller is not None and controller.users_collection:
            found[controller.name] = set(filter(None, row.puppet_memberships.split(',')))
    return found


def settle(scene=None):
    """Put every ligand, ions and water object where the puppets now say: see
    hetero_groups.follow_chains. After a puppet is made, changed or deleted."""
    from ..utils.scene_manager import ProteinBlenderScene, _is_molecule_valid
    from .hetero_groups import follow_chains
    scene = scene or bpy.context.scene
    # A controller made before puppets held ligands has no tag, and a ligand on
    # an untagged controller is not found as its protein's.
    for row in scene.outliner_items:
        controller = (bpy.data.objects.get(row.controller_object_name)
                      if row.item_type == 'PUPPET' and row.controller_object_name else None)
        if controller is not None and CONTROLLER_PROP not in controller:
            controller[CONTROLLER_PROP] = row.item_id
    for wrapper in list(ProteinBlenderScene.get_instance().molecules.values()):
        if _is_molecule_valid(wrapper):
            follow_chains(wrapper)


def release(obj):
    """Out of a puppet being deleted: a ligand, ions or water goes to its
    protein, for :func:`settle` to place; anything else as :func:`detach`."""
    if is_group_object(obj):
        from .hetero_groups import attach as hold, protein_of
        protein = protein_of(obj)
        if protein is not None:
            hold(obj, protein)
            return
    detach(obj)


def attach(obj, controller):
    from .model_morphsets import world_matrix
    world = world_matrix(obj)
    basis = obj.matrix_basis.copy()
    if obj.get('pb_morphset') and obj.parent != controller:
        if obj.parent:
            obj['pb_puppet_previous_parent'] = obj.parent
        obj['pb_puppet_previous_inverse'] = [v for r in obj.matrix_parent_inverse for v in r]
    obj.parent = controller
    if obj.get('pb_morphset'):
        # Keep pose F-curves in their existing local coordinates. Put the
        # change of parent in the parent inverse, not the animated channels.
        obj.matrix_parent_inverse = world_matrix(controller).inverted() @ world @ basis.inverted()
        obj.matrix_basis = basis
    else:
        obj.matrix_parent_inverse = world_matrix(controller).inverted()
        obj.matrix_world = world


def detach(obj):
    from .model_morphsets import world_matrix
    world = world_matrix(obj)
    basis = obj.matrix_basis.copy()
    obj.parent = obj.get('pb_puppet_previous_parent') if obj.get('pb_morphset') else None
    inverse = obj.get('pb_puppet_previous_inverse')
    obj.matrix_parent_inverse = (Matrix([inverse[i:i + 4] for i in range(0, 16, 4)])
                                 if inverse is not None else Matrix.Identity(4))
    if obj.get('pb_morphset') and obj.parent:
        obj.matrix_parent_inverse = world_matrix(obj.parent).inverted() @ world @ basis.inverted()
        obj.matrix_basis = basis
    else:
        obj.matrix_world = world
    for key in ('pb_puppet_previous_parent', 'pb_puppet_previous_inverse'):
        if key in obj:
            del obj[key]


def set_members(scene, puppet, rows):
    controller = bpy.data.objects.get(puppet.controller_object_name)
    objects = {o for row in rows for o in component_objects(row) if not is_group_object(o)}
    for child in list(controller.children):
        if child not in objects and not is_group_object(child):
            detach(child)
    for obj in objects:
        if obj.parent != controller:
            attach(obj, controller)
    puppet.puppet_memberships = ','.join(row.item_id for row in rows)
    settle(scene)
    bpy.context.view_layer.update()
