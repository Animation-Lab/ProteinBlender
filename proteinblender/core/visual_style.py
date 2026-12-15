"""Reading and writing a molecular object's color and representation.

Every color and style ProteinBlender applies lands on a geometry-nodes tree:
the color on a "Custom Combine Color" node feeding Set Color, the style by
swapping MolecularNodes' Style group node. This module owns that plumbing, and
the per-item Visual Set-up dialogs, the pose library, the frame-change color
handler and the domain-layout code all go through it.

It used to be ``panels/visual_setup_panel.py``, home of the selection-driven
Visual Set-up panel. That panel is gone - color, style, force field and pivot
are now edited per item, from the pencil button on the item's own outliner row -
but nothing about the geometry-nodes plumbing changed, so it moved here whole.

``Scene.visual_setup_color`` / ``Scene.visual_setup_style`` survive it as the
selection-scoped *scripted* path: no UI writes them any more, and the live
render lane drives them as its independent control when checking that a color
change actually reaches pixels.
"""

import bpy
from ..utils.scene_manager import ProteinBlenderScene
from ..utils.chain_utils import get_chain_objects, get_chain_domains


# Standalone color application functions (for live updates)
def apply_protein_color_direct(scene_manager, protein_item, color):
    """Apply color to protein and all its domains"""
    molecule = scene_manager.molecules.get(protein_item.item_id)
    if not molecule:
        return
    
    # Apply to main protein object if it exists
    if molecule.object:
        apply_color_to_object(molecule.object, color)
    
    # Apply to all domains
    for domain in molecule.domains.values():
        if domain.object:
            apply_color_to_object(domain.object, color)


def apply_chain_color_direct(scene_manager, chain_item, color):
    """Apply color to every object belonging to a chain (live update path)"""
    parent_molecule = scene_manager.molecules.get(chain_item.parent_id)
    for obj in get_chain_objects(parent_molecule, chain_item):
        apply_color_to_object(obj, color)


def apply_domain_color_direct(scene_manager, domain_item, color):
    """Apply color to a single domain"""
    # For domains, we should use the molecule's update_domain_color method
    # which properly handles Color Common node uniqueness

    # Find the parent molecule - domains always have a parent
    if domain_item.parent_id:
        # Parent could be a chain - get the chain's parent (molecule)
        parent_chain = None
        for item in bpy.context.scene.outliner_items:
            if item.item_id == domain_item.parent_id:
                parent_chain = item
                break

        if parent_chain and parent_chain.parent_id:
            molecule = scene_manager.molecules.get(parent_chain.parent_id)
            if molecule:
                # Find the domain ID - need to match by object name or properties
                for domain_id, domain in molecule.domains.items():
                    if (hasattr(domain, 'object') and domain.object and
                        domain.object.name == domain_item.object_name):
                        # Use the molecule's update method which handles node uniqueness
                        molecule.update_domain_color(domain_id, color)
                        return

    # Fallback to direct object color application if molecule method not available
    if domain_item.object_name:
        obj = bpy.data.objects.get(domain_item.object_name)
        if obj:
            apply_color_to_object(obj, color)


def get_or_create_transparent_material(obj_name=None):
    """Get or create a single transparent material for animation purposes"""
    # Use a single material name that can be animated
    # If obj_name is provided, create a unique material per object for independent animation
    if obj_name:
        mat_name = f"MN_Transparent_{obj_name}"
    else:
        mat_name = "MN_Transparent_Animated"

    # Check if material already exists
    mat = bpy.data.materials.get(mat_name)
    if mat:
        # Material exists, just return it (alpha will be set separately)
        return mat

    # Create new material
    mat = bpy.data.materials.new(name=mat_name)

    # Set up transparency for EEVEE - use BLEND mode for smooth alpha animation
    mat.blend_method = 'BLEND'
    mat.use_backface_culling = False
    mat.show_transparent_back = True

    # A new material already carries a node tree (Blender 5.0 made nodes
    # always-on and deprecated Material.use_nodes, expected gone in 6.0).
    node_tree = mat.node_tree

    # Clear default nodes
    node_tree.nodes.clear()

    # Create Principled BSDF
    principled_node = node_tree.nodes.new('ShaderNodeBsdfPrincipled')
    principled_node.location = (0, 0)

    # Create material output
    output_node = node_tree.nodes.new('ShaderNodeOutputMaterial')
    output_node.location = (300, 0)

    # Connect principled to output
    node_tree.links.new(principled_node.outputs['BSDF'], output_node.inputs['Surface'])

    # Set default alpha value to 1.0 (fully opaque)
    # This will be modified when applying transparency
    principled_node.inputs['Alpha'].default_value = 1.0
    
    # Set base color to white (will be tinted by geometry node colors)
    principled_node.inputs['Base Color'].default_value = (1, 1, 1, 1)
    
    # Add attribute node to get color from geometry
    attr_node = node_tree.nodes.new('ShaderNodeAttribute')
    attr_node.location = (-300, 0)
    attr_node.attribute_name = "Color"  # MolecularNodes stores colors in Color attribute
    
    # Connect attribute color to base color
    node_tree.links.new(attr_node.outputs['Color'], principled_node.inputs['Base Color'])
    
    return mat


def apply_material_transparency_to_style_node(obj, alpha_value):
    """Apply transparent material to the Style node in geometry nodes and set alpha value"""
    # Find the geometry nodes modifier
    mod = None
    for modifier in obj.modifiers:
        if modifier.type == 'NODES' and ('MolecularNodes' in modifier.name or 'DomainNodes' in modifier.name):
            mod = modifier
            break

    if not mod or not mod.node_group:
        return False

    node_tree = mod.node_group

    # Find the Style node (could be Style Surface, Style Ribbon, etc.)
    style_node = None
    for node in node_tree.nodes:
        if node.type == 'GROUP' and node.node_tree and 'Style' in node.node_tree.name:
            style_node = node
            break

    if not style_node:
        return False

    # Check if the Style node has a Material input
    material_input = style_node.inputs.get("Material")
    if not material_input:
        return False

    # Check if we already have a material assigned
    current_mat = material_input.default_value

    # Check if material needs to be created or duplicated
    mat = None

    if not current_mat or "Alpha_" in current_mat.name:
        # No material or legacy material - create a new one
        mat = get_or_create_transparent_material(obj.name)
        material_input.default_value = mat
    else:
        # We have a material - check if it's shared with other objects
        mat = current_mat

        # Check if this material is being used by multiple objects
        # If it is, we need to duplicate it to allow independent alpha control
        if mat.users > 1:
            # Material is shared - create a unique copy for this object
            mat = mat.copy()
            mat.name = f"MN_Transparent_{obj.name}"
            # Assign the duplicated material
            material_input.default_value = mat

    # Now update the alpha value in the material's Principled BSDF node
    if mat and mat.node_tree:
        for node in mat.node_tree.nodes:
            if node.type == 'BSDF_PRINCIPLED':
                # Update the alpha value - this is what will be keyframed
                node.inputs['Alpha'].default_value = alpha_value
                from .illustration import sync_alpha
                sync_alpha(mat, alpha_value)

                # Update blend method based on alpha for better viewport display
                if alpha_value >= 0.98:
                    mat.blend_method = 'OPAQUE'
                elif alpha_value < 0.1:
                    mat.blend_method = 'BLEND'
                else:
                    mat.blend_method = 'BLEND'  # Keep BLEND for smooth animation
                break

    return True


#: The MolecularNodes node group that draws each style.
STYLE_TREES = {
    'spheres': 'Style Spheres',
    'cartoon': 'Style Cartoon',
    'surface': 'Style Surface',
    'ribbon': 'Style Ribbon',
    'sticks': 'Style Sticks',
    'ball_and_stick': 'Style Ball and Stick',
}


def style_tree(style):
    """The node group that draws ``style``, appended from MolecularNodes if
    this file has none yet.

    The append goes through ``bpy.ops.wm.append``, which deselects every
    object; the selection is put back as it was. The Cytoskeleton Subunits
    panel follows a selected filament, and went away from under the mouse
    the first time a subunit was given a style new to the file.
    """
    from ..utils.molecularnodes.blender import nodes
    name = STYLE_TREES[style]
    tree = bpy.data.node_groups.get(name)
    if tree is not None:
        return tree
    view_layer = bpy.context.view_layer
    chosen = [obj.name for obj in view_layer.objects if obj.select_get()]
    active = view_layer.objects.active.name if view_layer.objects.active else None
    try:
        return nodes.append(name)
    finally:
        for obj_name in chosen:
            obj = view_layer.objects.get(obj_name)
            if obj is not None:
                obj.select_set(True)
        if active is not None and view_layer.objects.get(active) is not None:
            view_layer.objects.active = view_layer.objects[active]


def find_style_node(obj):
    """Find the representation, regardless of preceding motion modifiers."""
    if not obj:
        return None
    modifiers = [m for m in obj.modifiers if m.type == 'NODES' and m.node_group]
    modifiers.sort(key=lambda m: m.name not in {'DomainNodes', 'MolecularNodes'})
    for modifier in modifiers:
        for node in modifier.node_group.nodes:
            if node.type == 'GROUP' and node.node_tree and 'Style ' in node.node_tree.name:
                return node
    return None


def get_object_style(obj):
    """Get the current style from an object's geometry nodes."""
    node = find_style_node(obj)
    if node:
        for name, key in {
                'Style Spheres': 'spheres', 'Style Cartoon': 'cartoon',
                'Style Surface': 'surface', 'Style Ribbon': 'ribbon',
                'Style Sticks': 'sticks', 'Style Ball and Stick': 'ball_and_stick'}.items():
            if name in node.node_tree.name:
                return key
    return None


# An optional animated layer over the domain's RGB controls keeps the
# original element colors visible until the first pose color change.
POSE_ELEMENTS = "PB Pose Elements"


def color_sockets(obj):
    """The sockets holding a domain's color, on whichever node drives it.

    Two node layouts reach "Set Color", and they store the color differently.
    Import wires it from a per-domain copy of the "Color Common" group, which
    holds an RGBA "Carbon" socket. The Visual Set-up color picker instead
    relinks it to a "Custom Combine Color" node holding three float channels.
    Both are handled, so a domain the user has already recolored still
    highlights - and, more importantly, still gets its color back afterwards.

    Links are compared with ``==``: Blender hands back a fresh wrapper on every
    access, so ``is`` would never match.
    """
    tree = next((m.node_group for m in obj.modifiers
                 if m.type == 'NODES' and m.node_group), None)
    if tree is None:
        return None

    set_color = tree.nodes.get("Set Color")
    if set_color is None:
        return None
    color_input = next((s for s in set_color.inputs if "Color" in s.name), None)
    if color_input is None:
        return None
    driver = next((link.from_node for link in tree.links
                   if link.to_socket == color_input), None)
    if driver is None:
        return None

    if driver.name == POSE_ELEMENTS:
        driver = tree.nodes["Custom Combine Color"]
    if driver.name == "Custom Combine Color":
        return [driver.inputs[channel]
                for channel in ("Red", "Green", "Blue")
                if channel in driver.inputs]
    # Prefix match: a range update rebuilds the selection nodes and the
    # re-added color node comes back name-collided as "Color Common.001".
    if driver.name.startswith("Color Common"):
        # Import gives every domain its own copy of this group. Should one ever
        # be shared, highlighting through it would recolor the domain's
        # neighbours too, so leave that domain uncolored rather than repaint
        # the wrong thing.
        if driver.node_tree is None or driver.node_tree.users > 1:
            return None
        carbon = driver.inputs.get("Carbon")
        return [carbon] if carbon is not None else None
    return None


def drawn_color(obj):
    """The RGBA a domain object is drawn in, or None if nothing drives it.

    Read from whichever node feeds its Set Color, so it is right whether the
    color came from the outliner swatch or the Visual Set-up picker.
    """
    sockets = color_sockets(obj)
    if not sockets:
        return None
    if len(sockets) == 1:
        return list(sockets[0].default_value)
    return [s.default_value for s in sockets] + [1.0]


def get_object_color(obj):
    """Get the current color from an object's geometry nodes"""
    # Default color if nothing found
    default_color = (0.8, 0.1, 0.8, 1.0)  # Purple/salmon default
    
    if not obj:
        return default_color

    # Find the geometry nodes modifier
    mod = None
    for modifier in obj.modifiers:
        if modifier.type == 'NODES' and ('MolecularNodes' in modifier.name or 'DomainNodes' in modifier.name):
            mod = modifier
            break

    if not mod or not mod.node_group:
        # Try any nodes modifier
        for modifier in obj.modifiers:
            if modifier.type == 'NODES':
                mod = modifier
                break
        if not mod or not mod.node_group:
            return default_color
    
    node_tree = mod.node_group
    
    # Look for Custom Combine Color node first (this is what we create)
    for node in node_tree.nodes:
        if node.name == "Custom Combine Color" and node.type == 'COMBINE_COLOR':
            # Read the RGB values
            r = node.inputs['Red'].default_value
            g = node.inputs['Green'].default_value
            b = node.inputs['Blue'].default_value
            
            # Get alpha from the Style node's material if possible
            alpha = 1.0
            style_node = None
            for n in node_tree.nodes:
                if n.type == 'GROUP' and n.node_tree and 'Style' in n.node_tree.name:
                    style_node = n
                    break
            
            if style_node:
                material_input = style_node.inputs.get("Material")
                if material_input and material_input.default_value:
                    mat = material_input.default_value
                    if mat.node_tree:
                        for mat_node in mat.node_tree.nodes:
                            if mat_node.type == 'BSDF_PRINCIPLED':
                                alpha = mat_node.inputs['Alpha'].default_value
                                break
            
            return (r, g, b, alpha)
    
    # If no Custom Combine Color, look for Color Common node
    for node in node_tree.nodes:
        if node.type == 'GROUP' and node.node_tree and 'Color Common' in node.node_tree.name:
            # Try to get the Carbon color (commonly used for coloring)
            if 'Carbon' in node.inputs:
                color_value = node.inputs['Carbon'].default_value
                if len(color_value) >= 3:
                    return (color_value[0], color_value[1], color_value[2], 1.0)
            # Also check for a general Color input
            if 'Color' in node.inputs:
                color_value = node.inputs['Color'].default_value
                if len(color_value) >= 3:
                    return (color_value[0], color_value[1], color_value[2], 1.0)
    
    return default_color


def apply_color_to_object(obj, color, *, sync_morphsets=True, select=True):
    """Apply color to a molecular object through its geometry nodes and set material transparency"""
    # Apply transparency to the Style node's Material input
    if len(color) >= 4:
        apply_material_transparency_to_style_node(obj, color[3])

    # Find the geometry nodes modifier - could be MolecularNodes (for proteins) or DomainNodes (for domains)
    mod = None
    for modifier in obj.modifiers:
        if modifier.type == 'NODES' and (modifier.name == "MolecularNodes" or modifier.name == "DomainNodes"):
            mod = modifier
            break

    if not mod or not mod.node_group:
        # Try to find any nodes modifier if exact name doesn't match
        for modifier in obj.modifiers:
            if modifier.type == 'NODES':
                mod = modifier
                break
        if not mod or not mod.node_group:
            return
    
    node_tree = mod.node_group

    set_color_node = None
    
    for node in node_tree.nodes:
        # Look for Set Color node (it's a group node)
        if node.type == 'GROUP' and node.node_tree and 'Set Color' in node.node_tree.name:
            set_color_node = node
    
    if not set_color_node:
        return
    
    # Find what's currently connected to Set Color's Atoms input
    atoms_input = None
    current_atoms_connection = None
    for input_socket in set_color_node.inputs:
        if input_socket.name in ['Atoms', 'Geometry']:  # Could be named either
            atoms_input = input_socket
            # Find what's connected to it
            for link in node_tree.links:
                if link.to_socket == atoms_input:
                    current_atoms_connection = link.from_socket
                    break
            break
    
    # Remove any old Custom Color RGB nodes
    nodes_to_remove = []
    for node in node_tree.nodes:
        if node.name == "Custom Color RGB":
            nodes_to_remove.append(node)
    for node in nodes_to_remove:
        node_tree.nodes.remove(node)
    
    # Create a Combine Color node to ensure proper color format
    combine_color_node = None
    for node in node_tree.nodes:
        if node.name == "Custom Combine Color":
            combine_color_node = node
            break
    
    if not combine_color_node:
        # Create new Combine Color node
        combine_color_node = node_tree.nodes.new('FunctionNodeCombineColor')
        combine_color_node.location = (set_color_node.location[0] - 200, set_color_node.location[1])
        combine_color_node.name = "Custom Combine Color"
        combine_color_node.mode = 'RGB'
    
    # Set the color values
    combine_color_node.inputs["Red"].default_value = color[0]
    combine_color_node.inputs["Green"].default_value = color[1]
    combine_color_node.inputs["Blue"].default_value = color[2]
    
    # Find the Color input on the Set Color node
    color_input = None
    for input_socket in set_color_node.inputs:
        if 'Color' in input_socket.name:
            color_input = input_socket
            break
    
    if color_input:
        # Remove existing connections to the color input
        links_to_remove = []
        for link in node_tree.links:
            if link.to_socket == color_input:
                links_to_remove.append(link)
        
        for link in links_to_remove:
            node_tree.links.remove(link)
        
        # A hand-picked color overrides the element layer at this frame.
        elements = node_tree.nodes.get(POSE_ELEMENTS)
        if elements:
            elements.inputs[0].default_value = 0
            node_tree.links.new(elements.outputs[2], color_input)
        else:
            node_tree.links.new(combine_color_node.outputs["Color"], color_input)
    
    # Ensure atoms/geometry is still connected
    if atoms_input and current_atoms_connection:
        # Check if connection exists
        connection_exists = False
        for link in node_tree.links:
            if link.from_socket == current_atoms_connection and link.to_socket == atoms_input:
                connection_exists = True
                break
        
        if not connection_exists:
            node_tree.links.new(current_atoms_connection, atoms_input)
    
    # Force update by tagging the object
    obj.data.update()
    if hasattr(obj.data, 'update_tag'):
        obj.data.update_tag()
    
    if select:
        obj.select_set(True)
    if sync_morphsets and obj.get('pb_morphset_owner'):
        from .morphsets import sync_color
        sync_color(bpy.context.scene, obj, color)


def update_color(self, context):
    """Live update callback for color property"""
    scene = context.scene
    scene_manager = ProteinBlenderScene.get_instance()

    # Store current active object
    active_obj = context.view_layer.objects.active

    # Find selected items in outliner
    selected_items = [item for item in scene.outliner_items if item.is_selected]

    if not selected_items:
        return

    # BUGFIX: Filter out chain selections if any of their child domains are also selected
    # This prevents accidentally applying color to all domains in a chain when only
    # specific domains are selected
    filtered_items = []
    for item in selected_items:
        if item.item_type == 'CHAIN':
            # Check if any child domains of this chain are selected
            has_selected_domain_child = False
            for child_item in selected_items:
                if child_item.item_type == 'DOMAIN' and child_item.parent_id == item.item_id:
                    has_selected_domain_child = True
                    break

            # Only include the chain if no child domains are selected
            if not has_selected_domain_child:
                filtered_items.append(item)
        else:
            # Always include proteins and domains
            filtered_items.append(item)

    # Apply color based on selection context
    for item in filtered_items:
        if item.item_type == 'PROTEIN':
            apply_protein_color_direct(scene_manager, item, scene.visual_setup_color)
        elif item.item_type == 'CHAIN':
            apply_chain_color_direct(scene_manager, item, scene.visual_setup_color)
        elif item.item_type == 'DOMAIN':
            apply_domain_color_direct(scene_manager, item, scene.visual_setup_color)

    # Restore active object
    if active_obj:
        context.view_layer.objects.active = active_obj

    # Update viewport
    for area in context.screen.areas:
        if area.type == 'VIEW_3D':
            area.tag_redraw()


# Standalone style application functions (for live updates)
def apply_protein_style_direct(scene_manager, protein_item, style):
    """Apply style to protein and all its domains"""
    molecule = scene_manager.molecules.get(protein_item.item_id)
    if not molecule:
        return

    # Apply to main protein object if it exists
    if molecule.object:
        apply_style_to_object(molecule.object, style)

    # Update molecule.style property
    molecule.style = style

    # Apply to all domains
    for domain in molecule.domains.values():
        if domain.object:
            apply_style_to_object(domain.object, style)
        # Update domain.style property
        domain.style = style


def apply_chain_style_direct(scene_manager, chain_item, style):
    """Apply style to every domain in a chain (live update path)"""
    parent_molecule = scene_manager.molecules.get(chain_item.parent_id)
    for domain_id, domain in get_chain_domains(parent_molecule, chain_item):
        if domain.object:
            apply_style_to_object(domain.object, style)
        # Update domain.style property so it persists / is inherited
        domain.style = style


def apply_domain_style_direct(scene_manager, domain_item, style):
    """Apply style to a single domain"""
    # Find the domain object
    if domain_item.object_name:
        obj = bpy.data.objects.get(domain_item.object_name)
        if obj:
            apply_style_to_object(obj, style)

        # Update domain.style property
        # Find the domain in the scene_manager
        for molecule_id, molecule in scene_manager.molecules.items():
            if domain_item.item_id in molecule.domains:
                domain = molecule.domains[domain_item.item_id]
                domain.style = style
                break


def apply_style_to_object(obj, style, *, sync_morphsets=True):
    """Apply style to a molecular object through its geometry nodes"""
    style_node = find_style_node(obj)
    if not style_node:
        return

    # Swap to the desired style node
    from ..utils.molecularnodes.blender import nodes

    target_style_name = STYLE_TREES.get(style)
    if not target_style_name:
        return
    nodes.swap(style_node, target_style_name)
    from .thermal_motion import NAME as THERMAL_MOTION
    if style in ('cartoon', 'ribbon') and (obj.get('pb_morphset_output') or obj.modifiers.get(THERMAL_MOTION)):
        from .cartoon_motion import stabilize
        stabilize(obj)
    if sync_morphsets:
        from .morphsets import sync_style
        sync_style(bpy.context.scene, obj, style)
    
    # Force update
    obj.data.update()
    if hasattr(obj.data, 'update_tag'):
        obj.data.update_tag()
    
    # Ensure object stays selected
    obj.select_set(True)


def update_style(self, context):
    """Live update callback for style property"""
    scene = context.scene
    scene_manager = ProteinBlenderScene.get_instance()

    # "Multiple" is something the list displays, not a style to apply.
    if scene.visual_setup_style in ('', MIXED_STYLE):
        return

    # Store current active object
    active_obj = context.view_layer.objects.active

    # Find selected items in outliner
    selected_items = [item for item in scene.outliner_items if item.is_selected]

    if not selected_items:
        return

    # BUGFIX: Filter out chain selections if any of their child domains are also selected
    # This prevents accidentally applying style to all domains in a chain when only
    # specific domains are selected
    filtered_items = []
    for item in selected_items:
        if item.item_type == 'CHAIN':
            # Check if any child domains of this chain are selected
            has_selected_domain_child = False
            for child_item in selected_items:
                if child_item.item_type == 'DOMAIN' and child_item.parent_id == item.item_id:
                    has_selected_domain_child = True
                    break

            # Only include the chain if no child domains are selected
            if not has_selected_domain_child:
                filtered_items.append(item)
        else:
            # Always include proteins and domains
            filtered_items.append(item)

    # Apply style based on selection context
    for item in filtered_items:
        if item.item_type == 'PROTEIN':
            apply_protein_style_direct(scene_manager, item, scene.visual_setup_style)
        elif item.item_type == 'CHAIN':
            apply_chain_style_direct(scene_manager, item, scene.visual_setup_style)
        elif item.item_type == 'DOMAIN':
            apply_domain_style_direct(scene_manager, item, scene.visual_setup_style)

    # Restore active object
    if active_obj:
        context.view_layer.objects.active = active_obj

    # Update viewport
    for area in context.screen.areas:
        if area.type == 'VIEW_3D':
            area.tag_redraw()


# The six representations a molecular object can wear, in the order they are
# offered. STYLE_ITEMS prepends the "Multiple" sentinel: a chain or a protein
# whose domains disagree has no single style to display, and choosing a real
# entry from the list is what resolves them. Shared with the per-item Visual
# Set-up dialogs so both lists can never drift apart.
#
# The sentinel needs a real identifier. Blender treats an enum item with an
# empty identifier as a heading, not a value, so seeding a dialog with "" raised
# `enum "" not found` and the pencil on a mixed-style protein never opened.
MIXED_STYLE = 'MIXED'
REAL_STYLE_ITEMS = [
    ('spheres', "Spheres", "Sphere representation"),
    ('cartoon', "Cartoon", "Cartoon representation"),
    ('surface', "Surface", "Surface representation"),
    ('ribbon', "Ribbon", "Ribbon representation"),
    ('sticks', "Sticks", "Stick representation"),
    ('ball_and_stick', "Ball & Stick", "Ball and stick representation"),
]
STYLE_ITEMS = ([(MIXED_STYLE, "Multiple", "The parts use different styles: "
                 "pick one to apply it to all")] + REAL_STYLE_ITEMS)

# The same lists with fixed numbers, for a dropdown that offers "Multiple"
# only while the parts disagree. A dynamic enum stores its value as the item's
# number, so every style keeps one number whether or not "Multiple" is listed.
# Module-level so Blender's references to their strings stay alive.
NUMBERED_STYLE_ITEMS = [(*item, number) for number, item in enumerate(STYLE_ITEMS)]
NUMBERED_REAL_STYLE_ITEMS = NUMBERED_STYLE_ITEMS[1:]


def style_number(identifier):
    """The fixed number of a style in :data:`NUMBERED_STYLE_ITEMS`."""
    return next(n for ident, _name, _desc, n in NUMBERED_STYLE_ITEMS if ident == identifier)


# Register color property
def register_props():
    """Register scene properties for visual setup"""
    from bpy.props import FloatVectorProperty, EnumProperty

    bpy.types.Scene.visual_setup_color = FloatVectorProperty(
        name="Color",
        subtype='COLOR',
        size=4,
        min=0.0,
        max=1.0,
        default=(0.8, 0.1, 0.8, 1.0),
        update=update_color  # Live update callback
    )

    bpy.types.Scene.visual_setup_style = EnumProperty(
        name="Style",
        items=STYLE_ITEMS,
        default='surface',
        update=update_style  # Live update callback
    )


def unregister_props():
    """Unregister scene properties"""
    if hasattr(bpy.types.Scene, "visual_setup_color"):
        del bpy.types.Scene.visual_setup_color
    if hasattr(bpy.types.Scene, "visual_setup_style"):
        del bpy.types.Scene.visual_setup_style
