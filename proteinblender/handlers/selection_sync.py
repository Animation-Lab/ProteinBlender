"""Two-way selection sync between Blender's viewport and the ProteinBlender outliner.

Outliner -> viewport: handled directly by the outliner_select operator
(sync_outliner_to_blender_selection).

Viewport -> outliner: handled by a lightweight polling timer (_selection_poll).
Blender has no reliable event for selection changes — the msgbus "select" key is
not a real Object RNA property in Blender 4.x+/5.x (so the subscription never
fires), and selection changes do not emit depsgraph_update_post. Polling the
selection set on a short timer is the robust, version-proof approach. The msgbus
subscriptions are kept as a best-effort fast path where they happen to work.
"""

import bpy
from bpy.app.handlers import persistent
from ..utils.scene_manager import ProteinBlenderScene
from ..utils.chain_utils import get_chain_objects, get_puppet_member_objects


# Global variables for selection tracking
_update_pending = False  # Track if an update is already scheduled
_update_in_progress = False  # Track if update is currently running
_msgbus_owner = None  # Owner object for msgbus subscriptions
_subscribed_objects = set()  # Track which objects we've subscribed to

# Viewport -> outliner polling (the reliable path)
_POLL_INTERVAL = 0.2  # seconds
_DOCK_POLL_INTERVAL = 0.05  # seconds, while Dock Edit is active (DP2)
_last_selection_key = None  # cache: (sorted selected names, active name)
# Controllers we auto-selected because all of a puppet's chains were selected.
# Tracked so we only auto-deselect those (not ones the user picked directly).
_auto_selected_controllers = set()


def on_selection_changed(*args):
    """Callback for msgbus when selection changes.

    Schedules a deferred update to avoid issues during msgbus callback context.
    Uses a pending flag instead of depth counter to properly handle the race condition.
    """
    global _update_pending, _update_in_progress

    # Prevent recursive updates
    if _update_in_progress or _update_pending:
        return

    # Mark update as pending and schedule it
    _update_pending = True
    bpy.app.timers.register(_deferred_selection_update, first_interval=0.01, persistent=False)


def _deferred_selection_update():
    """Deferred update to handle selection changes outside of msgbus callback context.

    This runs after a short delay to ensure Blender's selection state is fully updated.
    """
    global _update_pending, _update_in_progress

    # Clear pending flag now that we're running
    _update_pending = False

    # Prevent recursive updates
    if _update_in_progress:
        return None

    _update_in_progress = True
    try:
        update_outliner_from_blender_selection()
    except Exception as e:
        print(f"Error in selection sync: {e}")
    finally:
        _update_in_progress = False

    return None  # Stop the timer


def subscribe_to_object_selection(obj):
    """Subscribe to selection changes for a specific object"""
    global _msgbus_owner, _subscribed_objects

    if not _msgbus_owner or obj.name in _subscribed_objects:
        return

    try:
        # Subscribe to this object's select property
        key = obj.path_resolve("select", False)
        bpy.msgbus.subscribe_rna(
            key=key,
            owner=_msgbus_owner,
            args=(),
            notify=on_selection_changed,
        )
        _subscribed_objects.add(obj.name)
    except Exception:
        # Object may not support selection subscription
        pass


def clear_selection_handlers():
    """Clear all msgbus subscriptions"""
    global _msgbus_owner, _subscribed_objects

    if _msgbus_owner is not None:
        try:
            bpy.msgbus.clear_by_owner(_msgbus_owner)
        except Exception:
            pass
        _msgbus_owner = None

    _subscribed_objects.clear()


def refresh_object_subscriptions():
    """Refresh msgbus subscriptions for all objects in the scene"""
    global _msgbus_owner, _subscribed_objects

    # Clear existing subscriptions
    clear_selection_handlers()

    # Create new owner
    _msgbus_owner = object()
    _subscribed_objects = set()

    # Check if we have access to bpy.data (not available during registration)
    try:
        # Subscribe to all selectable objects
        if hasattr(bpy.data, 'objects'):
            for obj in bpy.data.objects:
                if obj.type not in {'CAMERA', 'LIGHT'}:  # Skip non-selectable types
                    subscribe_to_object_selection(obj)
    except Exception:
        pass  # Will be set up on first file load

    # Always subscribe to the generic Object selection property for new objects
    try:
        key = (bpy.types.Object, "select")
        bpy.msgbus.subscribe_rna(
            key=key,
            owner=_msgbus_owner,
            args=(),
            notify=on_selection_changed,
        )
    except Exception:
        pass


def _puppet_members_all_selected(scene, scene_manager, puppet_item, selected_names):
    """True if every member object of a puppet is selected in the viewport.

    Lets the puppet row tick (and its controller auto-select) when its whole
    membership is selected, not only when its controller Empty is. Resolution
    goes through the shared chain_utils resolver so it agrees with keyframing."""
    objects = get_puppet_member_objects(scene, scene_manager, puppet_item)
    if not objects:
        return False
    return all(o.name in selected_names for o in objects)


def _keep_hidden_ticks(scene, before):
    """Blender deselects what it hides and cannot select it while hidden, so the
    tick of a hidden row is the outliner's own: it keeps it, unless its parent
    row was ticked or unticked here, which it follows. Parents come first."""
    from ..panels.protein_outliner_panel import PROTEINBLENDER_UL_outliner as outliner
    context = bpy.context
    now = {}
    for item in scene.outliner_items:
        if "_ref_" in item.item_id or item.item_type == 'PUPPET':
            continue
        if not outliner._get_item_visibility(context, item):
            parent = item.parent_id
            if parent in now and now[parent] != before.get(parent, now[parent]):
                item.is_selected = now[parent]
            else:
                item.is_selected = before.get(item.item_id, False)
        now[item.item_id] = item.is_selected


def update_outliner_from_blender_selection():
    """Update protein outliner selection based on Blender's selection"""
    scene = bpy.context.scene
    scene_manager = ProteinBlenderScene.get_instance()

    # Get selected objects in a context-safe way
    try:
        # Try the normal way first
        selected_objects = bpy.context.selected_objects
    except AttributeError:
        # Fallback: get selected objects from the view layer
        try:
            view_layer = bpy.context.view_layer
            if view_layer:
                selected_objects = [obj for obj in view_layer.objects if obj.select_get()]
            else:
                # If no view layer available, check the scene directly
                selected_objects = [obj for obj in scene.objects if obj.select_get()]
        except:
            # If all else fails, return early
            selected_objects = []

    # Build set of selected object names for quick lookup
    selected_names = {obj.name for obj in selected_objects}
    before = {item.item_id: item.is_selected for item in scene.outliner_items}
    
    # Puppet selection: when ALL of a puppet's chains are selected, the puppet
    # is selected as a unit — so also select its controller Empty in the 3D
    # view. Conversely, if a chain is later deselected, release the controller
    # we auto-selected so the puppet de-selects as a unit. Controllers the user
    # selected directly (puppet checkbox or clicking the Empty) are left alone.
    for item in scene.outliner_items:
        if item.item_type != 'PUPPET':
            continue
        empty_obj = (bpy.data.objects.get(item.controller_object_name)
                     if item.controller_object_name else None)
        if empty_obj is None:
            item.is_selected = False
            continue
        all_members = _puppet_members_all_selected(scene, scene_manager, item, selected_names)
        ctrl_selected = empty_obj.select_get()
        if all_members and not ctrl_selected:
            empty_obj.select_set(True)
            _auto_selected_controllers.add(empty_obj.name)
            ctrl_selected = True
        elif (not all_members and ctrl_selected
              and empty_obj.name in _auto_selected_controllers):
            empty_obj.select_set(False)
            _auto_selected_controllers.discard(empty_obj.name)
            ctrl_selected = False
        if not ctrl_selected:
            _auto_selected_controllers.discard(empty_obj.name)
        item.is_selected = ctrl_selected
    
    # Update outliner selection state for other items
    for item in scene.outliner_items:
        # Skip puppets - already handled above
        if item.item_type == 'PUPPET':
            continue
        elif item.item_type == 'HETERO':
            # One ligand, or a protein's ions or water.
            from ..core.hetero_groups import row_objects
            objects = row_objects(item)
            item.is_selected = bool(objects) and all(o.name in selected_names for o in objects)
        # For domains and proteins with direct objects
        elif item.item_type in ['DOMAIN', 'PROTEIN'] and item.object_name:
            # Check if the object is selected in the viewport
            if item.object_name in selected_names:
                item.is_selected = True
            else:
                item.is_selected = False
        elif item.item_type == 'CHAIN':
            # Resolve the chain to its backing object(s) — a single object for
            # a whole chain or copy, several for a chain split into domains —
            # then treat the chain as selected only when all of them are.
            parent_molecule = scene_manager.molecules.get(item.parent_id)
            chain_objs = get_chain_objects(parent_molecule, item)
            item.is_selected = bool(chain_objs) and all(
                o.name in selected_names for o in chain_objs
            )
        elif item.item_type == 'SYMMETRY':
            from ..core.outliner_targets import resolve_target
            _, objects = resolve_target(item.parent_id, include_protein_domains=True)
            item.is_selected = bool(objects) and all(o.name in selected_names for o in objects)
        elif item.item_type in ('MEMBRANE', 'MEMBRANE_HOLE', 'DNA_RNA', 'MORPHSET', 'MORPH_MEMBER'):
            from ..core.morphsets import row_object
            obj = row_object(scene, item)
            item.is_selected = bool(obj and obj.name in selected_names)
        else:
            # For other items without objects, deselect
            item.is_selected = False

    _keep_hidden_ticks(scene, before)

    # Update all reference items to match their originals
    # This is a one-way sync from original to reference only
    for item in scene.outliner_items:
        if "_ref_" in item.item_id and item.reference_target_id:
            # Find the original item
            for orig_item in scene.outliner_items:
                if orig_item.item_id == item.reference_target_id:
                    item.is_selected = orig_item.is_selected
                    break
    
    # Puppets no longer cascade their selection to members
    # The puppet checkbox only controls the Empty controller
    
    # Update UI - force redraw to show checkbox changes
    for area in bpy.context.screen.areas:
        if area.type in ['PROPERTIES', 'VIEW_3D']:
            area.tag_redraw()
    
    # Also force region redraw
    if bpy.context.region:
        bpy.context.region.tag_redraw()


def sync_outliner_to_blender_selection(context, item_id):
    """Sync outliner selection to Blender objects.

    Called when user clicks on an outliner checkbox to propagate the selection
    change to Blender's viewport.
    """
    global _update_in_progress

    # Prevent recursive updates
    if _update_in_progress:
        return

    _update_in_progress = True
    try:
        scene = context.scene
        scene_manager = ProteinBlenderScene.get_instance()
        
        # Check if this is a reference item and get the actual item ID
        actual_item_id = item_id
        if "_ref_" in item_id:
            # Find the reference item to get the actual ID
            for ref_item in scene.outliner_items:
                if ref_item.item_id == item_id and ref_item.reference_target_id:
                    actual_item_id = ref_item.reference_target_id
                    break
        
        # Find the item
        item = None
        for outliner_item in scene.outliner_items:
            if outliner_item.item_id == actual_item_id:
                item = outliner_item
                break
        
        if not item:
            return
        
        # Handle selection based on item type
        if item.item_type == 'PROTEIN':
            # Select/deselect protein and all its domains
            molecule = scene_manager.molecules.get(item_id)
            if molecule and molecule.object:
                molecule.object.select_set(item.is_selected)
                
                # Update all domains
                for domain in molecule.domains.values():
                    if domain.object:
                        try:
                            # Check if object is still valid before accessing it
                            domain.object.name  # This will raise ReferenceError if invalid
                            domain.object.select_set(item.is_selected)
                        except ReferenceError:
                            # Object has been removed, try to refresh from name
                            if hasattr(domain, 'object_name') and domain.object_name:
                                fresh_obj = bpy.data.objects.get(domain.object_name)
                                if fresh_obj:
                                    domain.object = fresh_obj
                                    fresh_obj.select_set(item.is_selected)
                
                # Make protein the active object if selected
                if item.is_selected:
                    context.view_layer.objects.active = molecule.object
                    
        elif item.item_type == 'HETERO':
            # One ligand, all of them, the ions or the water
            from ..core.hetero_groups import row_objects
            objects = [o for o in row_objects(item) if o.name in context.view_layer.objects]
            for obj in objects:
                obj.select_set(item.is_selected)
            if objects and item.is_selected:
                context.view_layer.objects.active = objects[0]

        elif item.item_type == 'DOMAIN':
            # Select/deselect just the domain
            if item.object_name:
                obj = bpy.data.objects.get(item.object_name)
                if obj:
                    obj.select_set(item.is_selected)
                    
                    # Make domain the active object if selected
                    if item.is_selected:
                        context.view_layer.objects.active = obj
                        
        elif item.item_type == 'CHAIN':
            # Runs only when the user explicitly clicks a chain checkbox.
            # Resolve the chain to its backing object(s): a single object for a
            # whole chain or a copy, or every domain object once the chain has
            # been split. (The chain-index vs. chain-letter mismatch this used
            # to get wrong is now handled inside get_chain_objects.)
            parent_molecule = scene_manager.molecules.get(item.parent_id)
            chain_objs = get_chain_objects(parent_molecule, item)

            active_set = False
            for obj in chain_objs:
                obj.select_set(item.is_selected)
                if item.is_selected and not active_set:
                    context.view_layer.objects.active = obj
                    active_set = True

            # Keep the chain's domain checkboxes in sync (split chains).
            selected_obj_names = {o.name for o in chain_objs}
            for domain_item in scene.outliner_items:
                if (domain_item.item_type == 'DOMAIN'
                        and domain_item.parent_id == item.item_id
                        and domain_item.object_name in selected_obj_names):
                    domain_item.is_selected = item.is_selected
        
        elif item.item_type == 'PUPPET':
            # Select/deselect the puppet's Empty controller if it exists
            puppet_item = item
            if puppet_item.controller_object_name:
                empty_obj = bpy.data.objects.get(puppet_item.controller_object_name)
                if empty_obj:
                    empty_obj.select_set(item.is_selected)

                    # Make Empty the active object if selected
                    if item.is_selected:
                        context.view_layer.objects.active = empty_obj

            # Don't cascade to members - puppet checkbox only controls the controller

        elif item.item_type == 'SYMMETRY':
            from ..core.outliner_targets import resolve_target
            _, objects = resolve_target(item.parent_id, include_protein_domains=True)
            for obj in objects:
                obj.select_set(item.is_selected)
            if objects and item.is_selected:
                context.view_layer.objects.active = objects[0]
        elif item.item_type in ('MEMBRANE', 'MEMBRANE_HOLE', 'DNA_RNA', 'MORPHSET', 'MORPH_MEMBER'):
            # Single-object rows. Select / deselect that object and, when
            # selecting, make it active. The Membrane Builder and DNA/RNA
            # Builder panels both key off active_object (the DNA panel via its
            # active-object msgbus sync), so this also flips them into edit mode
            # for the selected item.
            if item.object_name:
                from ..core.morphsets import row_object
                root = row_object(context.scene, item)
                if root:
                    root.select_set(item.is_selected)
                    if item.is_selected:
                        context.view_layer.objects.active = root
            return

    finally:
        _update_in_progress = False


def update_outliner_selection_display(context):
    """Update outliner to show current selection state"""
    # Force redraw of properties panel
    for area in context.screen.areas:
        if area.type == 'PROPERTIES':
            area.tag_redraw()


def _dock_edit_active(scene):
    """True while the scene is in transactional Dock Edit Mode."""
    return bool(getattr(getattr(scene, "pb_dock_edit", None), "active", False))


def _redirect_dock_selection():
    """Let Dock Edit map a viewport pick onto its logical controller/member.

    Lazily imported and fully guarded: ``docking.redirect_selection`` may not
    exist yet (older builds) or may fail - neither may break selection sync.
    Returns True when the redirect ran (the selection may have changed).
    """
    try:
        from ..agent_sim import docking
    except Exception:
        return False
    redirect = getattr(docking, "redirect_selection", None)
    if redirect is None:
        return False
    try:
        redirect(bpy.context)
        return True
    except Exception as e:
        print(f"[ProteinBlender] dock selection redirect failed: {e}")
        return False


def _selection_key(view_layer):
    selected = tuple(sorted(o.name for o in view_layer.objects if o.select_get()))
    active = view_layer.objects.active
    return (selected, active.name if active else None)


def _selection_poll():
    """Mirror the viewport selection into the outliner checkboxes.

    Runs on a short repeating timer because Blender has no reliable selection
    event (see module docstring). Cheap when nothing changed: build a key from
    the selected-object names + active object and compare to the last one; only
    do real work on an actual change.

    While Dock Edit is active the poll runs every 0.05 s and routes each
    selection change through ``docking.redirect_selection`` first, so a click
    on a protected member is mapped to its controller before G / R starts.
    """
    global _last_selection_key, _update_pending
    interval = _POLL_INTERVAL
    try:
        scene = getattr(bpy.context, "scene", None)
        dock_active = _dock_edit_active(scene)
        if dock_active:
            interval = _DOCK_POLL_INTERVAL
        if _update_in_progress or _update_pending:
            return interval
        view_layer = getattr(bpy.context, "view_layer", None)
        if view_layer is None:
            return interval
        key = _selection_key(view_layer)
        if key != _last_selection_key:
            if dock_active and _redirect_dock_selection():
                # The redirect may have replaced the selection; remember the
                # result so the next tick does not treat it as a new pick.
                key = _selection_key(view_layer)
            _last_selection_key = key
            update_outliner_from_blender_selection()
    except Exception as e:
        # Don't let a transient error kill the timer (returning the interval
        # keeps it alive), but surface it so sync failures aren't silent.
        print(f"[ProteinBlender] selection poll error: {e}")
    return interval  # reschedule


@persistent
def on_load_post(dummy):
    """Handler for file load to refresh subscriptions. Persistent: Blender
    drops any other handler when a file is opened."""
    global _last_selection_key
    _last_selection_key = None  # force a resync against the freshly loaded file
    _auto_selected_controllers.clear()
    refresh_object_subscriptions()


def _delayed_init():
    """Delayed initialization to run after Blender is fully loaded."""
    refresh_object_subscriptions()
    return None  # Stop the timer


def register():
    """Register selection sync: msgbus (best-effort) + the reliable poll timer."""
    # Clear any existing handlers
    clear_selection_handlers()

    # Best-effort msgbus subscriptions (fast path where supported)
    refresh_object_subscriptions()
    bpy.app.timers.register(_delayed_init, first_interval=0.1, persistent=False)

    # Reliable viewport -> outliner sync: poll the selection on a timer
    if not bpy.app.timers.is_registered(_selection_poll):
        bpy.app.timers.register(_selection_poll, first_interval=_POLL_INTERVAL,
                                persistent=True)

    # Register load handler to refresh subscriptions after file load
    if on_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(on_load_post)

    # The molecular undo signature must be taken in undo_pre / redo_pre, or
    # the Brain Editor undo fast path never has a "before" state to compare
    # (it then safely falls back to a full resync). Idempotent.
    try:
        from ..utils import scene_manager
        scene_manager.register_undo_pre_handlers()
    except Exception as e:
        print(f"[ProteinBlender] could not register undo_pre handlers: {e}")


def unregister():
    """Unregister all selection sync handlers."""
    # Clear msgbus subscriptions
    clear_selection_handlers()

    # Stop the poll timer
    if bpy.app.timers.is_registered(_selection_poll):
        bpy.app.timers.unregister(_selection_poll)

    # Remove load handler
    if on_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(on_load_post)

    try:
        from ..utils import scene_manager
        scene_manager.unregister_undo_pre_handlers()
    except Exception as e:
        print(f"[ProteinBlender] could not unregister undo_pre handlers: {e}")
