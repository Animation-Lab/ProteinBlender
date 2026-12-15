import bpy
from bpy.types import Panel, UIList, Operator
from bpy.props import StringProperty
from ..core.outliner_colors import row_has_swatch, draw_row_swatch
from ..utils.scene_manager import ProteinBlenderScene, symmetry_molecule_id
from ..utils.chain_utils import get_chain_objects, get_chain_domains, chain_token_from_item


def _split_chain_is_visible(item, view_layer):
    """Visibility for a chain row that has no single backing object.

    Once a chain is split into domains its outliner row carries no
    ``object_name``, so visibility has to be aggregated from the domain
    objects. The chain reads as visible when any of its domains is visible —
    that keeps the eye toggle reversible (hide-all then show-all).
    """
    scene_manager = ProteinBlenderScene.get_instance()
    molecule = scene_manager.molecules.get(item.parent_id) if scene_manager else None
    objects = get_chain_objects(molecule, item)
    if not objects:
        return True
    for obj in objects:
        try:
            if not obj.hide_get(view_layer=view_layer):
                return True
        except (ReferenceError, RuntimeError):
            continue
    return False


def _symmetry_is_visible(item, view_layer):
    from ..core.outliner_targets import resolve_target
    _, objects = resolve_target(item.parent_id, include_protein_domains=True)
    return any(not obj.hide_get(view_layer=view_layer) for obj in objects)


def _hetero_is_visible(item, view_layer):
    """Whether any of a ligand, ion or water row's atoms can be seen."""
    from ..core.hetero_groups import is_visible, row_objects
    return any(is_visible(obj, view_layer) for obj in row_objects(item))


class PROTEINBLENDER_UL_outliner(UIList):
    """Custom UIList for hierarchical protein display"""
    
    # Disable row selection by overriding these properties
    use_filter_show = False
    use_filter_sort_alpha = False
    use_filter_sort_reverse = False
    use_filter_invert = False
    
    def filter_items(self, context, data, propname):
        """Filter items based on parent expansion state"""
        items = getattr(data, propname)
        
        # Initialize with all items visible
        flt_flags = [self.bitflag_filter_item] * len(items)
        flt_neworder = list(range(len(items)))
        
        # Hide items whose parents are collapsed
        for idx, item in enumerate(items):
            if not self._should_show_item_by_parent(items, idx):
                flt_flags[idx] = 0
        
        return flt_flags, flt_neworder
    
    def _should_show_item_by_parent(self, items, item_idx):
        """Check if item should be shown based on parent expansion state"""
        item = items[item_idx]
        
        # Separator is always shown
        if item.item_id == "puppets_separator":
            return True
        
        # Top-level items are always shown
        if item.indent_level == 0:
            return True
        
        # Check if parent is expanded
        if item.parent_id:
            # Find parent item
            for parent_idx, parent_item in enumerate(items):
                if parent_item.item_id == item.parent_id:
                    # If parent is not expanded, hide this item
                    if not parent_item.is_expanded:
                        return False
                    # Recursively check parent's visibility
                    return self._should_show_item_by_parent(items, parent_idx)
        
        return True

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname):
        # Check if this is the separator
        if item.item_id == "puppets_separator":
            layout.label(text=item.name)
            return

        # Override the active state - we don't use row selection
        # Make the row non-interactive by disabling highlight
        layout.use_property_split = False
        layout.use_property_decorate = False

        # Visual hierarchy through indentation
        row = layout.row(align=True)
        layout.context_pointer_set('pb_outliner_item', item)
        row.context_pointer_set('pb_outliner_item', item)

        # Indentation based on hierarchy level
        for i in range(item.indent_level):
            row.separator(factor=2.0)

        # Check if this is a reference item
        is_reference = bool(item.reference_target_id) or "_ref_" in item.item_id

        # Expand/collapse for proteins, groups, and chains with domains
        show_expand = False

        if item.item_type == 'MORPHSET' or (item.item_type in ['PROTEIN', 'PUPPET', 'DNA_RNA'] and not is_reference):
            show_expand = True
        elif item.item_type in {'CHAIN', 'DOMAIN', 'MEMBRANE'}:
            # Show expand arrow for chains with domains (both original and reference items)
            # and for membranes with holes
            # This allows collapsing/expanding domains in groups too
            show_expand = item.has_domains or any(
                r.parent_id == item.item_id for r in context.scene.outliner_items)
        elif item.item_type == 'HETERO':
            show_expand = item.has_domains      # Ligands, over each ligand

        if show_expand:
            if item.is_expanded:
                icon = 'TRIA_DOWN'
            else:
                icon = 'TRIA_RIGHT'
            op = row.operator("proteinblender.toggle_expand", text="", icon=icon, emboss=False)
            op.item_id = item.item_id
        else:
            row.label(text="", icon='BLANK1')  # Spacing

        # Item label with appropriate icon and tooltip
        # Check if this item has a tooltip stored (set during outliner build)
        has_tooltip = hasattr(item, 'tooltip') and item.tooltip

        # Use an operator for the label to show tooltip on hover
        if has_tooltip:
            try:
                op = row.operator("proteinblender.outliner_item_info", text=item.name, icon=item.icon, emboss=False)
                op.item_id = item.item_id
            except Exception as e:
                print(f"Error creating tooltip operator: {e}")
                row.label(text=item.name, icon=item.icon)
        else:
            row.label(text=item.name, icon=item.icon)
        
        # Add some space before the controls
        row.separator()

        # Color swatch — click it to recolor the protein, chain or domain
        # on the spot, without opening its edit dialog. Seeded from what the
        # item currently looks like; mixed colors appear as a segmented swatch.
        controls = row.row(align=True)
        controls.alignment = 'RIGHT'
        if row_has_swatch(item):
            draw_row_swatch(controls, item)

        self.draw_actions(context, controls, item)

    @staticmethod
    def draw_actions(context, row, item, *, menu=False):
        """Use identical targets and operators in the icon row and its menu."""
        if item.reference_target_id and item.item_type in {'MORPHSET', 'MORPH_MEMBER', 'DNA_RNA'}:
            item = next((r for r in context.scene.outliner_items
                         if r.item_id == item.reference_target_id), item)
        def action(identifier, **kwargs):
            if menu:
                # With text omitted Blender uses the operator's readable label.
                if not kwargs.get('text'):
                    kwargs.pop('text', None)
                kwargs.pop('emboss', None)
            return row.operator(identifier, **kwargs)

        # Handle different item types
        if item.item_type == 'PUPPET' and item.item_id == "puppets_separator":
            # Groups separator - no controls
            return
        
        # Add controls based on item type
        # For chains and domains, add copy button and optionally delete button
        if item.item_type in ['CHAIN', 'DOMAIN']:
            # Extract the actual domain ID from the item_id
            # For chains, item_id is like "molecule_id_chain_0" or just a domain_id for chain copies
            # For domains, item_id is the domain_id directly
            if item.item_type == 'CHAIN':
                scene_manager = ProteinBlenderScene.get_instance()

                # Resolve the molecule and the domain(s) this chain row maps to
                # through the shared resolver (handles full chains, copies and
                # the chain-index vs. chain-letter bridge in one place).
                molecule = scene_manager.molecules.get(item.parent_id)
                chain_domains = get_chain_domains(molecule, item)

                if chain_domains:
                    _primary_domain_id, primary_domain = chain_domains[0]
                    is_chain_copy = getattr(primary_domain, 'is_copy', False)

                    # Copy - duplicates the whole chain, including every
                    # domain it has been split into. Same icon as the protein
                    # row's Duplicate: it is the same action at a different
                    # level of the hierarchy.
                    copy_op = action("molecule.copy_chain", text="", icon='DUPLICATE', emboss=False)
                    if copy_op:
                        copy_op.molecule_id = item.parent_id
                        copy_op.chain_id = chain_token_from_item(item)

                    PROTEINBLENDER_UL_outliner._draw_custom_pivot_toggle(context, row, item, menu=menu)

                    # Edit — the Domain Splitter: renames the chain, restyles
                    # it, and edits how it is divided into domains. A chain
                    # *copy* is not re-splittable (its pieces come from the
                    # chain it was copied from), so it keeps the plain rename
                    # dialog, which names the copy as a whole.
                    if is_chain_copy:
                        rename_op = action("proteinblender.rename_domain", text="", icon='GREASEPENCIL', emboss=False)
                        if rename_op:
                            rename_op.target_item_id = item.item_id
                            rename_op.item_type = 'CHAIN'
                    else:
                        edit_op = action("proteinblender.edit_chain_domains", text="", icon='GREASEPENCIL', emboss=False)
                        if edit_op:
                            edit_op.item_id = item.item_id

                    # Delete - one chain-level row, one chain-level delete.
                    # A copy resolves to every domain of that copy, a real
                    # chain to every domain of the chain.
                    delete_op = action("molecule.delete_chain", text="", icon='TRASH', emboss=False)
                    if delete_op:
                        delete_op.chain_id = chain_token_from_item(item)
                        delete_op.molecule_id = item.parent_id
            else:
                # For domains, use the item_id directly as domain_id
                domain_id = item.item_id
                scene_manager = ProteinBlenderScene.get_instance()
                # Find which molecule this domain belongs to
                for molecule_id, molecule in scene_manager.molecules.items():
                    if domain_id in molecule.domains:

                        # Add copy button (same icon as every other copy)
                        copy_op = action("molecule.copy_domain", text="", icon='DUPLICATE', emboss=False)
                        if copy_op:
                            copy_op.domain_id = domain_id

                        PROTEINBLENDER_UL_outliner._draw_custom_pivot_toggle(context, row, item, menu=menu)

                        # Edit — rename plus the Visual Set-up block
                        rename_op = action("proteinblender.rename_domain", text="", icon='GREASEPENCIL', emboss=False)
                        if rename_op:
                            rename_op.target_item_id = domain_id
                            rename_op.item_type = 'DOMAIN'

                        # Add delete button for all domains
                        delete_op = action("molecule.delete_domain", text="", icon='TRASH', emboss=False)
                        if delete_op:
                            delete_op.domain_id = domain_id
                            delete_op.molecule_id = molecule_id
                        break
        
        # First: Buttons for proteins and DNA/RNA
        elif item.item_type in ('PROTEIN', 'DNA_RNA'):
            if item.item_type == 'PROTEIN':
                # Duplicate button (create exact copy) - proteins only for now
                duplicate_op = action("molecule.duplicate_protein", text="", icon='DUPLICATE', emboss=False)
                if duplicate_op:
                    duplicate_op.molecule_id = item.item_id

            if item.item_type == 'PROTEIN':
                # Custom Pivot, then the edit pencil. DNA/RNA rows get neither:
                # a strand's shape is driven by its own builder dialog and its
                # bend rig, so a hand-placed pivot on it has no defined meaning
                # yet.
                PROTEINBLENDER_UL_outliner._draw_custom_pivot_toggle(context, row, item, menu=menu)

                # Edit pencil — the protein's own Visual Set-up: color, style,
                # and representation for the whole molecule at once.
                edit_op = action(
                    "proteinblender.edit_protein_visuals",
                    text="", icon='GREASEPENCIL', emboss=False,
                )
                if edit_op:
                    edit_op.item_id = item.item_id

            if item.item_type == 'DNA_RNA':
                # Edit pencil — opens the build_dna dialog pre-populated for
                # this strand (same dialog as Create, but in update mode).
                edit_op = action(
                    "proteinblender.build_dna",
                    text="", icon='GREASEPENCIL', emboss=False,
                )
                if edit_op:
                    edit_op.molecule_id_to_update = item.item_id

            # Delete button (trash can) - use the existing molecule.delete operator
            delete_op = action("molecule.delete", text="", icon='TRASH', emboss=False)
            if delete_op:
                delete_op.molecule_id = item.item_id
        elif item.item_type == 'MEMBRANE':
            fields = action("proteinblender.membrane_force_fields",
                                  text="", icon='FORCE_FORCE', emboss=False)
            fields.membrane_name = item.object_name
            # Edit pencil — opens the build_membrane dialog pre-populated
            # for this membrane (same dialog as Create, but in update mode).
            edit_op = action(
                "proteinblender.build_membrane",
                text="", icon='GREASEPENCIL', emboss=False,
            )
            if edit_op:
                edit_op.membrane_root_to_update = item.object_name
            # Deformation toggle — enters and leaves lattice deform mode from
            # one button. It lives here rather than in the edit dialog because
            # deformation is a *mode*: launching it from a popup meant OK tore
            # the mode straight back down, and the only way to reach the
            # lattice was to dismiss the dialog instead of confirming it. The
            # row stays on screen, so in and out are the same control.
            from ..membrane_builder.membrane_operators import (
                is_deforming_membrane,
            )
            deforming = is_deforming_membrane(context, item.object_name)
            deform_op = action(
                "proteinblender.membrane_toggle_deform",
                text="",
                icon='CHECKMARK' if deforming else 'MOD_LATTICE',
                emboss=deforming,      # the active membrane's button reads as pressed
                depress=deforming,
            )
            if deform_op:
                deform_op.membrane_name = item.object_name
            # Delete button — routes through the addon's own membrane
            # deleter (which also tears down lattice + hole children + the
            # per-membrane collection).
            delete_op = action(
                "proteinblender.delete_membrane",
                text="", icon='TRASH', emboss=False,
            )
            if delete_op:
                delete_op.membrane_name = item.object_name
        elif item.item_type == 'MEMBRANE_HOLE':
            # Edit pencil - name, radius and Stick to Membrane.
            from ..membrane_builder.holes import UID_KEY
            hole = bpy.data.objects.get(item.object_name)
            edit_op = action("proteinblender.edit_membrane_hole", text="",
                             icon='GREASEPENCIL', emboss=False)
            edit_op.hole_uid = hole.get(UID_KEY, "") if hole else ""
            action("proteinblender.membrane_remove_hole", text="", icon='TRASH',
                   emboss=False).hole_name = item.object_name
        elif item.item_type == 'MORPHSET':
            action('proteinblender.edit_morphset', text='', icon='GREASEPENCIL',
                   emboss=False).morphset_id = item.item_id
            action('proteinblender.delete_morphset', text='', icon='TRASH',
                   emboss=False).morphset_id = item.item_id
        elif item.item_type == 'MORPH_MEMBER':
            PROTEINBLENDER_UL_outliner._draw_custom_pivot_toggle(context, row, item, menu=menu)
            action('proteinblender.edit_morph_member', text='Edit' if menu else '',
                   icon='GREASEPENCIL', emboss=False).item_id = item.item_id
        elif item.item_type == 'SYMMETRY':
            molecule_id = symmetry_molecule_id(item)
            scene_manager = ProteinBlenderScene.get_instance()
            molecule = scene_manager.molecules.get(molecule_id)

            from ..core import symmetry_axis_handle, symmetry_builder
            is_generated = (
                molecule is not None
                and symmetry_builder.built_symmetry_kind(molecule) is not None
            )

            # Duplicate slot stays blank; Edit Pivot slot holds the Edit Axis
            # toggle on generated symmetries so the pencil and trash line up
            # with protein and chain rows.
            if not menu:
                row.label(text="", icon='BLANK1')
            if is_generated:
                editing = symmetry_axis_handle.has_axis_handle(molecule)
                axis_op = row.operator(
                    "molecule.toggle_symmetry_axis_handle",
                    text=("Done Editing Axis" if editing else "Edit Axis") if menu else "",
                    icon='ORIENTATION_GIMBAL',
                    emboss=True if menu else editing,
                    depress=editing,
                )
                if axis_op:
                    axis_op.molecule_id = molecule_id
            elif not menu:
                row.label(text="", icon='BLANK1')

            # Edit pencil - the one way into an assembly. It reopens the
            # Symmetry dialog on the settings this build was actually made with
            # (recorded on the assembly node), with the assembly's axes,
            # cutaway, realization and bend beneath them.
            edit_op = action(
                "molecule.symmetry_dialog",
                text="Edit Assembly" if menu else "", icon='GREASEPENCIL', emboss=False,
            )
            if edit_op:
                edit_op.molecule_id_to_update = molecule_id
            # Delete removes the copies and this child row, leaving its source.
            delete_op = action(
                "molecule.clear_assembly", text="", icon='TRASH', emboss=False,
            )
            if delete_op:
                delete_op.molecule_id = molecule_id
        elif item.item_type == 'HETERO':
            # Edit - representation, color and size of the ligands, ions or
            # water, and a ligand's name (operators/hetero_edit.py).
            from ..operators.hetero_edit import is_ligand_row
            if not menu:
                # Where a chain has its copy and pivot buttons: the swatch and
                # the pencil line up with the chains they are listed among.
                row.label(text="", icon='BLANK1')
                row.label(text="", icon='BLANK1')
            edit_op = action("proteinblender.edit_hetero_group", text="", icon='GREASEPENCIL', emboss=False)
            if edit_op:
                edit_op.item_id = item.item_id
            if is_ligand_row(item):
                action("proteinblender.delete_ligand", text="", icon='TRASH',
                       emboss=False).item_id = item.item_id
            elif not menu:
                # Keeps every row's pencil in one column.
                row.label(text="", icon='BLANK1')
        elif item.item_type == 'PUPPET':
            edit = action('proteinblender.edit_puppet', text='Edit' if menu else '',
                          icon='GREASEPENCIL', emboss=False)
            edit.puppet_id, edit.action = item.item_id, 'EDIT'
            # Delete button (trash can) — route through the dedicated delete
            # operator, NOT edit_puppet's DELETE branch. The latter is a fallback
            # that doesn't remove the controller Empty, unparent its children, or
            # clean up linkers / pose-library references for the deleted puppet.
            op = action("proteinblender.delete_puppet", text="", icon='TRASH', emboss=False)
            if op:
                op.puppet_id = item.item_id
        
        # Second: Selection checkbox for all items
        # For all items including puppets, use their own selection state
        # Puppet checkbox now only reflects the controller's selection state
        selection_icon = 'CHECKBOX_HLT' if item.is_selected else 'CHECKBOX_DEHLT'

        # An open Edit Pivot session owns the selection: its helper is the only
        # selectable object in the scene, so ticking a row would do nothing at
        # all. Grey the checkbox rather than let it silently refuse.
        checkbox = row.row(align=True)
        checkbox.enabled = not PROTEINBLENDER_UL_outliner._pivot_session_open(context)
        op = checkbox.operator("proteinblender.outliner_select",
                               text=("Deselect" if item.is_selected else "Select") if menu else "",
                               icon=selection_icon, emboss=False)
        op.item_id = item.item_id

        if item.item_type == 'MORPHSET':
            from ..core.morphsets import row_has_keys
            if row_has_keys(context.scene, item):
                row.label(text='', icon='KEYFRAME')
                return

        # Third: Visibility toggle for all items
        # Read visibility directly from the Blender object (single source of truth)
        is_visible = PROTEINBLENDER_UL_outliner._get_item_visibility(context, item)
        visibility_icon = 'HIDE_OFF' if is_visible else 'HIDE_ON'
        op = action("proteinblender.toggle_visibility", text=("Hide" if is_visible else "Show") if menu else "", icon=visibility_icon)
        op.item_id = item.item_id
    
    @staticmethod
    def _pivot_session_open(context):
        """True while any row has an Edit Pivot session open."""
        from ..operators.pivot_operators import pivot_edit_key

        try:
            return bool(pivot_edit_key(context.scene))
        except (ReferenceError, RuntimeError, AttributeError):
            return False

    @staticmethod
    def _draw_custom_pivot_toggle(context, row, item, *, menu=False):
        """The Edit Pivot button for a protein, chain or domain row.

        One click opens the mode: an orange helper appears on the item's
        current pivot and the Move gizmo becomes active, so the pivot can be
        dragged wherever the user wants it. The next click on the same button
        takes the helper's position as the new pivot and clears the helper
        away. While the mode is open the button reads as pressed.

        It lives on the row, not beside Start / Center / End in the edit
        dialogs, because it is a *mode*: the placement lasts as long as the
        user needs, and a dialog that closed over it would end the placement
        at the moment it began. The row stays on screen, so in and out are the
        same control. (Same reasoning as the membrane row's deform toggle.)
        """
        from ..operators.pivot_operators import pivot_edit_key

        try:
            editing = pivot_edit_key(context.scene) == item.item_id
        except (ReferenceError, RuntimeError, AttributeError):
            editing = False

        op = row.operator(
            "proteinblender.set_pivot_custom",
            text=("Apply Pivot" if editing else "Edit Pivot") if menu else "", icon='PIVOT_CURSOR',
            emboss=editing,     # the row being edited reads as pressed
            depress=editing,
        )
        if op:
            op.item_id = item.item_id

    @staticmethod
    def _get_item_visibility(context, item):
        """Get visibility state directly from the Blender object."""
        if item.reference_target_id:
            item = next((r for r in context.scene.outliner_items
                         if r.item_id == item.reference_target_id), item)
        if item.item_type == 'MORPH_MEMBER':
            from ..core.morphsets import member_visible
            return member_visible(context.scene, item.item_id)
        if item.item_type == 'SYMMETRY':
            return _symmetry_is_visible(item, context.view_layer)
        if item.item_type == 'HETERO':
            return _hetero_is_visible(item, context.view_layer)
        if not item.object_name:
            # A split chain has no single object — aggregate from its domains.
            if item.item_type == 'CHAIN':
                return _split_chain_is_visible(item, context.view_layer)
            return True

        obj = bpy.data.objects.get(item.object_name)
        if not obj:
            return True

        try:
            return not obj.hide_get(view_layer=context.view_layer)
        except (ReferenceError, RuntimeError):
            return True
    




class PROTEINBLENDER_OT_toggle_expand(Operator):
    """Toggle expand/collapse state of outliner item"""
    bl_idname = "proteinblender.toggle_expand"
    bl_label = "Toggle Expand"
    bl_options = {'REGISTER', 'UNDO'}

    
    item_id: StringProperty()
    
    def execute(self, context):
        # Don't allow interaction with separator
        if self.item_id == "puppets_separator":
            return {'CANCELLED'}
            
        scene = context.scene
        item_type = None
        
        for item in scene.outliner_items:
            if item.item_id == self.item_id:
                item.is_expanded = not item.is_expanded
                item_type = item.item_type
                break
        
        # If we toggled a chain, we need to rebuild the hierarchy to show/hide domains
        # This includes reference chains in groups
        if item_type == 'CHAIN':
            from ..utils.scene_manager import build_outliner_hierarchy
            build_outliner_hierarchy(context)
        else:
            # For other types, just redraw UI
            for area in context.screen.areas:
                if area.type == 'PROPERTIES':
                    area.tag_redraw()
                    
        return {'FINISHED'}


class PROTEINBLENDER_OT_outliner_select(Operator):
    """Handle outliner selection with hierarchy rules"""
    bl_idname = "proteinblender.outliner_select"
    bl_label = "Select Item"
    bl_options = {'REGISTER', 'UNDO'}
    
    item_id: StringProperty()
    
    def execute(self, context):
        scene = context.scene
        
        # Don't allow interaction with separator
        if self.item_id == "puppets_separator":
            return {'CANCELLED'}
        
        # Find the clicked item
        clicked_item = None
        actual_item_id = self.item_id
        reference_item = None

        # Check if this is a reference item
        if "_ref_" in self.item_id:
            # Find the reference item that was clicked
            for item in scene.outliner_items:
                if item.item_id == self.item_id:
                    reference_item = item
                    if item.reference_target_id:
                        actual_item_id = item.reference_target_id
                    break

        # Find the actual item to select
        for item in scene.outliner_items:
            if item.item_id == actual_item_id:
                clicked_item = item
                break

        if not clicked_item:
            return {'CANCELLED'}

        # Track the clicked row separately from cascading checkbox selection.
        scene.outliner_index = next(i for i, r in enumerate(scene.outliner_items)
                                    if r.item_id == actual_item_id)

        # Remove this block - it's redundant and interferes with proper toggling

        # Toggle selection state based on what was clicked
        if reference_item:
            # If a reference was clicked, toggle based on the reference's state
            new_selection_state = not reference_item.is_selected
            reference_item.is_selected = new_selection_state
            clicked_item.is_selected = new_selection_state
        else:
            # If the original was clicked, toggle based on the original's state
            new_selection_state = not clicked_item.is_selected
            clicked_item.is_selected = new_selection_state
        
        # Update all references to keep them in sync
        if "_ref_" in self.item_id:
            # A reference was clicked - already updated both reference and original above
            # Now update any other references to the same item
            for ref_item in scene.outliner_items:
                if "_ref_" in ref_item.item_id and ref_item.reference_target_id == actual_item_id and ref_item.item_id != self.item_id:
                    ref_item.is_selected = new_selection_state
        else:
            # The original was clicked - update all its references
            for ref_item in scene.outliner_items:
                if "_ref_" in ref_item.item_id and ref_item.reference_target_id == actual_item_id:
                    ref_item.is_selected = new_selection_state
        
        # A puppet's tick is its controller's: its members are ticked on their own.
        if clicked_item.item_type == 'PUPPET':
            from ..handlers.selection_sync import sync_outliner_to_blender_selection
            sync_outliner_to_blender_selection(context, clicked_item.item_id)
            for area in (context.screen.areas if context.screen else ()):
                if area.type == 'PROPERTIES':
                    area.tag_redraw()
            return {'FINISHED'}

        # Ticking a row ticks what is listed under it, hidden or not; each of
        # them can be unticked after.
        self.select_children(scene, clicked_item.item_id, new_selection_state)

        # Update parent chain selection based on children
        if clicked_item.item_type == 'DOMAIN':
            # Always update parent chain selection when domain selection changes
            parent_chain_id = clicked_item.parent_id
            if parent_chain_id:
                self.update_parent_chain_selection(scene, parent_chain_id)
        
        # Update UI immediately for responsive feedback
        # Force immediate redraw for better checkbox responsiveness
        for area in context.screen.areas:
            if area.type == 'PROPERTIES':
                area.tag_redraw()
        
        # Also update the current area. There is none when the operator is
        # driven from a script or a headless test, and dereferencing it there
        # aborts the whole selection - including the viewport sync below.
        if context.area is not None:
            context.area.tag_redraw()

        # Sync to Blender selection (do this after UI update for better responsiveness)
        from ..handlers.selection_sync import sync_outliner_to_blender_selection
        sync_outliner_to_blender_selection(context, actual_item_id)

        return {'FINISHED'}
    
    def update_parent_chain_selection(self, scene, chain_id):
        """Update chain selection based on whether all its domains are selected"""
        # Find the chain item
        chain_item = None
        for item in scene.outliner_items:
            if item.item_id == chain_id and item.item_type == 'CHAIN':
                chain_item = item
                break
        
        if not chain_item:
            return
        
        # Count selected vs total domains
        total_domains = 0
        selected_domains = 0
        
        for item in scene.outliner_items:
            if item.parent_id == chain_id and item.item_type == 'DOMAIN':
                total_domains += 1
                if item.is_selected:
                    selected_domains += 1
        
        # Chain is selected only if all its domains are selected
        # and there's at least one domain
        if total_domains > 0:
            chain_item.is_selected = (selected_domains == total_domains)
        else:
            # If no domains, chain selection is independent
            pass
    
    def select_children(self, scene, parent_id, select_state):
        """Tick or untick every row listed under a row, and sync each to Blender.
        A puppet's members are not its children here."""
        from ..handlers.selection_sync import sync_outliner_to_blender_selection

        parent = next((item for item in scene.outliner_items if item.item_id == parent_id), None)
        if parent is None or parent.item_type == 'PUPPET':
            return
        for row_id in [scene.outliner_items[i].item_id for i in rows_under(scene, parent_id)]:
            for item in scene.outliner_items:
                if item.item_id == row_id or (
                        "_ref_" in item.item_id and item.reference_target_id == row_id):
                    item.is_selected = select_state
            sync_outliner_to_blender_selection(bpy.context, row_id)


def rows_under(scene, parent_id):
    """Indices of the rows listed under a row, at any depth, puppets' excepted.

    By index, not by id: the first piece of a split chain's copy has the id of
    the copy's own row, which would otherwise be its own child."""
    items = scene.outliner_items
    ids = [item.item_id for item in items]
    parents = [item.parent_id for item in items]
    seen = {ids.index(parent_id)} if parent_id in ids else set()
    found, queue = [], [parent_id]
    while queue:
        current = queue.pop(0)
        for index, parent in enumerate(parents):
            if parent == current and index not in seen and "_ref_" not in ids[index]:
                seen.add(index)
                found.append(index)
                queue.append(ids[index])
    return found


class PROTEINBLENDER_OT_toggle_visibility(Operator):
    """Toggle visibility of outliner item (viewport and render)"""
    bl_idname = "proteinblender.toggle_visibility"
    bl_label = "Toggle Visibility"
    bl_options = {'REGISTER', 'UNDO'}
    
    item_id: StringProperty()

    @classmethod
    def description(cls, context, properties):
        row = next((r for r in context.scene.outliner_items
                    if r.item_id == properties.item_id), None)
        if row and row.item_type == 'MORPH_MEMBER':
            return ('Hide or show this member across the timeline in the viewport and render. '
                    'Showing it restores the visibility set in keyframes')
        if row and row.item_type == 'MEMBRANE_HOLE':
            return 'Hide or show the handle that moves this hole. The hole itself stays open'
        return 'Toggle visibility in the viewport and render'
    
    def execute(self, context):
        scene = context.scene
        view_layer = context.view_layer
        
        # Don't allow interaction with separator
        if self.item_id == "puppets_separator":
            return {'CANCELLED'}
        
        # Resolve reference items to their actual item
        actual_item_id = self.item_id
        if "_ref_" in self.item_id:
            for ref_item in scene.outliner_items:
                if ref_item.item_id == self.item_id and ref_item.reference_target_id:
                    actual_item_id = ref_item.reference_target_id
                    break
        
        # Find the item
        item = None
        for outliner_item in scene.outliner_items:
            if outliner_item.item_id == actual_item_id:
                item = outliner_item
                break
        
        if not item:
            return {'CANCELLED'}
        
        if item.item_type == 'MORPHSET':
            from ..core.morphsets import row_has_keys
            if row_has_keys(scene, item):
                self.report({'INFO'}, 'Set Morphset member visibility in the Keyframes menu.')
                return {'CANCELLED'}

        # Get current visibility from the object (single source of truth)
        current_visible = self._get_object_visibility(item, view_layer)
        new_visibility = not current_visible
        
        # Apply visibility to all relevant objects
        self._set_visibility_for_item(context, item, new_visibility)
        
        # If this is a protein or puppet, update children too
        if item.item_type in ['PROTEIN', 'PUPPET', 'DNA_RNA', 'MORPHSET']:
            self._update_children_visibility(context, item.item_id, new_visibility)

            # If this is a protein, also update puppets containing its chains
            if item.item_type == 'PROTEIN':
                self._update_puppet_visibility_for_protein(context, item.item_id, new_visibility)

        if new_visibility:
            self._reselect_ticked(context, item)
        
        # Force UI redraw. context.area is None when invoked from a
        # script / MCP / headless context — fall back to tagging every
        # 3D and properties area.
        if context.area is not None:
            context.area.tag_redraw()
        else:
            for window in bpy.context.window_manager.windows:
                for area in window.screen.areas:
                    if area.type in ("VIEW_3D", "PROPERTIES"):
                        area.tag_redraw()
        return {'FINISHED'}
    
    def _get_object_visibility(self, item, view_layer):
        """Get visibility state from the Blender object."""
        if item.item_type == 'MORPH_MEMBER':
            from ..core.morphsets import member_visible
            return member_visible(bpy.context.scene, item.item_id)
        if item.item_type == 'SYMMETRY':
            return _symmetry_is_visible(item, view_layer)
        if item.item_type == 'HETERO':
            return _hetero_is_visible(item, view_layer)
        if not item.object_name:
            # A split chain has no single object — aggregate from its domains.
            if item.item_type == 'CHAIN':
                return _split_chain_is_visible(item, view_layer)
            return True
        obj = bpy.data.objects.get(item.object_name)
        if not obj:
            return True
        try:
            return not obj.hide_get(view_layer=view_layer)
        except (ReferenceError, RuntimeError):
            return True
    
    def _set_visibility_for_item(self, context, item, visible):
        """Set visibility on the Blender object(s) for this item."""
        view_layer = context.view_layer
        scene_manager = ProteinBlenderScene.get_instance()
        
        if item.item_type == 'SYMMETRY':
            from ..core.outliner_targets import resolve_target
            _, objects = resolve_target(item.parent_id, include_protein_domains=True)
            for obj in objects:
                self._set_chain_visibility(obj, visible, view_layer)

        elif item.item_type in ('PROTEIN', 'DNA_RNA'):
            target_id = item.reference_target_id or item.item_id
            molecule = scene_manager.molecules.get(target_id)
            if molecule and molecule.object:
                self._set_object_visibility(molecule.object, visible, view_layer)
                # Also set all domain objects
                for domain in molecule.domains.values():
                    if domain.object:
                        self._set_object_visibility(domain.object, visible, view_layer)

        elif item.item_type == 'CHAIN':
            molecule = scene_manager.molecules.get(item.parent_id)
            if molecule:
                # The chain's own domains, or a chain copy's.
                for obj in get_chain_objects(molecule, item):
                    self._set_chain_visibility(obj, visible, view_layer)

        elif item.item_type == 'MORPH_MEMBER':
            from ..core.morphsets import set_member_visible
            set_member_visible(context, item.item_id, visible)

        elif item.item_type == 'HETERO':
            # hide_viewport as well as hide_set: it is the one Blender can
            # keyframe, so a visibility key records what the eye shows.
            from ..core.hetero_groups import row_objects, set_visible
            for obj in row_objects(item):
                set_visible(obj, visible, view_layer)

        elif item.item_type in ('DOMAIN', 'MORPHSET', 'MEMBRANE_HOLE'):
            if item.object_name:
                obj = bpy.data.objects.get(item.object_name)
                if obj:
                    self._set_chain_visibility(obj, visible, view_layer)
                    
        elif item.item_type == 'PUPPET':
            # For puppets, update the controller object
            if item.controller_object_name:
                obj = bpy.data.objects.get(item.controller_object_name)
                if obj:
                    self._set_object_visibility(obj, visible, view_layer)

        elif item.item_type == 'MEMBRANE':
            # Hide the root + every child (lattice, hole controllers).
            root = bpy.data.objects.get(item.object_name)
            if root:
                self._set_object_visibility(root, visible, view_layer)
                from ..membrane_builder.holes import is_surface_guide
                for child in root.children:
                    # The surface holes hold on to is never itself on show.
                    if not is_surface_guide(child):
                        self._set_object_visibility(child, visible, view_layer)

    def _set_chain_visibility(self, obj, visible, view_layer):
        """Hide or show a chain's or a domain's object, and the ligands listed
        under it with it, also those a puppet holds."""
        from ..core.hetero_groups import ligands_listed_under, set_visible
        self._set_object_visibility(obj, visible, view_layer)
        for ligand in ligands_listed_under(obj):
            set_visible(ligand, visible, view_layer)

    @staticmethod
    def _reselect_ticked(context, item):
        """Blender deselects what it hides and cannot select it while hidden, so
        a ticked row keeps its tick in the outliner alone. Once shown, what is
        ticked of the row and of the rows under it is selected again."""
        from ..core.hetero_groups import row_objects
        items = context.scene.outliner_items
        rows = [item, *(items[i] for i in rows_under(context.scene, item.item_id))]
        for row in rows:
            if not row.is_selected:
                continue
            objects = (row_objects(row) if row.item_type == 'HETERO'
                       else [bpy.data.objects.get(row.object_name)] if row.object_name else [])
            for obj in objects:
                if obj is not None and obj.visible_get(view_layer=context.view_layer):
                    obj.select_set(True)

    def _set_object_visibility(self, obj, visible, view_layer):
        """Set both viewport and render visibility on an object."""
        try:
            obj.hide_set(not visible, view_layer=view_layer)
            obj.hide_render = not visible
        except (ReferenceError, RuntimeError):
            pass
    
    def _update_children_visibility(self, context, parent_id, visibility):
        """Recursively update visibility of all children."""
        scene = context.scene
        
        for item in scene.outliner_items:
            if item.parent_id == parent_id and not item.reference_target_id:
                self._set_visibility_for_item(context, item, visibility)
                self._update_children_visibility(context, item.item_id, visibility)
        
        # For puppets, also update members
        parent_item = None
        for item in scene.outliner_items:
            if item.item_id == parent_id:
                parent_item = item
                break
        
        if parent_item and parent_item.item_type == 'PUPPET' and parent_item.puppet_memberships:
            member_ids = parent_item.puppet_memberships.split(',')
            for member_id in member_ids:
                for item in scene.outliner_items:
                    if item.item_id == member_id:
                        self._set_visibility_for_item(context, item, visibility)
                        self._update_children_visibility(context, item.item_id, visibility)
                        break
    
    def _update_puppet_visibility_for_protein(self, context, protein_id, visibility):
        """Update visibility of puppets that contain chains from this protein."""
        scene = context.scene
        
        # Find all chain IDs belonging to this protein
        protein_chain_ids = [
            item.item_id for item in scene.outliner_items
            if item.parent_id == protein_id and item.item_type == 'CHAIN'
        ]
        
        # Update puppets containing these chains
        for puppet in scene.outliner_items:
            if puppet.item_type == 'PUPPET' and puppet.item_id != "puppets_separator":
                member_ids = puppet.puppet_memberships.split(',') if puppet.puppet_memberships else []
                if any(chain_id in member_ids for chain_id in protein_chain_ids):
                    self._set_visibility_for_item(context, puppet, visibility)


class PROTEINBLENDER_OT_outliner_item_info(Operator):
    """Display information about this outliner item"""
    bl_idname = "proteinblender.outliner_item_info"
    bl_label = "Item Info"
    bl_options = {'INTERNAL'}

    item_id: StringProperty()
    @classmethod
    def description(cls, context, properties):
        """Dynamic tooltip based on the item"""
        try:
            # Try to get the tooltip from the item_id by looking it up in the outliner
            if hasattr(properties, 'item_id') and properties.item_id:
                scene = context.scene
                for item in scene.outliner_items:
                    if item.item_id == properties.item_id:
                        if hasattr(item, 'tooltip') and item.tooltip:
                            return item.tooltip
                        break
        except Exception:
            pass

        return "Outliner item"

    def execute(self, context):
        # Label clicks track the row without changing viewport selection.
        for index, row in enumerate(context.scene.outliner_items):
            if row.item_id == self.item_id:
                context.scene.outliner_index = index
                break
        return {'FINISHED'}


class PROTEINBLENDER_PT_outliner(Panel):
    """PB outliner panel — shows proteins, DNA/RNA and membranes"""
    bl_label = "PB Outliner"
    bl_idname = "PROTEINBLENDER_PT_outliner"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "scene"
    bl_options = {'HIDE_HEADER', 'HEADER_LAYOUT_EXPAND'}
    bl_order = 1  # Display order (after importer)
    
    def draw(self, context):
        layout = self.layout
        scene = context.scene
        
        # Create a box for the entire panel content
        box = layout.box()
        
        # Add panel title inside the box
        box.label(text="PB Outliner", icon='OUTLINER')
        box.separator()

        has_rows = len(scene.outliner_items) > 0
        if has_rows:
            # UIList inside the box - disable row selection by not tracking index
            # We use a dummy property that doesn't get updated to prevent row selection
            box.template_list(
                "PROTEINBLENDER_UL_outliner", "",
                scene, "outliner_items",
                scene, "pb_outliner_menu_index",
                rows=10,
                maxrows=20,
                type='DEFAULT',
                columns=1
            )

        # Agent Simulation rows: a separate section drawn from the bake's own
        # collections. It never reads or writes scene.outliner_items, so the
        # molecular rows, their selection and deletion stay untouched. Drawn
        # even with no molecular rows so a saved bake is still reachable.
        sim_drawn = _draw_simulation_section(box, context, separate=has_rows)

        if not has_rows and not sim_drawn:
            box.label(text="Nothing loaded yet", icon='INFO')
            return

        # Add bottom spacing
        layout.separator()


def _draw_simulation_section(layout, context, separate=True):
    """Draw the agent-simulation outliner section; never raise from draw()."""
    s = getattr(context.scene, "pb_agent_sim", None)
    if s is None or (not s.created and s.output_collection is None):
        return False
    try:
        from ..agent_sim import panels as sim_panels
    except Exception:
        return False
    if separate:
        layout.separator()
    try:
        return bool(sim_panels.draw_simulation_outliner(layout, context))
    except Exception as exc:
        layout.label(text=f"Simulation rows unavailable: {exc}", icon='ERROR')
        return True


# Operator and panel classes to register


def draw_outliner_context_menu(self, context):
    rows = context.scene.outliner_items
    item = getattr(context, 'pb_outliner_item', None)
    if item is None:
        ui_list = getattr(context, 'ui_list', None)
        if ui_list is None or ui_list.bl_idname != 'PROTEINBLENDER_UL_outliner':
            return
        index = context.scene.outliner_index
        if not 0 <= index < len(rows):
            return
        item = rows[index]
    if item.item_id == 'puppets_separator':
        return
    if item.reference_target_id and item.item_type in {'MORPHSET', 'MORPH_MEMBER'}:
        item = next((r for r in rows if r.item_id == item.reference_target_id), item)
    layout = self.layout
    layout.operator_context = 'INVOKE_DEFAULT'
    if item.item_type == 'MORPHSET':
        layout.operator('proteinblender.edit_morphset', text='Edit',
                        icon='GREASEPENCIL').morphset_id = item.item_id
        return
    layout.label(text=item.name, icon=item.icon)
    if row_has_swatch(item):
        op = layout.operator('proteinblender.outliner_color_picker', text='Set Color', icon='COLOR')
        op.item_id, op.item_type = item.item_id, item.item_type
    PROTEINBLENDER_UL_outliner.draw_actions(context, layout, item, menu=True)
