"""Puppet Maker panel for creating and managing protein puppets"""

import bpy
from bpy.types import Panel, Operator
from bpy.props import StringProperty, EnumProperty
from mathutils import Vector
from ..utils.scene_manager import build_outliner_hierarchy
from ..core import puppets as puppet_core
from ..core.evaluated_bounds import evaluated_center


def _strip_puppet_from_pose_library(scene, puppet_id):
    """Remove every trace of *puppet_id* from ``scene.pose_library`` in place.

    A ScenePose tracks its puppets in two places — `puppet_ids` /
    `puppet_names` (comma-separated, for display + iteration) and the
    `transforms` collection (one entry per member object, plus an
    is_controller entry, all tagged with the puppet's id). Delete from both
    or Apply Pose will keep operating on the deleted puppet's stale entries.
    Pose entries that end up empty are intentionally left in place — the
    user explicitly creates and deletes poses themselves.
    """
    if not hasattr(scene, 'pose_library'):
        return
    for pose in scene.pose_library:
        stripped = False
        # Drop matching transforms in reverse (collection mutation safety).
        for i in range(len(pose.transforms) - 1, -1, -1):
            if pose.transforms[i].puppet_id == puppet_id:
                pose.transforms.remove(i)
                stripped = True

        if pose.puppet_ids:
            raw_ids = [pid for pid in pose.puppet_ids.split(',') if pid]
            ids = [pid for pid in raw_ids if pid != puppet_id]
            if len(ids) != len(raw_ids):
                stripped = True
            pose.puppet_ids = ','.join(ids)
        # puppet_names is parallel to puppet_ids by index at save time, but
        # it's display-only and the two can drift if older poses were captured
        # by a different code path. Rebuild names from the surviving transform
        # entries instead of trying to align by index.
        surviving_names = []
        seen = set()
        for t in pose.transforms:
            if t.puppet_id in seen:
                continue
            seen.add(t.puppet_id)
            if t.puppet_name:
                surviving_names.append(t.puppet_name)
        pose.puppet_names = ', '.join(surviving_names)
        if stripped and getattr(pose, "dna_bend_states", ""):
            import json
            try:
                states = json.loads(pose.dna_bend_states)
            except ValueError:
                states = None
            if isinstance(states, dict) and states:
                surviving_pids = {pid for pid in (pose.puppet_ids or "").split(',') if pid}
                if not surviving_pids:
                    pose.dna_bend_states = ""
                else:
                    from ..dna_builder import bender
                    from ..utils.chain_utils import get_puppet_member_objects
                    from ..utils.scene_manager import ProteinBlenderScene
                    sm = ProteinBlenderScene.get_instance()
                    surviving_objs = []
                    for it in scene.outliner_items:
                        if it.item_type == 'PUPPET' and it.item_id in surviving_pids:
                            surviving_objs.extend(get_puppet_member_objects(scene, sm, it))
                    keep_mols = {mid for mid, _o in bender.dna_molecules_drawn_by(surviving_objs)}
                    pruned = {mid: st for mid, st in states.items() if mid in keep_mols}
                    pose.dna_bend_states = json.dumps(pruned) if pruned else ""
        if stripped and hasattr(pose, "thumbnail_stale"):
            pose.thumbnail_stale = True


class PROTEINBLENDER_OT_create_puppet(Operator):
    """Create a new protein puppet from selected items"""
    bl_idname = "proteinblender.create_puppet"
    bl_label = "Create New Puppet"
    bl_options = {'REGISTER', 'UNDO'}
    
    @staticmethod
    def _is_valid_puppet_item(item):
        return puppet_core.is_component(item)

    @classmethod
    def description(cls, context, properties):
        """Dynamic tooltip based on selection state"""
        scene = context.scene
        
        # Get selected items
        selected_items = [item for item in scene.outliner_items if item.is_selected]
        valid_items = [item for item in selected_items if cls._is_valid_puppet_item(item)]
        
        if not valid_items:
            return "Select chains, domains, DNA/RNA, ligands, ions, water or Morphsets to create a puppet"
        
        # Check for conflicts
        puppet_names_dict = {}
        for item in scene.outliner_items:
            if item.item_type == 'PUPPET':
                puppet_names_dict[item.item_id] = item.name
        
        conflicts = []
        for item in valid_items:
            if item.puppet_memberships:
                puppet_ids = item.puppet_memberships.split(',')
                puppet_names = [puppet_names_dict.get(pid, pid) for pid in puppet_ids if pid]
                if puppet_names:
                    puppet_text = puppet_names[0] if len(puppet_names) == 1 else ', '.join(puppet_names)
                    conflicts.append(f"• {item.name} is in {puppet_text}")
        
        if conflicts:
            tooltip = "Cannot create puppet - items must be exclusive to one puppet\n\nConflicts:\n"
            tooltip += '\n'.join(conflicts[:5])
            if len(conflicts) > 5:
                tooltip += f"\n... and {len(conflicts)-5} more"
            return tooltip
        
        return f"Create a new puppet from {len(valid_items)} selected item{'s' if len(valid_items) > 1 else ''}"
    
    puppet_name: StringProperty(
        name="Puppet Name",
        description="Name for the new protein puppet",
        default="New Puppet"
    )
    
    def invoke(self, context, event):
        """Show dialog to get puppet name"""
        # Check if any items are selected
        selected_items = [item for item in context.scene.outliner_items if item.is_selected]
        
        if not selected_items:
            self.report({'WARNING'}, "Select items to create a puppet")
            return {'CANCELLED'}
        
        try:
            valid_items = puppet_core.validate_members(context.scene,
                [item.item_id for item in selected_items if self._is_valid_puppet_item(item)])
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        if not valid_items:
            self.report({'WARNING'}, 'Select chains, domains, DNA/RNA, ligands, ions, water or '
                                     'whole Morphsets to create a puppet')
            return {'CANCELLED'}

        # Generate default name
        # Count only actual puppets, excluding the separator
        puppet_count = len([i for i in context.scene.outliner_items 
                          if i.item_type == 'PUPPET' and i.item_id != "puppets_separator"])
        self.puppet_name = f"Puppet {puppet_count + 1}"
        
        return context.window_manager.invoke_props_dialog(self)
    
    def draw(self, context):
        layout = self.layout
        layout.prop(self, "puppet_name")
        
        # Show what will be puppeted (filter out invalid items)
        valid_items = [
            item for item in context.scene.outliner_items
            if item.is_selected and self._is_valid_puppet_item(item)
        ]
        layout.label(text=f"Creating puppet from {len(valid_items)} items", icon='INFO')
    
    def execute(self, context):
        scene = context.scene
        
        # Get selected items
        selected_items = [item for item in scene.outliner_items if item.is_selected]
        
        if not selected_items:
            return {'CANCELLED'}
        
        # Create puppet ID
        import uuid
        puppet_id = f"puppet_{uuid.uuid4().hex[:8]}"
        
        try:
            items_to_puppet = puppet_core.validate_members(scene,
                [item.item_id for item in selected_items if self._is_valid_puppet_item(item)])
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        if not items_to_puppet:
            self.report({'WARNING'}, 'Select chains, domains, DNA/RNA, ligands, ions, water or '
                                     'whole Morphsets to create a puppet')
            return {'CANCELLED'}
        domain_objects = [obj for item in items_to_puppet for obj in puppet_core.component_objects(item)]

        # Create Empty controller object for the puppet
        empty_name = f"{self.puppet_name}_Controller"
        
        # Centre the controller on what the members draw
        if domain_objects:
            bounds = []
            for obj in domain_objects:
                bounds.extend([child for child in obj.children_recursive
                               if child.type == 'MESH' and not child.hide_get()
                               and not child.hide_viewport] if obj.get('pb_morphset') else [obj])
            # Evaluated, not obj.bound_box: the box misses every assembly copy
            # geometry nodes instance from a member, which put the controller
            # of an icosahedral virus on its deposited pentamer instead.
            center = evaluated_center(
                context, {obj.name for obj in bounds or domain_objects})
            if center is None:
                # Nothing drawn (every member hidden): fall back to the boxes.
                min_coord = [float('inf')] * 3
                max_coord = [float('-inf')] * 3
                for obj in bounds or domain_objects:
                    for corner in obj.bound_box:
                        world = obj.matrix_world @ Vector(corner)
                        for i in range(3):
                            min_coord[i] = min(min_coord[i], world[i])
                            max_coord[i] = max(max_coord[i], world[i])
                center = Vector([(min_coord[i] + max_coord[i]) / 2 for i in range(3)])
        else:
            # Default to world origin if no objects
            center = Vector((0, 0, 0))
        
        # Create the Empty object
        bpy.ops.object.empty_add(
            type='PLAIN_AXES',  # Use plain axes for minimal visual distraction
            radius=0,
            location=center,
            align='WORLD'
        )
        empty_obj = context.active_object
        empty_obj.name = empty_name
        empty_obj[puppet_core.CONTROLLER_PROP] = puppet_id
        empty_obj.show_name = False  # Hide name in viewport to reduce clutter
        empty_obj.empty_display_size = 1.0  # Make it smaller and less intrusive
        
        # Ligands, ions and water are placed by settle() below, once the puppet
        # lists them: a ligand whose chain is in the puppet rides on its chain.
        for obj in domain_objects:
            if not puppet_core.is_group_object(obj):
                puppet_core.attach(obj, empty_obj)
        context.view_layer.update()
        bpy.ops.object.select_all(action='DESELECT')
        empty_obj.select_set(True)
        context.view_layer.objects.active = empty_obj
        for obj in domain_objects:
            obj.select_set(True)

        # Create the puppet item
        puppet_item = scene.outliner_items.add()
        puppet_item.item_type = 'PUPPET'
        puppet_item.item_id = puppet_id
        puppet_item.name = self.puppet_name
        puppet_item.parent_id = ""
        puppet_item.indent_level = 0
        puppet_item.icon = 'ARMATURE_DATA'
        puppet_item.is_expanded = True
        puppet_item.is_selected = False  # Don't auto-select the new puppet
        puppet_item.controller_object_name = empty_obj.name  # Store the Empty's name
        puppet_item.object_name = empty_obj.name  # Also set object_name for selection sync (like domains)
        
        # Store member IDs in the puppet's memberships field for easy access
        member_ids = [item.item_id for item in items_to_puppet]
        puppet_item.puppet_memberships = ','.join(member_ids)
        puppet_core.settle(scene)

        # Rebuild the outliner to reflect the new puppet
        build_outliner_hierarchy(context)
        
        self.report({'INFO'}, f"Created puppet: {self.puppet_name} with {len(items_to_puppet)} items")
        return {'FINISHED'}


class PROTEINBLENDER_OT_delete_puppet(Operator):
    """Delete a puppet"""
    bl_idname = "proteinblender.delete_puppet"
    bl_label = "Delete Puppet"
    bl_options = {'REGISTER', 'UNDO'}
    
    puppet_id: StringProperty(
        name="Puppet ID",
        description="ID of the puppet to delete"
    )
    
    def invoke(self, context, event):
        # Find the puppet name for the confirmation message
        for item in context.scene.outliner_items:
            if item.item_id == self.puppet_id and item.item_type == 'PUPPET':
                self.puppet_name = item.name
                break
        return context.window_manager.invoke_confirm(self, event)
    
    def draw(self, context):
        layout = self.layout
        puppet_name = getattr(self, 'puppet_name', 'this puppet')
        layout.label(text=f'Are you sure you want to delete "{puppet_name}"?')
    
    def execute(self, context):
        scene = context.scene

        # The "Puppets" separator row in the outliner has item_type='PUPPET'
        # and item_id='puppets_separator'. It's a header, not a real puppet,
        # so reject any attempt to delete it.
        if self.puppet_id == 'puppets_separator':
            self.report({'ERROR'}, "Cannot delete the puppets header row")
            return {'CANCELLED'}

        # Find and remove the puppet
        puppet_item = None
        puppet_index = -1
        for i, item in enumerate(scene.outliner_items):
            if item.item_id == self.puppet_id and item.item_type == 'PUPPET':
                puppet_item = item
                puppet_index = i
                break

        if not puppet_item:
            self.report({'ERROR'}, "Puppet not found")
            return {'CANCELLED'}
        
        # Remove any linkers belonging to this puppet
        try:
            from ..linkers.linker_handlers import on_puppet_deleted
            on_puppet_deleted(self.puppet_id)
        except Exception:
            pass

        # Delete the Empty controller object if it exists
        if puppet_item.controller_object_name:
            empty_obj = bpy.data.objects.get(puppet_item.controller_object_name)
            if empty_obj:
                # First unparent all children (they'll remain in place)
                children = [child for child in empty_obj.children]
                for child in children:
                    puppet_core.release(child)
                
                # Now delete the Empty
                bpy.data.objects.remove(empty_obj, do_unlink=True)
        
        # Remove puppet membership from all items
        for item in scene.outliner_items:
            if item.puppet_memberships:
                puppets = item.puppet_memberships.split(',')
                if self.puppet_id in puppets:
                    puppets.remove(self.puppet_id)
                    item.puppet_memberships = ','.join(puppets)

        # Scrub references to this puppet out of the scene pose library.
        # Each ScenePose stores `puppet_ids`/`puppet_names` (comma-separated)
        # and a `transforms` collection keyed by `puppet_id`. Leaving these
        # behind after a puppet is deleted causes Apply Pose to either
        # re-position now-orphan domain objects with controller-relative
        # transforms applied as absolute world coords, or to silently match
        # an unrelated future puppet that reuses the id. Strip both.
        _strip_puppet_from_pose_library(scene, self.puppet_id)

        # Remove the puppet item
        puppet_name = puppet_item.name
        scene.outliner_items.remove(puppet_index)
        # A ligand back on its chain, also one this puppet left with the protein.
        puppet_core.settle(scene)

        # Rebuild outliner
        from ..utils.scene_manager import build_outliner_hierarchy
        build_outliner_hierarchy(context)
        self.report({'INFO'}, f"Deleted puppet: {puppet_name}")
        
        # Update UI. context.area is None when called from a script/MCP
        # context — fall back to tagging every 3D view.
        if context.area is not None:
            context.area.tag_redraw()
        else:
            for window in bpy.context.window_manager.windows:
                for area in window.screen.areas:
                    if area.type in ("VIEW_3D", "PROPERTIES"):
                        area.tag_redraw()
        return {'FINISHED'}


class PROTEINBLENDER_OT_edit_puppet(Operator):
    """Edit selected puppet"""
    bl_idname = "proteinblender.edit_puppet"
    bl_label = "Edit Puppet"
    bl_options = {'REGISTER', 'UNDO'}
    
    action: EnumProperty(
        name="Action",
        items=[
            ('EDIT', "Edit Puppet", "Edit puppet name and members"),
            ('ADD', "Add to Puppet", "Add selected items to puppet"),
            ('REMOVE', "Remove from Puppet", "Remove selected items from puppet"),
            ('RENAME', "Rename Puppet", "Rename the puppet"),
            ('DELETE', "Delete Puppet", "Delete the puppet"),  # Keep for backward compatibility
        ]
    )
    
    puppet_id: StringProperty(
        name="Puppet ID",
        description="ID of the puppet to edit"
    )
    
    new_name: StringProperty(
        name="Puppet Name",
        description="Name for the puppet"
    )

    # Scripted/headless entry point for an EDIT membership change: a
    # comma-separated list of the item_ids that should be the puppet's new
    # members. When set (item_selections empty, i.e. execute() reached without
    # the modal dialog) execute() uses this instead of the dialog collection.
    member_ids: StringProperty(
        name="Member IDs",
        description="Comma-separated item ids for the new membership (used when "
                    "the operator is run without its interactive dialog)",
        default=""
    )

    # Properties to track item selection in edit dialog
    item_selections: bpy.props.CollectionProperty(
        type=bpy.types.PropertyGroup
    )
    
    def invoke(self, context, event):
        if self.action == 'EDIT':
            # Find the puppet
            puppet_item = None
            for item in context.scene.outliner_items:
                if item.item_id == self.puppet_id and item.item_type == 'PUPPET':
                    puppet_item = item
                    self.new_name = item.name
                    break
            
            if not puppet_item:
                self.report({'ERROR'}, "Puppet not found")
                return {'CANCELLED'}
            
            # Clear and populate item selections
            self.item_selections.clear()
            
            # Get current puppet members
            current_members = set(puppet_item.puppet_memberships.split(',')) if puppet_item.puppet_memberships else set()
            
            by_id = {r.item_id: r for r in context.scene.outliner_items}
            for item in puppet_core.components(context.scene):
                item_sel = self.item_selections.add()
                item_sel.name = item.item_id
                item_sel['item_id'] = item.item_id
                item_sel['display_name'] = item.name
                item_sel['is_selected'] = item.item_id in current_members
                item_sel['item_type'] = item.item_type
                parent = by_id.get(item.parent_id)
                if parent:
                    item_sel['parent_name'] = parent.name
                elif item.item_type == 'DNA_RNA':
                    item_sel['parent_name'] = 'DNA / RNA'
                else:
                    item_sel['parent_name'] = 'Morphsets'
                try:
                    puppet_core.validate_members(context.scene, [item.item_id], self.puppet_id)
                    item_sel['reason'] = ''
                except ValueError as exc:
                    item_sel['reason'] = str(exc)

            return context.window_manager.invoke_props_dialog(self, width=400)
            
        elif self.action == 'RENAME':
            # Get selected puppet name
            for item in context.scene.outliner_items:
                if item.is_selected and item.item_type == 'PUPPET':
                    self.new_name = item.name
                    break
            return context.window_manager.invoke_props_dialog(self)
        elif self.action == 'DELETE':
            # Fallback for when the dedicated delete operator isn't available
            return context.window_manager.invoke_confirm(self, event)
        return self.execute(context)
    
    def draw(self, context):
        layout = self.layout
        
        if self.action == 'DELETE':
            # Show a clear delete confirmation message
            puppet_name = "this puppet"
            for item in context.scene.outliner_items:
                if item.item_id == self.puppet_id and item.item_type == 'PUPPET':
                    puppet_name = f'"{item.name}"'
                    break
            layout.label(text=f"Are you sure you want to delete {puppet_name}?", icon='ERROR')
            return
        
        if self.action == 'EDIT':
            # Puppet name
            layout.prop(self, "new_name")
            layout.separator()
            
            # Create scrollable list of items
            box = layout.box()
            box.label(text="Puppet Members:", icon='ARMATURE_DATA')
            
            # Puppet items by parent
            items_by_parent = {}
            for item in self.item_selections:
                parent = item.get('parent_name', 'Unknown')
                if parent not in items_by_parent:
                    items_by_parent[parent] = []
                items_by_parent[parent].append(item)
            
            # Display hierarchically
            for parent_name, items in items_by_parent.items():
                col = box.column(align=True)
                col.label(text=parent_name, icon='MESH_DATA')
                
                for item in items:
                    row = col.row(align=True)
                    row.enabled = not item.get('reason', '')
                    item_type = item.get('item_type')
                    item_icon = ('RNA' if item_type == 'DNA_RNA'
                                 else 'IPO_EASE_IN_OUT' if item_type == 'MORPHSET'
                                 else 'GROUP_VERTEX')
                    row.prop(item, '["is_selected"]', text=item.get('display_name', item.name),
                             icon=item_icon)
                    if item.get('reason'):
                        col.label(text=item['reason'], icon='INFO')
                    
                col.separator()
                
        elif self.action == 'RENAME':
            layout.prop(self, "new_name")
    
    def execute(self, context):
        scene = context.scene
        
        if self.action == 'EDIT':
            # Find the puppet to edit
            puppet_item = None
            for item in scene.outliner_items:
                if item.item_id == self.puppet_id and item.item_type == 'PUPPET':
                    puppet_item = item
                    break
            
            if not puppet_item:
                self.report({'ERROR'}, "Puppet not found")
                return {'CANCELLED'}
            
            # Update puppet members. The modal dialog fills item_selections;
            # a scripted/headless call (no dialog) passes member_ids instead.
            if len(self.item_selections) > 0:
                new_members = [item_sel.get('item_id', '')
                               for item_sel in self.item_selections
                               if item_sel.get('is_selected', False)]
            else:
                new_members = [m for m in self.member_ids.split(',') if m]
            
            try:
                members = puppet_core.validate_members(scene, new_members, self.puppet_id)
            except ValueError as exc:
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
            puppet_core.set_members(scene, puppet_item, members)
            puppet_item.name = self.new_name.strip() or puppet_item.name

            # Rebuild outliner
            build_outliner_hierarchy(context)
            self.report({'INFO'}, f"Updated puppet: {self.new_name}")
            
        elif self.action == 'DELETE':
            # Delegate to the dedicated delete operator — it deletes the
            # controller Empty, unparents domain children with keep-transform,
            # removes linkers tied to this puppet, and strips pose-library
            # references. The previous inline path did NONE of that and left
            # orphan controllers, parented chains, and broken poses behind.
            return bpy.ops.proteinblender.delete_puppet('EXEC_DEFAULT',
                                                       puppet_id=self.puppet_id)
            
        elif self.action == 'RENAME':
            # Prefer an explicit puppet_id when caller supplies it; fall
            # back to the outliner selection. This makes the operator
            # scriptable in addition to the click-driven panel usage.
            target_puppet = None
            if self.puppet_id:
                for item in scene.outliner_items:
                    if item.item_id == self.puppet_id and item.item_type == 'PUPPET':
                        target_puppet = item
                        break
            if target_puppet is None:
                for item in scene.outliner_items:
                    if item.is_selected and item.item_type == 'PUPPET':
                        target_puppet = item
                        break

            if target_puppet:
                target_puppet.name = self.new_name
                self.report({'INFO'}, f"Renamed puppet to: {self.new_name}")
            else:
                self.report({'WARNING'}, "No puppet to rename (none selected and no puppet_id given)")
                return {'CANCELLED'}
        
        # Update UI. context.area is None when called from a script/MCP
        # context — fall back to tagging every 3D view.
        if context.area is not None:
            context.area.tag_redraw()
        else:
            for window in bpy.context.window_manager.windows:
                for area in window.screen.areas:
                    if area.type in ("VIEW_3D", "PROPERTIES"):
                        area.tag_redraw()
        return {'FINISHED'}


class PROTEINBLENDER_PT_puppet_maker(Panel):
    """Puppet Maker panel for creating and managing protein puppets"""
    bl_label = "Protein Puppet Maker"
    bl_idname = "PROTEINBLENDER_PT_puppet_maker"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "scene"
    bl_options = {'HIDE_HEADER', 'HEADER_LAYOUT_EXPAND'}
    bl_order = 4  # After the Visual Set-up column
    
    def draw(self, context):
        layout = self.layout
        scene = context.scene
        
        # Create a box for the entire panel content
        box = layout.box()

        # Add panel title inside the box
        box.label(text="Protein Puppet Maker", icon='ARMATURE_DATA')
        box.separator()
        
        # Get selected items and check their puppet memberships
        selected_items = [item for item in scene.outliner_items if item.is_selected]
        # Filter out puppets, separator, and reference items from selection count
        unpuppeted_items = [item for item in selected_items if puppet_core.is_component(item)]

        # Check if any selected items are already in puppets
        items_already_puppeted = []
        puppet_names_dict = {}  # Map puppet IDs to names
        
        # First build a map of puppet IDs to names
        for item in scene.outliner_items:
            if item.item_type == 'PUPPET':
                puppet_names_dict[item.item_id] = item.name
        
        # Check which items are already in puppets
        for item in unpuppeted_items:
            if item.puppet_memberships:
                puppet_ids = item.puppet_memberships.split(',')
                # Get the names of puppets this item belongs to
                puppet_names = [puppet_names_dict.get(pid, pid) for pid in puppet_ids if pid]
                if puppet_names:
                    items_already_puppeted.append((item.name, puppet_names))
        
        # Create New Puppet button
        row = box.row()
        row.scale_y = 1.5
        
        # Enable button only if we have valid items and no conflicts
        row.enabled = len(items_already_puppeted) == 0 and len(unpuppeted_items) > 0
        
        # Create the button
        row.operator("proteinblender.create_puppet", text="Create New Puppet", icon='ARMATURE_DATA')
