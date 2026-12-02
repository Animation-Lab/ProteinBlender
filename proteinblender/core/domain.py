"""Domain definition and management.

This module defines the DomainDefinition class which represents a logical
domain within a protein molecule. It manages its own Blender object and
geometry nodes network.

The module uses ObjectRef and NodeGroupRef from blender_utils for safe
handling of Blender object references that can become invalid after
undo/redo operations.
"""

from typing import Optional, Dict
import bpy
from bpy.types import PropertyGroup
from bpy.props import (BoolProperty, StringProperty, IntProperty, PointerProperty,
                      FloatVectorProperty, EnumProperty)
from ..utils.molecularnodes.style import STYLE_ITEMS
from . import domain_space
from ..utils.blender_utils import (
    ObjectRef, NodeGroupRef, safe_remove_object, safe_remove_node_group
)

class DomainProperties(PropertyGroup):
    """Complete domain properties class to encapsulate all domain data"""
    # Basic properties
    is_expanded: BoolProperty(default=False, 
                              description="Whether domain settings are expanded in UI")
    
    # Identifier and name
    domain_id: StringProperty(name="Domain ID", 
                            description="Unique identifier for this domain")
    name: StringProperty(name="Name", 
                       description="Display name for this domain")
    
    # Chain and residue range
    chain_id: StringProperty(name="Chain", 
                           description="Chain ID for this domain")
    start: IntProperty(name="Start", 
                      description="Starting residue number", 
                      min=1, default=1)
    end: IntProperty(name="End", 
                    description="Ending residue number", 
                    min=1, default=9999)
    
    # Style property
    style: EnumProperty(name="Style",
                      description="Visualization style for this domain",
                      items=STYLE_ITEMS,
                      default="ribbon")
    
    # Display properties
    color: FloatVectorProperty(name="Color", 
                             description="Color for domain visualization",
                             subtype='COLOR', size=4, 
                             min=0.0, max=1.0, 
                             default=(0.8, 0.1, 0.8, 1.0))  # Default to purple
    
    # Internal references
    parent_molecule_id: StringProperty(description="ID of parent molecule")
    parent_domain_id: StringProperty(description="ID of parent domain")
    object_name: StringProperty(description="Name of the Blender object for this domain")
    node_group_name: StringProperty(description="Name of the node group for this domain")

    # Copy tracking. These are persisted (not just runtime state) because the
    # outliner reads them to decide what a domain *is*: without them a reloaded
    # or undone file turns every chain copy back into an ordinary domain of the
    # chain it was copied from.
    is_copy: BoolProperty(default=False,
                          description="Whether this domain is a copy")
    copy_number: IntProperty(default=0, min=0,
                             description="Which copy of the original this is")
    original_domain_id: StringProperty(
        description="ID of the domain this one was copied from")
    copy_group_id: StringProperty(
        description="ID of the chain copy this domain is one piece of")
    copy_group_name: StringProperty(
        description="Display name of the chain copy this domain is one piece of")

class DomainDefinition:
    """Represents the logical definition of a domain with its own geometry nodes network.

    This class uses ObjectRef and NodeGroupRef for safe handling of Blender
    references that can become invalid after undo/redo operations. The heal_references()
    method can be called to recover valid references from stored names.

    Attributes:
        chain_id: The chain this domain belongs to
        start: Starting residue number
        end: Ending residue number
        name: Display name for the domain
        domain_id: Unique identifier for the domain
        object_name: Stored object name for reference healing
        node_group_name: Stored node group name for reference healing
    """

    def __init__(self, chain_id: str, start: int, end: int, name: Optional[str] = None):
        self.chain_id = chain_id
        self.start = start
        self.end = end
        self.name = name or f"Domain_{chain_id}_{start}_{end}"
        self.parent_molecule_id = None  # Link to parent molecule
        self.parent_domain_id = None  # Link to parent domain

        # Use ObjectRef and NodeGroupRef for safe reference handling
        self._object_ref = ObjectRef()
        self._node_group_ref = NodeGroupRef()

        self._setup_complete = False
        self.color = (0.8, 0.1, 0.8, 1.0)  # Default purple color
        self.domain_id = f"{chain_id}_{start}_{end}"
        self.style = "ribbon"  # Default style

        # Properties for tracking copies
        self.is_copy = False  # Whether this domain is a copy
        self.copy_number = 0  # The copy number (1, 2, 3, etc.)
        self.original_domain_id = None  # ID of the original domain if this is a copy
        # A chain copy is a *group* of copied domains - a split chain copies
        # into one piece per domain, and they belong together under a single
        # outliner row. Empty for a plain domain-level copy.
        self.copy_group_id = ""
        self.copy_group_name = ""

    # Property accessors that use safe references
    @property
    def object(self) -> Optional[bpy.types.Object]:
        """Get the domain's Blender object, healing reference if needed."""
        return self._object_ref.get()

    @object.setter
    def object(self, value: Optional[bpy.types.Object]):
        """Set the domain's Blender object."""
        self._object_ref.set(value)

    @property
    def object_name(self) -> str:
        """Get the stored object name."""
        return self._object_ref.name

    @object_name.setter
    def object_name(self, value: str):
        """Set the stored object name."""
        self._object_ref.name = value

    @property
    def node_group(self) -> Optional[bpy.types.NodeTree]:
        """Get the domain's node group, healing reference if needed."""
        return self._node_group_ref.get()

    @node_group.setter
    def node_group(self, value: Optional[bpy.types.NodeTree]):
        """Set the domain's node group."""
        self._node_group_ref.set(value)

    @property
    def node_group_name(self) -> str:
        """Get the stored node group name."""
        return self._node_group_ref.name

    @node_group_name.setter
    def node_group_name(self, value: str):
        """Set the stored node group name."""
        self._node_group_ref.name = value

    def heal_references(self) -> bool:
        """Attempt to heal invalid object and node group references.

        This method should be called after undo/redo operations to recover
        valid references from stored names.

        Returns:
            True if all references are valid after healing, False otherwise
        """
        obj_valid = self._object_ref.heal()
        ng_valid = self._node_group_ref.heal()
        return obj_valid and ng_valid

    def is_valid(self) -> bool:
        """Check if the domain has valid object and node group references.

        Returns:
            True if both object and node group are valid
        """
        return self._object_ref.is_valid() and self._node_group_ref.is_valid()

    def to_properties(self) -> Dict:
        """Convert domain definition to property dictionary for storing in PropertyGroup"""
        props = {
            'domain_id': self.domain_id,
            'name': self.name,
            'chain_id': self.chain_id,
            'start': self.start,
            'end': self.end,
            'parent_molecule_id': self.parent_molecule_id,
            'parent_domain_id': self.parent_domain_id,
            'object_name': self.object.name if self.object else "",
            'node_group_name': self.node_group.name if self.node_group else "",
            'color': self.color,
            'style': self.style,
            'is_expanded': False,
            'is_copy': self.is_copy,
            'copy_number': self.copy_number,
            'original_domain_id': self.original_domain_id,
            'copy_group_id': self.copy_group_id,
            'copy_group_name': self.copy_group_name
        }
        return props
        
    @classmethod
    def from_properties(cls, props) -> 'DomainDefinition':
        """Create a domain definition from properties"""
        domain = cls(
            chain_id=props.chain_id,
            start=props.start,
            end=props.end,
            name=props.name
        )
        domain.parent_molecule_id = props.parent_molecule_id
        domain.parent_domain_id = props.parent_domain_id
        domain.domain_id = props.domain_id
        
        # Find object and node group by name
        if props.object_name and props.object_name in bpy.data.objects:
            domain.object = bpy.data.objects[props.object_name]
            domain.object_name = props.object_name

        if props.node_group_name and props.node_group_name in bpy.data.node_groups:
            domain.node_group = bpy.data.node_groups[props.node_group_name]
            domain.node_group_name = props.node_group_name
            
        # Set color
        domain.color = props.color
        
        # Set style
        if hasattr(props, 'style'):
            domain.style = props.style
        
        # Set copy properties
        if hasattr(props, 'is_copy'):
            domain.is_copy = props.is_copy
        if hasattr(props, 'copy_number'):
            domain.copy_number = props.copy_number
        if hasattr(props, 'original_domain_id'):
            domain.original_domain_id = props.original_domain_id
        if hasattr(props, 'copy_group_id'):
            domain.copy_group_id = props.copy_group_id
        if hasattr(props, 'copy_group_name'):
            domain.copy_group_name = props.copy_group_name
        
        # Set setup state based on whether object and node group exist
        domain._setup_complete = bool(domain.object and domain.node_group)
        
        return domain

    def create_object_from_parent(self, parent_obj: bpy.types.Object) -> bool:
        """Create a new Blender object for the domain by copying parent"""
        try:
            # First verify parent has required modifier
            # Check for either MolecularNodes (original molecule) or DomainNodes (existing domain)
            parent_modifier = parent_obj.modifiers.get("MolecularNodes")
            if not parent_modifier:
                parent_modifier = parent_obj.modifiers.get("DomainNodes")
            
            if not parent_modifier or not parent_modifier.node_group:
                print(f"Parent object {parent_obj.name} does not have a valid MolecularNodes or DomainNodes modifier")
                return False

            # Copy the parent object but *share* its mesh: obj.copy() links the
            # same datablock, and a domain never needs its own.
            #
            # A domain masks itself down to a residue range inside geometry nodes
            # (see MoleculeWrapper._setup_domain_network), so a private mesh copy
            # bought nothing but memory: a domain covering 5% of a protein still
            # stored 100% of the atoms. Import auto-creates one domain per chain,
            # so the cost scaled as (1 + n_chains) x n_atoms - 5x on 4hhb, 61x on
            # a 60-chain capsid.
            #
            # This is only safe because nothing writes to a domain's mesh any
            # more: the pivot moved onto the modifier (core/domain_space.py), and
            # it was the sole writer.
            self.object = parent_obj.copy()
            # It follows the protein as its child: with the protein's keys of
            # its own, it would move twice as far.
            self.object.animation_data_clear()
            # Conformations belong to the protein controller. A domain shares
            # its live mesh but must not inherit a second library and retain
            # references to every immutable coordinate mesh.
            if hasattr(self.object, 'pb_conformations'):
                self.object.pb_conformations.states.clear()
            self.object.name = f"{self.name}_{self.chain_id}_{self.start}_{self.end}"
            # Store name for later restoration
            self.object_name = self.object.name
            
            # Copy all modifiers except MolecularNodes
            for mod in parent_obj.modifiers:
                if mod.name != "MolecularNodes":
                    new_mod = self.object.modifiers.new(name=mod.name, type=mod.type)
                    # Copy modifier properties
                    for prop in mod.bl_rna.properties:
                        if not prop.is_readonly:
                            setattr(new_mod, prop.identifier, getattr(mod, prop.identifier))
            
            # Instead of linking directly to scene, link to the same collection as the parent
            # and make it a child of the parent object in Blender's hierarchy
            if parent_obj.users_collection:
                # Link to the first collection the parent is in
                parent_obj.users_collection[0].objects.link(self.object)
            else:
                # Fallback to scene collection if parent isn't in any collection
                bpy.context.scene.collection.objects.link(self.object)

            # Set the domain object's matrix to match the parent object's matrix
            self.object.matrix_world = parent_obj.matrix_world.copy()

            # Set the parent in Blender's hierarchy
            self.object.parent = parent_obj
            
            # Set up the parent inverse matrix to handle parent's transformation
            self.object.matrix_parent_inverse = parent_obj.matrix_world.inverted()
            
            # Ensure the domain object is not selected (for clean UI state)
            self.object.select_set(False)
            
            # Set up initial node group
            if not self._setup_node_group():
                # Clean up if node group setup failed
                bpy.data.objects.remove(self.object, do_unlink=True)
                self.object = None
                self.object_name = ""
                return False

            # Inherit the parent's pivot. _setup_node_group swaps in a *fresh*
            # DomainNodes modifier, and a fresh modifier defaults every input to
            # zero - including Pivot. Since the domain also inherits the parent's
            # matrix_world and reads the same mesh coordinates, a zero pivot here
            # would render the domain offset from the rest of the molecule by
            # exactly the parent's pivot.
            domain_space.copy_pivot(parent_obj, self.object)

            return True
        except Exception as e:
            print(f"Error creating domain object: {str(e)}")
            # Clean up if object creation failed
            if self.object:
                bpy.data.objects.remove(self.object, do_unlink=True)
                self.object = None
                self.object_name = ""
            return False

    def _setup_node_group(self):
        """Set up the geometry nodes network for the domain by copying parent network"""
        if not self.object:
            return False

        try:
            # Get the parent's node group (could be MolecularNodes or DomainNodes)
            parent_modifier = self.object.modifiers.get("MolecularNodes")
            if not parent_modifier:
                parent_modifier = self.object.modifiers.get("DomainNodes")
            
            if not parent_modifier or not parent_modifier.node_group:
                print("Parent has no valid node group (neither MolecularNodes nor DomainNodes)")
                return False

            # Copy the parent node group
            parent_node_group = parent_modifier.node_group
            self.node_group = parent_node_group.copy()
            self.node_group.name = f"{self.name}_nodes"
            self.node_group_name = self.node_group.name

            # Remove the old modifier (either MolecularNodes or DomainNodes) and create our new one
            self.object.modifiers.remove(parent_modifier)
            modifier = self.object.modifiers.new(name="DomainNodes", type='NODES')
            modifier.node_group = self.node_group

            # The detailed node setup will be handled by MoleculeWrapper._setup_domain_network
            # We just need to ensure we have a valid node group at this point

            from .thermal_motion import NAME, install
            if any(m.name.startswith(NAME) for m in self.object.modifiers):
                install(self.object)
            self._setup_complete = True
            return True

        except Exception as e:
            print(f"Error setting up node group: {str(e)}")
            # Clean up if setup failed
            if self.node_group:
                bpy.data.node_groups.remove(self.node_group)
            return False

    def cleanup(self):
        """Remove domain object and node group.

        This method safely removes the domain's Blender object and node group,
        handling cases where references may already be invalid.
        """
        try:
            # Get current object (with healing if needed)
            obj = self.object
            if obj:
                from .assembly import forget_object
                from .conformation_comparison import clear_for_parent
                clear_for_parent(obj)
                forget_object(obj)
                # Clean up node groups from modifiers first
                try:
                    if obj.modifiers:
                        for modifier in obj.modifiers:
                            if modifier.type == 'NODES' and modifier.node_group:
                                safe_remove_node_group(modifier.node_group)
                except (ReferenceError, AttributeError):
                    pass

                # Remove the object and its data
                safe_remove_object(obj, remove_data=True)

            # Clean up main node group
            ng = self.node_group
            if ng:
                safe_remove_node_group(ng)

            # Clean up any custom node trees for this domain
            for node_group in list(bpy.data.node_groups):
                try:
                    if node_group.name.startswith(f"Color Common_{self.domain_id}"):
                        safe_remove_node_group(node_group)
                except (ReferenceError, AttributeError):
                    pass

            # Reset all references
            self._object_ref = ObjectRef()
            self._node_group_ref = NodeGroupRef()
            self._setup_complete = False
            self.color = (0.8, 0.1, 0.8, 1.0)

        except Exception as e:
            print(f"Error during domain cleanup: {str(e)}")
            import traceback
            traceback.print_exc()

# The old Domain class is kept for backward compatibility
class Domain(PropertyGroup):
    """Blender Property Group for UI integration - kept for compatibility.

    Stored on `MoleculeListItem.domains` so domain definitions survive a
    .blend save → load cycle. The runtime DomainDefinition dict on
    MoleculeWrapper is reconstructed from this collection on load (see
    tests/COVERAGE.md, "Domains never reached the .blend").
    """
    is_expanded: BoolProperty(default=False)
    # `domain_id` is the stable identifier used as the dict key on
    # MoleculeWrapper.domains; without it we cannot rebuild the runtime
    # dict from the persisted collection on load.
    domain_id: StringProperty()
    chain_id: StringProperty()
    start: IntProperty()
    end: IntProperty()
    name: StringProperty()
    # Stored object name for healing PointerProperty references after load.
    object_name: StringProperty()
    object: PointerProperty(type=bpy.types.Object)  # Reference to the domain object
    # Copy identity. The outliner reads these to decide what a domain *is*: a
    # chain copy is a set of domains sharing a `copy_group_id`, shown as one
    # chain row. Without them on this collection - the only part of a domain
    # that reaches the .blend - a reloaded chain copy folds back into the
    # chain it was copied from.
    is_copy: BoolProperty(default=False)
    copy_number: IntProperty(default=0, min=0)
    original_domain_id: StringProperty()
    copy_group_id: StringProperty()
    copy_group_name: StringProperty()

def ensure_domain_properties_registered():
    """Make sure all domain-related properties are registered on Object class"""
    if not hasattr(bpy.types.Object, 'domain_expanded'):
        bpy.types.Object.domain_expanded = bpy.props.BoolProperty(default=False)
    
    if not hasattr(bpy.types.Object, 'domain_color'):
        bpy.types.Object.domain_color = bpy.props.FloatVectorProperty(
            name="Domain Color",
            subtype='COLOR',
            size=4,
            min=0.0, max=1.0,
            default=(0.8, 0.1, 0.8, 1.0)
        )
    
    if not hasattr(bpy.types.Object, 'domain_style'):
        bpy.types.Object.domain_style = bpy.props.EnumProperty(
            name="Domain Style",
            description="Visualization style for this domain",
            items=STYLE_ITEMS,
            default="ribbon",
            update=lambda self, context: domain_style_update(self, context)
        )
        
    if not hasattr(bpy.types.Object, 'domain_name'):
        bpy.types.Object.domain_name = bpy.props.StringProperty(
            name="Domain Name",
            description="Name of this domain",
            default=""
        )
        
    if not hasattr(bpy.types.Object, 'temp_domain_name'):
        bpy.types.Object.temp_domain_name = bpy.props.StringProperty(
            name="Temporary Domain Name",
            description="Temporary storage for domain name editing",
            default=""
        )

def register():
    """Register property classes"""
    from bpy.utils import register_class
    register_class(DomainProperties)
    register_class(Domain)
    
    # Register custom object properties - these directly call the ensure function
    ensure_domain_properties_registered()

def unregister():
    try:
        bpy.utils.unregister_class(DomainProperties)
    except Exception:
        pass
    try:
        bpy.utils.unregister_class(Domain)
    except Exception:
        pass

def domain_style_update(obj, context):
    """Callback when domain style is changed"""
    # Get domain_id and parent_molecule_id from the object's custom properties
    try:
        if "domain_id" not in obj or "parent_molecule_id" not in obj:
            return
            
        domain_id = obj["domain_id"]
        parent_molecule_id = obj["parent_molecule_id"]
        
        # Get scene manager and molecule
        from ..utils.scene_manager import ProteinBlenderScene
        scene_manager = ProteinBlenderScene.get_instance()
        molecule = scene_manager.molecules.get(parent_molecule_id)
        
        if not molecule:
            return
            
        # Get the current style value (handle both property and custom property)
        style = None
        try:
            style = obj.domain_style
        except (AttributeError, TypeError):
            # Fall back to custom property if property isn't accessible
            if "domain_style" in obj:
                style = obj["domain_style"]
                
        if not style:
            return
        
        # Get the domain
        domain = molecule.domains.get(domain_id)
        if not domain or not domain.object:
            return
            
        # Update the style directly (instead of calling the operator)
        try:
            print(f"Directly updating domain style for {domain_id} to {style}")
            
            # Update the domain's style property
            domain.style = style
            
            # Find and update the style node if the domain has a node group
            if domain.node_group:
                # Find style node
                style_node = None
                for node in domain.node_group.nodes:
                    if (node.bl_idname == 'GeometryNodeGroup' and 
                        node.node_tree and 
                        "Style" in node.node_tree.name):
                        style_node = node
                        break
                
                if style_node:
                    # Get the style node name from the style value
                    from ..utils.molecularnodes.blender.nodes import styles_mapping, append, swap
                    if style in styles_mapping:
                        style_node_name = styles_mapping[style]
                        # Swap the style node
                        swap(style_node, append(style_node_name))
        except Exception as e:
            print(f"Error in direct style update: {e}")
            import traceback
            traceback.print_exc()
    except Exception as e:
        print(f"Error in domain_style_update: {e}")
        import traceback
        traceback.print_exc()

def try_deferred_style_update(domain_id, style, max_tries=3, current_try=0):
    """Try to run the style update operator if it's available, with retry logic"""
    import bpy
    
    # If we've exhausted our retries, give up
    if current_try >= max_tries:
        print(f"Gave up on operator-based style update after {max_tries} tries")
        return
        
    try:
        # Check if the operator exists now
        if hasattr(bpy.ops.molecule, "update_domain_style"):
            # Try to call it
            bpy.ops.molecule.update_domain_style(domain_id=domain_id, style=style)
            print(f"Successfully called style update operator on try {current_try+1}")
        else:
            # Schedule a retry using a timer
            print(f"Operator not available yet, scheduling retry {current_try+1}/{max_tries}")
            bpy.app.timers.register(
                lambda: try_deferred_style_update(domain_id, style, max_tries, current_try+1),
                first_interval=0.5  # Wait half a second before retry
            )
    except Exception as e:
        print(f"Error in deferred style update (try {current_try+1}): {e}")
        # Schedule a retry
        if current_try < max_tries - 1:
            bpy.app.timers.register(
                lambda: try_deferred_style_update(domain_id, style, max_tries, current_try+1),
                first_interval=0.5  # Wait half a second before retry
            )
