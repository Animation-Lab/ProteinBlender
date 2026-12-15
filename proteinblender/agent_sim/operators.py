"""All ``pb_sim.*`` Blender operators for ProteinBlender Agent Simulation.

NOTE: Postponed annotations are intentionally omitted because Blender RNA
property annotations must evaluate immediately at class registration time.
Every ``Operator`` subclass defined here MUST be listed in ``CLASSES``.
"""

import json
import logging
import math

import bpy
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, IntProperty, StringProperty
from bpy.types import Operator, PropertyGroup
from mathutils import Vector

from . import bake, docking, geometry
from ..core import pose_colors

logger = logging.getLogger(__name__)

BOX_TAG = "pb_agent_sim_box"


# ---------------------------------------------------------------------------
# Internal helpers shared across operators
# ---------------------------------------------------------------------------

def _all_scene_puppets(scene):
    return [
        it for it in getattr(scene, "outliner_items", ())
        if it.item_type == "PUPPET" and it.item_id != "puppets_separator"
    ]


def _selected_scene_puppets(context):
    scene = context.scene
    puppets = _all_scene_puppets(scene)
    if not puppets:
        return []

    selected = []
    seen = set()
    # 1. Outliner checkboxes.
    for it in puppets:
        if it.is_selected and it.item_id not in seen:
            seen.add(it.item_id)
            selected.append(it)

    # 2. 3D Viewport selected objects (controller or member chain/domain).
    sel_names = {o.name for o in getattr(context, "selected_objects", ())}
    if sel_names:
        for it in puppets:
            if it.item_id in seen:
                continue
            if it.controller_object_name and it.controller_object_name in sel_names:
                seen.add(it.item_id)
                selected.append(it)
                continue
            members, _o2m, _owners = geometry.resolve_puppet_drawables(context, it.item_id)
            if any(m.name in sel_names for m in members):
                seen.add(it.item_id)
                selected.append(it)
    return selected


def _ensure_free_pose_for_puppet(context, puppet_item):
    """If ``puppet_item`` has no saved poses in ``scene.pose_library``, capture a 'Free' pose."""
    scene = context.scene
    item_id = str(puppet_item.item_id)
    item_name = str(puppet_item.name)
    geometry.backfill_pose_uids(scene)
    existing = geometry.poses_for_puppet(scene, item_id)
    if existing:
        return existing[0]
    try:
        bpy.ops.proteinblender.create_pose(
            pose_name=f"{item_name} Free",
            puppet_ids=item_id,
        )
        geometry.backfill_pose_uids(scene)
        poses = geometry.poses_for_puppet(scene, item_id)
        if poses:
            return poses[-1]
    except Exception as exc:
        logger.warning("Could not auto-capture Free pose for '%s': %s", item_name, exc)
    return None


def _ensure_simulation_box(context, center_bu=None, size_nm=(24.0, 24.0, 24.0)):
    """Create or re-link the non-rendering Cube Empty Simulation Box."""
    from . import props

    scene = context.scene
    s = props.settings(scene)
    box = s.box
    if box is None or box.name not in scene.objects:
        box = bpy.data.objects.new("Simulation Box", None)
        box.empty_display_type = "CUBE"
        box.empty_display_size = 1.0
        box.hide_render = True
        box.show_name = True
        box[BOX_TAG] = True
        scene.collection.objects.link(box)
        s.box = box

    if center_bu is not None:
        box.location = Vector(center_bu)
    s.box_size_nm = (
        max(2.0, min(500.0, float(size_nm[0]))),
        max(2.0, min(500.0, float(size_nm[1]))),
        max(2.0, min(500.0, float(size_nm[2]))),
    )
    props.sync_box_from_props(scene)
    return box


def _fit_box_to_puppets(context, puppet_ids):
    """Compute evaluated bounds of ``puppet_ids`` and fit the Simulation Box around them."""
    from ..core import evaluated_bounds as ev_bounds

    owner_names = set()
    for pid in puppet_ids:
        _members, _o2m, owners = geometry.resolve_puppet_drawables(context, pid)
        for o in owners:
            owner_names.add(o.name)

    bounds = ev_bounds.evaluated_bounds(context, owner_names) if owner_names else None
    if bounds is not None:
        low, high = bounds
        center = (low + high) * 0.5
        extent_nm = (high - low) * geometry.NM_PER_BU
        # Generous diffusion room (~2.4x span + 6 nm padding, min 14 nm).
        side = max(14.0, float(max(extent_nm.x, extent_nm.y, extent_nm.z)) * 2.4 + 6.0)
        size_nm = (
            max(12.0, float(extent_nm.x) * 2.4 + 6.0, side * 0.75),
            max(12.0, float(extent_nm.y) * 2.4 + 6.0, side * 0.75),
            max(12.0, float(extent_nm.z) * 2.4 + 6.0, side * 0.75),
        )
    else:
        center = Vector((0.0, 0.0, 0.0))
        size_nm = (24.0, 24.0, 24.0)

    return _ensure_simulation_box(context, center_bu=center, size_nm=size_nm)


def _add_puppets_to_cast(context, puppet_items):
    """Add ``puppet_items`` to ``scene.pb_agent_sim.cast`` (skipping duplicates).

    Returns the uids of the added rows. Plain ``(item_id, name)`` values are copied
    first: creating a Free pose can rebuild the outliner, and ``s.cast.add()`` can
    reallocate the cast, so no RNA row is ever held across either.
    """
    from . import props

    scene = context.scene
    s = props.settings(scene)
    wanted = [(str(it.item_id), str(it.name)) for it in puppet_items]
    existing_pids = {
        c.puppet_id for c in s.cast if not getattr(c, "is_derived_product", False)
    }
    added = []
    for item_id, name in wanted:
        if item_id in existing_pids:
            continue
        puppet_item = geometry.find_puppet_item(scene, item_id)
        if puppet_item is not None:
            _ensure_free_pose_for_puppet(context, puppet_item)
        uid = int(props.new_uid(scene))
        row = s.cast.add()
        row.uid = uid
        row.name = name
        row.puppet_id = item_id
        row.count = 1
        row.mobility = 1.0
        row.tumbling = 1.0
        row = None
        existing_pids.add(item_id)
        added.append(uid)
    if added:
        s.cast_index = len(s.cast) - 1
    return added


def _find_cast_for_tree(scene, tree):
    from . import props

    if tree is None:
        return None
    for item in props.settings(scene).cast:
        if item.brain is not None and item.brain == tree:
            return item
    return None


def _resolve_tree_and_node(context, tree_name, node_name):
    tree = bpy.data.node_groups.get(tree_name) if tree_name else None
    if tree is None:
        try:
            from . import brain_tree
            tree = brain_tree.get_active_brain_tree(context)
        except Exception:
            tree = None
    node = tree.nodes.get(node_name) if (tree is not None and node_name) else None
    return tree, node


def _apply_pose_uid_to_templates(context, pose_uid, color_uid):
    """Apply ``pose_uid`` to live scene template puppets (used by Test on Puppet)."""
    scene = context.scene
    for idx, pose in enumerate(getattr(scene, "pose_library", ())):
        if pose.uid == pose_uid:
            bpy.ops.proteinblender.apply_pose(pose_index=idx, color_uid=color_uid)
            try:
                from ..panels import pose_library_panel
                fn = getattr(pose_library_panel, "apply_anchor_relative", None)
                if fn is not None:
                    fn(context, pose)
            except Exception:
                pass
            context.view_layer.update()
            return pose
    return None


def _brain_trees():
    return [t for t in bpy.data.node_groups if getattr(t, "bl_idname", "") == "PBBrainTree"]


def _purge_cast_uids_from_react_nodes(removed_uids, scene=None):
    """Drop ``removed_uids`` from every React node's input/output cast lists in ``scene``.

    Returns ``["tree/node", ...]`` for every node that referenced one of them.
    """
    removed = {int(u) for u in removed_uids}
    touched = []
    if not removed:
        return touched
    if scene is not None:
        from . import props
        seen_names = set()
        trees = []
        for item in props.settings(scene).cast:
            b = getattr(item, "brain", None)
            if b is not None and b.name not in seen_names:
                seen_names.add(b.name)
                trees.append(b)
    else:
        trees = _brain_trees()
    for tree in trees:
        for node in tree.nodes:
            if node.bl_idname != "PBNodeReact":
                continue
            changed = False
            for attr in ("input_cast_uids", "output_cast_uids"):
                text = getattr(node, attr, None)
                if text is None:
                    continue
                toks = [tok.strip() for tok in text.split(",") if tok.strip()]
                kept = [tok for tok in toks if not (tok.isdigit() and int(tok) in removed)]
                if len(kept) != len(toks):
                    setattr(node, attr, ",".join(kept))
                    changed = True
            if changed and hasattr(node, "split_groups_json") and not getattr(node, "output_cast_uids", ""):
                node.split_groups_json = ""
            if changed:
                touched.append(f"{tree.name}/{node.label or node.name}")
    return touched


def _refresh_outliner_and_panels(context):
    """Rebuild the PB outliner (Simulation rows) and redraw Properties after bake/clear."""
    try:
        from ..utils.scene_manager import build_outliner_hierarchy
        build_outliner_hierarchy(context)
    except Exception as exc:
        logger.debug("Outliner refresh after simulation change failed: %s", exc)
    wm = getattr(context, "window_manager", None)
    if wm is None:
        return
    for window in wm.windows:
        if window.screen is None:
            continue
        for area in window.screen.areas:
            if area.type in {"PROPERTIES", "VIEW_3D", "OUTLINER"}:
                area.tag_redraw()


def _resolve_dock_partner(scene, anchor_pid, pose, node, explicit=""):
    """Unified partner resolution matching ``PBNodeProximity`` (pose order before cast order)."""
    from . import brain_tree, props

    def _as_puppet(pid):
        if not pid:
            return ""
        if geometry.find_puppet_item(scene, pid) is not None:
            return pid
        if pid.isdigit():
            cast = props.cast_by_uid(scene, int(pid))
            if cast is not None:
                return str(cast.puppet_id)
        return pid

    slot = _as_puppet(explicit)
    if slot:
        return slot
    node_slot = str(getattr(node, "partner_slot", "") or "") if node is not None else ""
    resolver = getattr(brain_tree, "resolve_dock_partner", None)
    if resolver is not None:
        try:
            found = resolver(scene, anchor_pid, pose, node_slot)
            found = _as_puppet(str(found or ""))
            if found and found != anchor_pid:
                return found
        except Exception as exc:
            logger.debug("brain_tree.resolve_dock_partner failed: %s", exc)
    if node_slot:
        found = _as_puppet(node_slot)
        if found and found != anchor_pid:
            return found
    if node is not None:
        legacy = getattr(brain_tree, "resolve_partner_slot", None)
        if legacy is not None:
            try:
                found = _as_puppet(str(legacy(scene, node, pose) or ""))
                if found and found != anchor_pid:
                    return found
            except Exception:
                pass
    if pose is not None:
        for pid in (pose.puppet_ids or "").split(","):
            pid = pid.strip()
            if pid and pid != anchor_pid and geometry.find_puppet_item(scene, pid) is not None:
                return pid
    for item in props.settings(scene).cast:
        if not item.is_derived_product and item.puppet_id and item.puppet_id != anchor_pid:
            return str(item.puppet_id)
    return ""


TEST_SNAPSHOT_KEY = "pb_sim_test_puppet_snapshot"


def _snapshot_puppet_transforms(context, puppet_id):
    """Capture the transforms and appearance that Test on Puppet can change."""
    scene = context.scene
    objs = []
    ctrl = geometry.find_puppet_controller(scene, puppet_id)
    if ctrl is not None:
        objs.append(ctrl)
    members, _o2m, owners = geometry.resolve_puppet_drawables(context, puppet_id)
    seen = {o.name for o in objs}
    for o in list(members) + list(owners):
        if o.name not in seen:
            seen.add(o.name)
            objs.append(o)
    return [
        {
            "name": o.name,
            "appearance": pose_colors.snapshot_appearance(o),
            "matrix_basis": [[float(o.matrix_basis[r][c]) for c in range(4)] for r in range(4)],
            "matrix_parent_inverse": [[float(o.matrix_parent_inverse[r][c]) for c in range(4)] for r in range(4)],
        }
        for o in objs
    ]


def _restore_puppet_transforms(context, records):
    from mathutils import Matrix

    for rec in records or ():
        obj = bpy.data.objects.get(rec.get("name", ""))
        if obj is None:
            continue
        if rec.get("matrix_parent_inverse"):
            obj.matrix_parent_inverse = Matrix(rec["matrix_parent_inverse"])
        if rec.get("matrix_basis"):
            obj.matrix_basis = Matrix(rec["matrix_basis"])
        if rec.get("appearance"):
            pose_colors.restore_appearance(obj, rec["appearance"])
    from ..core.outliner_colors import sync_outliner_colors
    sync_outliner_colors(context)
    try:
        context.view_layer.update()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 1. Create / Cast / Workspace Operators
# ---------------------------------------------------------------------------

class PB_SimCreatePuppetChoice(PropertyGroup):
    """One puppet checkbox row inside the Create Agent Simulation dialog."""
    puppet_id: StringProperty(name="Puppet ID", default="")
    name: StringProperty(name="Puppet", default="")
    include: BoolProperty(
        name="Include",
        description="Include this puppet in the new Agent Simulation",
        default=True,
    )


class PB_OT_sim_create_simulation(Operator):
    """Initialize an Agent Simulation box and cast (or load a worked example)"""
    bl_idname = "pb_sim.create_simulation"
    bl_label = "Create Agent Simulation"
    bl_description = "Choose puppets to include in a new Simulation Box or load a worked example"
    bl_options = {'REGISTER', 'UNDO'}

    example: EnumProperty(
        name="Start From",
        description="Use current scene puppets or load a ready-to-run worked example",
        items=[
            ("SCENE", "Current Scene Puppets", "Use puppets already in this scene"),
            ("ADK", "Example: Adenylate Kinase (Open/Closed)", "2-state conformational switching (4AKE/1AKE)"),
            ("EFTU", "Example: EF-Tu / EF-Ts (Dock & Release)", "Hinged domain binding and release (1EFU/1EFC)"),
            ("ECORV", "Example: EcoRV + DNA (Enzyme Cleavage)", "Full cleavage cycle with React (Split) (1RVA/1RVC)"),
        ],
        default="SCENE",
        options={'SKIP_SAVE'},
    )
    puppets: CollectionProperty(
        type=PB_SimCreatePuppetChoice,
        name="Puppets",
        description="Scene puppets to include in the simulation cast",
        options={'SKIP_SAVE'},
    )

    def _populate_puppets(self, scene):
        self.puppets.clear()
        for it in _all_scene_puppets(scene):
            row = self.puppets.add()
            row.puppet_id = str(it.item_id)
            row.name = str(it.name)
            row.include = True

    def invoke(self, context, event):
        self._populate_puppets(context.scene)
        if bpy.app.background:
            return self.execute(context)
        return context.window_manager.invoke_props_dialog(self, width=360)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "example")
        if self.example == "SCENE":
            box = layout.box()
            if len(self.puppets):
                included = sum(1 for row in self.puppets if row.include)
                box.label(
                    text=f"Include Puppets ({included}/{len(self.puppets)}):",
                    icon='ARMATURE_DATA',
                )
                col = box.column(align=True)
                for row in self.puppets:
                    col.prop(row, "include", text=row.name)
                if included == 0:
                    box.label(
                        text="No puppets checked - an empty box will be created.",
                        icon='INFO',
                    )
            else:
                box.label(
                    text="No puppets in scene yet - an empty box will be created.",
                    icon='INFO',
                )

    def execute(self, context):
        from . import props

        if self.example != "SCENE":
            from . import examples
            try:
                msg = examples.load_example(context, self.example)
            except Exception as exc:
                self.report({'ERROR'}, f"Could not load example '{self.example}': {exc}")
                return {'CANCELLED'}
            self.report({'INFO'}, msg)
            return {'FINISHED'}

        scene = context.scene
        s = props.settings(scene)
        all_puppets = _all_scene_puppets(scene)
        if len(self.puppets):
            by_id = {str(it.item_id): it for it in all_puppets}
            chosen = [
                by_id[row.puppet_id]
                for row in self.puppets
                if row.include and row.puppet_id in by_id
            ]
        else:
            chosen = list(all_puppets)
        chosen_ids = [str(it.item_id) for it in chosen]

        _add_puppets_to_cast(context, chosen)
        _fit_box_to_puppets(context, chosen_ids)
        s.created = True

        self.report(
            {'INFO'},
            f"Created Agent Simulation with {len(s.cast)} cast member(s)",
        )
        return {'FINISHED'}


class PB_OT_sim_add_selected_puppets(Operator):
    """Add currently selected puppets to the simulation cast"""
    bl_idname = "pb_sim.add_selected_puppets"
    bl_label = "Add Selected Puppets"
    bl_description = "Add selected puppets to the simulation cast (captures a Free pose if needed)"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        from . import props

        scene = context.scene
        s = props.settings(scene)
        selected = _selected_scene_puppets(context)
        if not selected:
            # Convenience fallback: if only one puppet isn't in cast yet, add it.
            existing = {c.puppet_id for c in s.cast if not c.is_derived_product}
            remaining = [p for p in _all_scene_puppets(scene) if p.item_id not in existing]
            if len(remaining) == 1:
                selected = remaining
            else:
                self.report({'WARNING'}, "Select one or more puppets in the Outliner or 3D Viewport.")
                return {'CANCELLED'}

        added = _add_puppets_to_cast(context, selected)
        if not added:
            self.report({'INFO'}, "Selected puppet(s) are already in the cast.")
            return {'FINISHED'}

        s.created = True
        if s.box is None or s.box.name not in scene.objects:
            _fit_box_to_puppets(context, [c.puppet_id for c in s.cast if not c.is_derived_product])

        self.report({'INFO'}, f"Added {len(added)} puppet(s) to simulation cast.")
        return {'FINISHED'}


class PB_OT_sim_remove_cast(Operator):
    """Remove an agent type from the simulation cast"""
    bl_idname = "pb_sim.remove_cast"
    bl_label = "Remove Cast Member"
    bl_description = "Remove this puppet from the simulation cast"
    bl_options = {'REGISTER', 'UNDO'}

    cast_uid: IntProperty(name="Cast UID", default=0)

    def execute(self, context):
        from . import props

        scene = context.scene
        s = props.settings(scene)
        target_uid = int(self.cast_uid)
        if target_uid <= 0 and 0 <= s.cast_index < len(s.cast):
            target_uid = int(s.cast[s.cast_index].uid)

        removed_name = ""
        removed_uids = set()
        # Remove derived products referencing target_uid first, then target itself.
        for idx in range(len(s.cast) - 1, -1, -1):
            row = s.cast[idx]
            if row.uid == target_uid:
                removed_name = str(row.name)
                removed_uids.add(int(row.uid))
                s.cast.remove(idx)
            elif getattr(row, "is_derived_product", False) and row.source_cast_uid == target_uid:
                removed_uids.add(int(row.uid))
                s.cast.remove(idx)

        if not removed_name:
            self.report({'WARNING'}, "Cast member not found.")
            return {'CANCELLED'}

        touched = _purge_cast_uids_from_react_nodes(removed_uids, scene=scene)
        s.cast_index = max(0, min(s.cast_index, len(s.cast) - 1))
        if touched:
            self.report(
                {'WARNING'},
                f"Removed '{removed_name}'; cleared it from {len(touched)} React node(s): "
                + ", ".join(touched[:4]) + (" ..." if len(touched) > 4 else ""),
            )
        else:
            self.report({'INFO'}, f"Removed '{removed_name}' from simulation cast.")
        return {'FINISHED'}


class PB_OT_sim_edit_brain(Operator):
    """Create (if needed) and open this cast member's Brain in the Agent Brains workspace"""
    bl_idname = "pb_sim.edit_brain"
    bl_label = "Edit Brain"
    bl_description = "Open this puppet's decision tree in the Agent Brains workspace"
    bl_options = {'REGISTER', 'UNDO'}

    cast_uid: IntProperty(name="Cast UID", default=0)

    def execute(self, context):
        from . import brain_tree, props, workspace

        scene = context.scene
        s = props.settings(scene)
        item = props.cast_by_uid(scene, self.cast_uid)
        if item is None and 0 <= s.cast_index < len(s.cast):
            item = s.cast[s.cast_index]
        if item is None:
            self.report({'WARNING'}, "No cast member selected.")
            return {'CANCELLED'}

        if item.brain is None:
            item.brain = brain_tree.create_default_brain(scene, item, populate_poses=True)

        workspace.open_agent_brains_workspace(context, item.brain)
        return {'FINISHED'}


class PB_OT_sim_open_brain_editor(Operator):
    """Switch to the Agent Brains 4-editor workspace"""
    bl_idname = "pb_sim.open_brain_editor"
    bl_label = "Open Brain Editor"
    bl_description = "Open the Agent Brains workspace"
    bl_options = {'REGISTER'}

    def execute(self, context):
        from . import brain_tree, props, workspace

        scene = context.scene
        s = props.settings(scene)
        tree = None
        if 0 <= s.cast_index < len(s.cast):
            item = s.cast[s.cast_index]
            if item.brain is not None:
                tree = item.brain
        if tree is None:
            for item in s.cast:
                if item.brain is not None:
                    tree = item.brain
                    break
        if tree is None and len(s.cast) > 0:
            first = next((c for c in s.cast if not c.is_derived_product), s.cast[0])
            first.brain = brain_tree.create_default_brain(scene, first, populate_poses=True)
            tree = first.brain

        workspace.open_agent_brains_workspace(context, tree)
        return {'FINISHED'}


class PB_OT_sim_return_to_pb_workspace(Operator):
    """Return from Agent Brains to the main Protein Blender workspace"""
    bl_idname = "pb_sim.return_to_pb_workspace"
    bl_label = "Back to Protein Blender"
    bl_description = "Switch back to the Protein Blender workspace"
    bl_options = {'REGISTER'}

    def execute(self, context):
        from . import workspace

        workspace.return_to_protein_blender_workspace(context)
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# 2. Simulate / Clear / Box / Diagnostics Operators
# ---------------------------------------------------------------------------

class PB_OT_sim_simulate(Operator):
    """Run the offline simulation and store a compressed playback cache"""
    bl_idname = "pb_sim.simulate"
    bl_label = "Simulate"
    bl_description = (
        "Run deterministic Brownian + brain simulation with compressed cached "
        "playback (no keyframes in Dope Sheet; use Bake Keyframes when needed)"
    )
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        from . import props

        try:
            bake.simulate(context)
        except Exception as exc:
            logger.exception("Agent simulation failed")
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}

        s = props.settings(context.scene)
        _refresh_outliner_and_panels(context)
        self.report({'INFO'}, f"Simulation ready: {s.summary}")
        return {'FINISHED'}


class PB_OT_sim_bake_keyframes(Operator):
    """Write native Blender keyframes from the cached simulation trajectory"""
    bl_idname = "pb_sim.bake_keyframes"
    bl_label = "Bake Keyframes"
    bl_description = (
        "Write native Blender Actions from the cached simulation for motion "
        "blur, Graph Editor edits, or standalone .blend export"
    )
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        from . import cache

        try:
            count = cache.bake_keyframes(context.scene)
        except Exception as exc:
            logger.exception("Failed to bake simulation keyframes")
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}

        _refresh_outliner_and_panels(context)
        self.report({'INFO'}, f"Baked simulation into {count} Action(s).")
        return {'FINISHED'}


class PB_OT_sim_unbake_keyframes(Operator):
    """Remove baked simulation Actions and return to compressed cached playback"""
    bl_idname = "pb_sim.unbake_keyframes"
    bl_label = "Remove Keyframes"
    bl_description = (
        "Remove baked simulation Actions and play back from the compressed "
        "cache to keep the Dope Sheet clean and the .blend file small"
    )
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        from . import cache

        try:
            removed = cache.unbake_keyframes(context.scene)
        except Exception as exc:
            logger.exception("Failed to remove baked simulation keyframes")
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}

        _refresh_outliner_and_panels(context)
        self.report({'INFO'}, f"Removed {removed} simulation Action(s); using cached playback.")
        return {'FINISHED'}


class PB_OT_sim_clear(Operator):
    """Remove simulation copies, cache, and actions and restore hidden template originals"""
    bl_idname = "pb_sim.clear"
    bl_label = "Clear Simulation"
    bl_description = "Delete simulation copies, cache, and actions and restore hidden originals"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        bake.clear(context.scene)
        _refresh_outliner_and_panels(context)
        self.report({'INFO'}, "Cleared simulation and restored originals.")
        return {'FINISHED'}


class PB_OT_sim_box_action(Operator):
    """Fit or position the Simulation Box, or preview Frame-1 agent placement"""
    bl_idname = "pb_sim.box_action"
    bl_label = "Simulation Box Action"
    bl_description = "Fit Simulation Box to selection, camera, or membrane, or preview packing"
    bl_options = {'REGISTER', 'UNDO'}

    action: EnumProperty(
        name="Action",
        items=[
            ("FIT_SELECTION", "Fit to Selection", "Fit the box around selected or cast puppets"),
            ("FIT_CAMERA", "Fit to Camera", "Center and size the box inside the active camera view"),
            ("SIT_ON_MEMBRANE", "Sit on Membrane", "Rest the box directly atop a ProteinBlender membrane"),
            ("PREVIEW_PLACEMENT", "Preview Placement", "Show Frame-1 packing, molarity, and fill check"),
        ],
        default="FIT_SELECTION",
    )

    def execute(self, context):
        from . import props

        scene = context.scene
        s = props.settings(scene)

        if self.action == "FIT_SELECTION":
            sel = _selected_scene_puppets(context)
            pids = [it.item_id for it in sel]
            if not pids:
                pids = [c.puppet_id for c in s.cast if not c.is_derived_product and c.puppet_id]
            _fit_box_to_puppets(context, pids)
            self.report({'INFO'}, "Fitted Simulation Box to puppets.")
            return {'FINISHED'}

        if self.action == "FIT_CAMERA":
            cam = scene.camera
            if cam is not None and cam.type == "CAMERA":
                mw = cam.matrix_world
                forward = (mw.to_quaternion() @ Vector((0.0, 0.0, -1.0))).normalized()
                dist = float(getattr(cam.data.dof, "focus_distance", 0.0) or 0.0)
                if dist <= 0.1:
                    dist = max(1.5, (mw.to_translation() - (s.box.location if s.box else Vector())).length)
                center = mw.to_translation() + forward * dist
                fov = float(getattr(cam.data, "angle", math.radians(40.0)))
                span_bu = max(0.8, 2.0 * dist * math.tan(fov * 0.5) * 0.65)
                span_nm = span_bu * geometry.NM_PER_BU
                _ensure_simulation_box(context, center_bu=center, size_nm=(span_nm, span_nm, span_nm))
                self.report({'INFO'}, f"Fitted Simulation Box to camera '{cam.name}'.")
                return {'FINISHED'}

            # Fallback to active 3D viewport region if no scene camera.
            r3d = getattr(getattr(context, "space_data", None), "region_3d", None)
            if r3d is not None:
                center = r3d.view_location.copy()
                span_nm = max(12.0, float(r3d.view_distance) * 0.55 * geometry.NM_PER_BU)
                _ensure_simulation_box(context, center_bu=center, size_nm=(span_nm, span_nm, span_nm))
                self.report({'INFO'}, "Fitted Simulation Box to 3D viewport view.")
                return {'FINISHED'}

            self.report({'WARNING'}, "No active camera or 3D viewport found.")
            return {'CANCELLED'}

        if self.action == "SIT_ON_MEMBRANE":
            membranes = [o for o in scene.objects if o.get("pb_is_membrane")]
            if not membranes:
                self.report({'WARNING'}, "No ProteinBlender membrane found in the scene.")
                return {'CANCELLED'}
            mem = membranes[0]
            from ..core import evaluated_bounds as ev_bounds
            bounds = ev_bounds.evaluated_bounds(context, {mem.name})
            if bounds is None:
                corners = [mem.matrix_world @ Vector(c) for c in mem.bound_box]
                low = Vector((min(p.x for p in corners), min(p.y for p in corners), min(p.z for p in corners)))
                high = Vector((max(p.x for p in corners), max(p.y for p in corners), max(p.z for p in corners)))
            else:
                low, high = bounds
            ext_nm = (high - low) * geometry.NM_PER_BU
            sx = max(8.0, float(ext_nm.x) * 0.9)
            sy = max(8.0, float(ext_nm.y) * 0.9)
            sz = float(s.box_size_nm[2]) if s.box is not None else max(12.0, min(sx, sy))
            center = Vector((
                (low.x + high.x) * 0.5,
                (low.y + high.y) * 0.5,
                high.z + (sz * 0.5 * geometry.BU_PER_NM),
            ))
            _ensure_simulation_box(context, center_bu=center, size_nm=(sx, sy, sz))
            self.report({'INFO'}, f"Placed Simulation Box atop membrane '{mem.name}'.")
            return {'FINISHED'}

        if self.action == "PREVIEW_PLACEMENT":
            try:
                ok, summary = bake.preview_placement(context)
            except Exception as exc:
                self.report({'ERROR'}, f"Placement preview failed: {exc}")
                return {'CANCELLED'}
            self.report({'INFO'} if ok else {'WARNING'}, summary)
            return {'FINISHED'}

        return {'CANCELLED'}


class PB_OT_sim_estimate_wait(Operator):
    """Run a fast Monte Carlo estimate of encounter wait time and settle feasibility"""
    bl_idname = "pb_sim.estimate_wait"
    bl_label = "Estimate Wait"
    bl_description = "Estimate median encounter wait time and dock settle success rate"
    bl_options = {'REGISTER'}

    # Bounded budget so the estimate stays interactive on the UI thread.
    trials: IntProperty(name="Replicates", default=6, min=1, max=32)
    max_frames: IntProperty(name="Frame Budget", default=400, min=10, max=5000)

    def execute(self, context):
        from . import engine

        try:
            config, meta = bake.build_sim_config(context)
        except Exception as exc:
            self.report({'ERROR'}, f"Cannot build simulation config: {exc}")
            return {'CANCELLED'}

        trials = int(self.trials)
        max_frames = int(self.max_frames)
        try:
            est = engine.estimate_wait(config, trials=trials, max_frames=max_frames)
            parts = []
            if isinstance(est, dict):
                med_frames = est.get("median_wait_frames")
                med_ns = est.get("median_wait_ns")
                hit_frac = float(est.get("hit_fraction", 0.0) or 0.0)
                if med_frames is not None and math.isfinite(float(med_frames)):
                    if med_ns is None or not math.isfinite(float(med_ns)):
                        med_ns = float(med_frames) * float(config.ns_per_frame)
                    parts.append(
                        f"Median encounter: {float(med_frames):.0f} frames ({float(med_ns):.1f} ns)"
                    )
                elif est.get("message"):
                    parts.append(str(est["message"]))
                else:
                    parts.append(f"No encounter within {max_frames} frames")
                parts.append(f"hit rate {hit_frac * 100.0:.0f}% of {trials} replicates")
            else:
                parts.append(str(est))

            for dock_id in config.docks:
                try:
                    rate = float(engine.probe_settle_feasibility(config, dock_id, samples=60))
                    parts.append(f"settle succeeds {rate * 100.0:.0f}%")
                except Exception:
                    pass

            self.report({'INFO'}, " • ".join(parts))
            return {'FINISHED'}
        except Exception as exc:
            self.report({'ERROR'}, f"Wait estimate failed: {exc}")
            return {'CANCELLED'}
        finally:
            geometry.release_frozen_datablocks(meta["frozen_datablocks"])


# ---------------------------------------------------------------------------
# 3. Transactional 3D Dock Edit Mode & React Cut/Partition Operators
# ---------------------------------------------------------------------------

class PB_OT_sim_dock_enter(Operator):
    """Enter transactional real-template 3D Dock Edit Mode from a Proximity node"""
    bl_idname = "pb_sim.dock_enter"
    bl_label = "Edit Dock in 3D"
    bl_description = "Position and test this docked complex directly on the template puppets"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: StringProperty(name="Brain Tree", default="")
    node_name: StringProperty(name="Node Name", default="")
    partner_puppet_id: StringProperty(name="Partner Puppet ID", default="", options={'SKIP_SAVE'})

    def execute(self, context):
        from . import props

        scene = context.scene
        s = props.settings(scene)
        tree, node = _resolve_tree_and_node(context, self.tree_name, self.node_name)

        anchor_cast = _find_cast_for_tree(scene, tree)
        if anchor_cast is None and 0 <= s.cast_index < len(s.cast):
            anchor_cast = s.cast[s.cast_index]
        if anchor_cast is None:
            self.report({'ERROR'}, "Could not determine anchor puppet for Dock Edit Mode.")
            return {'CANCELLED'}
        anchor_pid = str(anchor_cast.puppet_id)
        anchor_cast = None

        pose_uid = str(getattr(node, "dock_pose_uid", "") or "") if node is not None else ""
        pose = geometry.find_pose_by_uid(scene, pose_uid) if pose_uid else None
        partner_pid = _resolve_dock_partner(
            scene, anchor_pid, pose, node, explicit=str(self.partner_puppet_id or "")
        )
        if not partner_pid:
            self.report({'ERROR'}, "Add a second partner puppet to the cast before editing a dock.")
            return {'CANCELLED'}

        try:
            pose, entry_mode = docking.enter_dock_edit(
                context,
                pose_uid,
                anchor_pid,
                partner_pid,
                node=node,
            )
        except Exception as exc:
            self.report({'ERROR'}, f"Could not enter Dock Edit Mode: {exc}")
            return {'CANCELLED'}

        mode_hint = {
            "DEPOSITED": "Using deposited crystal placement",
            "EXISTING": "Editing saved dock pose",
            "MANUAL": "Move partner into dock or click Face to Face / Fit from Complex",
        }.get(entry_mode, "Editing dock")
        self.report({'INFO'}, f"Dock Edit ({pose.name if pose is not None else 'dock'}): {mode_hint}")
        return {'FINISHED'}


class PB_OT_sim_dock_action(Operator):
    """Run an action inside 3D Dock Edit Mode (align, fit, worst-case, new pose, save, cancel)"""
    bl_idname = "pb_sim.dock_action"
    bl_label = "Dock Edit Action"
    bl_description = "Adjust, test, save, or cancel the active 3D dock edit"
    bl_options = {'REGISTER', 'UNDO'}

    action: EnumProperty(
        name="Action",
        items=[
            ("FACE_TO_FACE", "Face to Face", "Bring anchor and partner facing surfaces together"),
            ("FIT_FROM_COMPLEX", "Fit from Complex", "Superpose anchor & partner onto a reference complex"),
            ("PREVIEW_WORST", "Preview Worst Case", "Toggle preview at the worst accepted offset/rotation"),
            ("NEW_POSE", "New Pose from This", "Duplicate this complex pose with partner locked"),
            ("SAVE", "Save Dock", "Save dock pose + thumbnail and restore scene"),
            ("CANCEL", "Cancel", "Revert all edits and restore scene"),
        ],
        default="SAVE",
    )
    reference_mol_id: StringProperty(name="Reference Complex", default="", options={'SKIP_SAVE'})

    def _set_header(self, context, text):
        wm = getattr(context, "window_manager", None)
        if wm is None:
            return
        for win in wm.windows:
            if win.screen is None:
                continue
            for area in win.screen.areas:
                if area.type == "VIEW_3D":
                    area.header_text_set(text)
                    area.tag_redraw()

    def _find_view3d_region(self, context, mouse_x, mouse_y):
        win = getattr(context, "window", None)
        screen = getattr(win, "screen", None) if win is not None else getattr(context, "screen", None)
        if screen is None:
            return None, None, None
        for area in screen.areas:
            if area.type != "VIEW_3D":
                continue
            space = area.spaces.active
            rv3d = getattr(space, "region_3d", None) if space is not None else None
            if rv3d is None:
                continue
            for region in area.regions:
                if region.type != "WINDOW":
                    continue
                if (region.x <= mouse_x <= region.x + region.width
                        and region.y <= mouse_y <= region.y + region.height):
                    return area, region, rv3d
        return None, None, None

    def _restore_pre_f2f(self, context):
        from . import props

        scene = context.scene
        de = props.dock_edit(scene)
        ctrl_b = geometry.find_puppet_controller(scene, de.partner_puppet_id)
        if ctrl_b is not None and getattr(self, "_pre_partner_mat", None) is not None:
            ctrl_b.matrix_world = self._pre_partner_mat.copy()
        if getattr(self, "_pre_f2f_fields", None) is not None:
            for key, val in self._pre_f2f_fields.items():
                docking._de_set(de, key, val)
        if getattr(self, "_pre_twist", None) is not None:
            docking._UPDATING_PARAMS_guarded_set(de, "twist_deg", self._pre_twist)
        if getattr(self, "_pre_gap", None) is not None:
            docking._UPDATING_PARAMS_guarded_set(de, "gap_nm", self._pre_gap)
        docking._OVERLAY_STATE["picks"] = []
        try:
            context.view_layer.update()
        except Exception:
            pass
        docking.refresh_live_diagnostics(context)

    def invoke(self, context, event):
        if self.action != "FACE_TO_FACE" or bpy.app.background:
            return self.execute(context)

        from . import props

        scene = context.scene
        de = props.dock_edit(scene)
        if not de.active:
            self.report({'ERROR'}, "Dock Edit Mode is not active.")
            return {'CANCELLED'}
        if de.lock_partner:
            self.report({'ERROR'}, "Unlock partner before aligning Face to Face.")
            return {'CANCELLED'}

        screen = getattr(context, "screen", None)
        has_v3d = screen is not None and any(a.type == "VIEW_3D" for a in screen.areas)
        if not has_v3d:
            return self.execute(context)

        ctrl_b = geometry.find_puppet_controller(scene, de.partner_puppet_id)
        if ctrl_b is None:
            self.report({'ERROR'}, "Partner controller not found.")
            return {'CANCELLED'}

        if de.previewing_worst_case:
            docking.toggle_preview_worst_case(context)

        self._pre_partner_mat = ctrl_b.matrix_world.copy()
        self._pre_twist = float(de.twist_deg)
        self._pre_gap = float(de.gap_nm)
        self._pre_f2f_fields = {
            k: docking._de_get(de, k, "")
            for k in ("f2f_anchor_local_json", "f2f_partner_local_json", "f2f_base_partner_json")
        }
        self._step = 0
        self._anchor_pick = None
        it_a = geometry.find_puppet_item(scene, de.anchor_puppet_id)
        it_b = geometry.find_puppet_item(scene, de.partner_puppet_id)
        self._anchor_name = it_a.name if it_a is not None else "Anchor"
        self._partner_name = it_b.name if it_b is not None else "Partner"
        docking._OVERLAY_STATE["picks"] = []

        self._set_header(
            context,
            f"Face to Face (1/2): Click a spot on {self._anchor_name} | Enter: auto | Esc: cancel",
        )
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        from . import props

        scene = context.scene
        de = props.dock_edit(scene)
        if not de.active:
            self._set_header(context, None)
            docking._OVERLAY_STATE["picks"] = []
            return {'CANCELLED'}

        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            self._set_header(context, None)
            self._restore_pre_f2f(context)
            self.report({'INFO'}, "Cancelled Face to Face alignment.")
            return {'CANCELLED'}

        if event.type in {'RET', 'NUMPAD_ENTER'} and event.value == 'PRESS':
            self._set_header(context, None)
            try:
                info = docking.face_to_face_align(context, anchor_pick=self._anchor_pick)
                self.report({'INFO'}, f"Aligned face-to-face ({info['status']})")
                return {'FINISHED'}
            except Exception as exc:
                self._restore_pre_f2f(context)
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            _area, region, rv3d = self._find_view3d_region(context, event.mouse_x, event.mouse_y)
            if region is None or rv3d is None:
                return {'PASS_THROUGH'}
            coord = (event.mouse_x - region.x, event.mouse_y - region.y)
            if self._step == 0:
                hit = docking.pick_puppet_point(context, region, rv3d, coord, de.anchor_puppet_id)
                if hit is None:
                    self._set_header(
                        context,
                        f"Face to Face (1/2): No surface under cursor — click directly on {self._anchor_name} | Esc: cancel",
                    )
                    return {'RUNNING_MODAL'}
                self._anchor_pick = hit
                normal_a = docking.compute_pick_normal(context, de.anchor_puppet_id, hit)
                docking._OVERLAY_STATE["picks"] = [(hit.copy(), normal_a, (0.25, 0.75, 1.0, 1.0))]
                self._step = 1
                self._set_header(
                    context,
                    f"Face to Face (2/2): Click a spot on {self._partner_name} | Enter: auto | Esc: cancel",
                )
                return {'RUNNING_MODAL'}

            hit = docking.pick_puppet_point(context, region, rv3d, coord, de.partner_puppet_id)
            if hit is None:
                self._set_header(
                    context,
                    f"Face to Face (2/2): No surface under cursor — click directly on {self._partner_name} | Esc: cancel",
                )
                return {'RUNNING_MODAL'}
            self._set_header(context, None)
            try:
                info = docking.face_to_face_align(
                    context, anchor_pick=self._anchor_pick, partner_pick=hit
                )
                self.report({'INFO'}, f"Aligned face-to-face ({info['status']})")
                return {'FINISHED'}
            except Exception as exc:
                self._restore_pre_f2f(context)
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}

        if event.type in {
            'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE', 'TRACKPADPAN', 'TRACKPADZOOM',
            'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE',
            'LEFT_SHIFT', 'RIGHT_SHIFT', 'LEFT_ALT', 'RIGHT_ALT', 'LEFT_CTRL', 'RIGHT_CTRL',
            'NUMPAD_1', 'NUMPAD_2', 'NUMPAD_3', 'NUMPAD_4', 'NUMPAD_5',
            'NUMPAD_6', 'NUMPAD_7', 'NUMPAD_8', 'NUMPAD_9', 'NUMPAD_0', 'NUMPAD_PERIOD',
        }:
            return {'PASS_THROUGH'}
        return {'RUNNING_MODAL'}

    def execute(self, context):
        try:
            if self.action == "FACE_TO_FACE":
                info = docking.face_to_face_align(context)
                self.report({'INFO'}, f"Aligned face-to-face ({info['status']})")
            elif self.action == "FIT_FROM_COMPLEX":
                fit = docking.fit_from_complex(context, reference_mol_id=self.reference_mol_id)
                rmsd_txt = f", RMSD {fit.rmsd:.2f} A" if getattr(fit, "rmsd", None) is not None else ""
                self.report({'INFO'}, f"Fitted from complex via {fit.method}{rmsd_txt}")
            elif self.action == "PREVIEW_WORST":
                on = docking.toggle_preview_worst_case(context)
                self.report({'INFO'}, "Showing worst-case tolerance boundary" if on else "Restored exact dock")
            elif self.action == "NEW_POSE":
                new_pose = docking.new_pose_from_this(context)
                self.report({'INFO'}, f"Created '{new_pose.name}' (partner locked)")
            elif self.action == "SAVE":
                pose = docking.save_dock_edit(context)
                name = pose.name if pose is not None else "dock"
                self.report({'INFO'}, f"Saved dock '{name}'")
            elif self.action == "CANCEL":
                docking.cancel_dock_edit(context)
                self.report({'INFO'}, "Cancelled Dock Edit Mode")
            else:
                return {'CANCELLED'}
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class PB_OT_sim_react_cut_partition(Operator):
    """Partition a multi-member substrate into P1 and P2 for React (Split)"""
    bl_idname = "pb_sim.react_cut_partition"
    bl_label = "Cut / Partition Substrate"
    bl_description = "Partition substrate chains/domains into two derived Split product groups"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: StringProperty(name="Brain Tree", default="")
    node_name: StringProperty(name="Node Name", default="")
    group_a_csv: StringProperty(
        name="P1 Member Indices",
        description="Comma-separated 0-based member indices for Product 1",
        default="",
    )
    group_b_csv: StringProperty(
        name="P2 Member Indices",
        description="Comma-separated 0-based member indices for Product 2",
        default="",
    )
    p1_name: StringProperty(name="Product 1 Name", default="")
    p2_name: StringProperty(name="Product 2 Name", default="")

    def _source_cast_and_members(self, context):
        from . import props

        scene = context.scene
        _tree, node = _resolve_tree_and_node(context, self.tree_name, self.node_name)
        if node is None:
            return None, None, []
        in_uids = [
            int(tok.strip()) for tok in (getattr(node, "input_cast_uids", "") or "").split(",")
            if tok.strip().isdigit()
        ]
        src_cast = props.cast_by_uid(scene, in_uids[0]) if in_uids else None
        if src_cast is None:
            try:
                from . import brain_tree
                held_fn = getattr(brain_tree, "held_partner_cast", None)
                if held_fn is not None:
                    src_cast = held_fn(scene, node)
            except Exception:
                src_cast = None
        if src_cast is None:
            return node, None, []
        members, _o2m, _owners = geometry.resolve_puppet_drawables(context, src_cast.puppet_id)
        return node, src_cast, members

    def invoke(self, context, event):
        node, src_cast, members = self._source_cast_and_members(context)
        if node is None or src_cast is None:
            self.report({'ERROR'}, "Select an input substrate cast member on the React node first.")
            return {'CANCELLED'}
        src_name = str(src_cast.name)
        src_pid = str(src_cast.puppet_id)
        src_cast = None
        if len(members) < 2:
            self.report(
                {'ERROR'},
                f"Substrate '{src_name}' needs at least 2 chains/domains to Split.",
            )
            return {'CANCELLED'}
        try:
            ga, gb = docking.suggest_split_partition(context, src_pid)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.group_a_csv = ",".join(str(i) for i in ga)
        self.group_b_csv = ",".join(str(i) for i in gb)
        self.p1_name = f"{src_name}_P1"
        self.p2_name = f"{src_name}_P2"
        if bpy.app.background:
            return self.execute(context)
        return context.window_manager.invoke_props_dialog(self, width=360)

    def draw(self, context):
        layout = self.layout
        _node, src_cast, members = self._source_cast_and_members(context)
        if src_cast is not None:
            box = layout.box()
            box.label(text=f"Substrate '{src_cast.name}' members:", icon='OUTLINER_DATA_MESH')
            for idx, m in enumerate(members):
                box.label(text=f"  [{idx}] {m.name}")
        layout.prop(self, "p1_name")
        layout.prop(self, "group_a_csv")
        layout.prop(self, "p2_name")
        layout.prop(self, "group_b_csv")

    def execute(self, context):
        node, src_cast, _members = self._source_cast_and_members(context)
        if node is None or src_cast is None:
            self.report({'ERROR'}, "React node or input substrate cast member not found.")
            return {'CANCELLED'}

        # Copy plain Python fields before partition_substrate_for_split calls s.cast.add()
        # (CollectionProperty reallocation can invalidate src_cast).
        src_name = str(src_cast.name)
        src_pid = str(src_cast.puppet_id)
        src_cast = None

        try:
            if not self.group_a_csv.strip() and not self.group_b_csv.strip():
                ga, gb = docking.suggest_split_partition(context, src_pid)
            else:
                ga = [int(x.strip()) for x in self.group_a_csv.split(",") if x.strip()]
                gb = [int(x.strip()) for x in self.group_b_csv.split(",") if x.strip()]
            p1, p2 = docking.partition_substrate_for_split(
                context,
                node,
                ga,
                gb,
                product_names=(self.p1_name, self.p2_name),
            )
            p1_name = str(p1.name) if p1 is not None else "P1"
            p2_name = str(p2.name) if p2 is not None else "P2"
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}

        self.report({'INFO'}, f"Partitioned '{src_name}' -> {p1_name} + {p2_name}")
        return {'FINISHED'}


class PB_OT_sim_pose_from_structure(Operator):
    """Create a fresh pose from the current state or by fitting domains to a reference structure"""
    bl_idname = "pb_sim.pose_from_structure"
    bl_label = "New Pose from This"
    bl_description = "Create a new pose from the current arrangement or aligned to a reference PDB/mmCIF"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: StringProperty(name="Brain Tree", default="")
    node_name: StringProperty(name="Node Name", default="")
    puppet_ids: StringProperty(name="Puppet IDs", default="", options={'SKIP_SAVE'})
    reference_mol_id: StringProperty(name="Reference Molecule", default="", options={'SKIP_SAVE'})
    pose_name: StringProperty(name="Pose Name", default="", options={'SKIP_SAVE'})
    restore_templates: BoolProperty(name="Restore Templates", default=True, options={'SKIP_SAVE'})

    def execute(self, context):
        from . import props

        scene = context.scene
        s = props.settings(scene)

        # Reference-structure alignment path (used for crystallographic conformations).
        if self.reference_mol_id:
            pids = [p.strip() for p in (self.puppet_ids or "").split(",") if p.strip()]
            if not pids:
                tree, _node = _resolve_tree_and_node(context, self.tree_name, self.node_name)
                anchor_cast = _find_cast_for_tree(scene, tree)
                if anchor_cast is None and 0 <= s.cast_index < len(s.cast):
                    anchor_cast = s.cast[s.cast_index]
                if anchor_cast is not None and anchor_cast.puppet_id:
                    pids = [str(anchor_cast.puppet_id)]
            if not pids:
                self.report({'ERROR'}, "No puppet specified for pose_from_structure.")
                return {'CANCELLED'}
            try:
                pose_uid, reports = docking.capture_pose_from_reference(
                    context,
                    pids,
                    self.reference_mol_id,
                    pose_name=self.pose_name,
                    restore_templates=bool(self.restore_templates),
                )
            except Exception as exc:
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
            pose = geometry.find_pose_by_uid(scene, pose_uid)
            pname = pose.name if pose is not None else pose_uid
            self.report(
                {'INFO'},
                f"Captured '{pname}' aligned to '{self.reference_mol_id}' ({len(reports)} member(s))",
            )
            return {'FINISHED'}

        tree, _node = _resolve_tree_and_node(context, self.tree_name, self.node_name)
        anchor_cast = _find_cast_for_tree(scene, tree)
        if anchor_cast is None and 0 <= s.cast_index < len(s.cast):
            anchor_cast = s.cast[s.cast_index]
        if anchor_cast is None:
            self.report({'WARNING'}, "No cast puppet found.")
            return {'CANCELLED'}
        anchor_pid = str(anchor_cast.puppet_id)
        anchor_name = str(anchor_cast.name)
        anchor_cast = None

        # If a second cast puppet exists, open Dock Edit Mode with a fresh complex pose.
        partner_cast = next(
            (c for c in s.cast if not c.is_derived_product and c.puppet_id != anchor_pid),
            None,
        )
        if partner_cast is not None:
            partner_pid = str(partner_cast.puppet_id)
            partner_cast = None
            try:
                pose, _mode = docking.enter_dock_edit(
                    context,
                    "",
                    anchor_pid,
                    partner_pid,
                    pose_name=self.pose_name or f"{anchor_name} Release Pose",
                )
            except Exception as exc:
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
            self.report({'INFO'}, f"Opened '{pose.name}' in Dock Edit Mode — nudge partner clear and Save.")
            return {'FINISHED'}

        # Single-puppet fallback: capture a fresh ScenePose immediately.
        bpy.ops.proteinblender.create_pose(
            pose_name=self.pose_name or f"{anchor_name} Pose {len(scene.pose_library) + 1}",
            puppet_ids=anchor_pid,
        )
        self.report({'INFO'}, f"Captured new pose for '{anchor_name}'.")
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# 4. Debugging & Brain Editor Navigation Operators
# ---------------------------------------------------------------------------

class PB_OT_sim_test_on_puppet(Operator):
    """Step real template puppets through brain branches without diffusion"""
    bl_idname = "pb_sim.test_on_puppet"
    bl_label = "Test on Puppet"
    bl_description = "Interactively step the real template puppet through brain nodes and branches"
    bl_options = {'REGISTER', 'UNDO'}

    action: EnumProperty(
        name="Step",
        items=[
            ("START", "Start", "Begin testing from the Start Pose node"),
            ("PASS", "Pass", "Follow the green Pass branch"),
            ("FAIL", "Fail", "Follow the red Fail branch"),
            ("NEXT", "Next", "Advance to the next wired node"),
            ("PLAY_SEQUENCE", "Play Sequence", "Step through all poses along the primary path"),
            ("STOP", "Stop", "Exit Test on Puppet mode"),
        ],
        default="START",
    )
    cast_uid: IntProperty(name="Cast UID", default=0)

    def _resolve_cast_and_tree(self, context):
        from . import brain_tree, props

        scene = context.scene
        s = props.settings(scene)
        uid = int(self.cast_uid) or int(s.test_puppet_cast_uid)
        item = props.cast_by_uid(scene, uid) if uid > 0 else None
        if item is None:
            tree = brain_tree.get_active_brain_tree(context)
            item = _find_cast_for_tree(scene, tree)
        if item is None and 0 <= s.cast_index < len(s.cast):
            item = s.cast[s.cast_index]
        return item, (item.brain if item is not None else None)

    def _append_log(self, s, message):
        try:
            entries = json.loads(s.test_puppet_log_json) if s.test_puppet_log_json else []
            if not isinstance(entries, list):
                entries = []
        except (ValueError, TypeError):
            entries = []
        entries.append(message)
        s.test_puppet_log_json = json.dumps(entries[-40:], separators=(",", ":"))

    def _visit_node(self, context, s, tree, node):
        s.test_puppet_node_id = getattr(node, "node_id", "") or ""
        # Highlight visited node in Brain Editor.
        for n in tree.nodes:
            n.select = (n == node)
        tree.nodes.active = node

        label = node.label or node.name
        pose_uid = getattr(node, "pose_uid", "") or ""
        if pose_uid:
            pose = _apply_pose_uid_to_templates(context, pose_uid, node.color_uid)
            p_name = pose.name if pose is not None else pose_uid
            selected = pose_colors.variant(pose, node.color_uid)
            color = selected.name if selected else "Captured" if node.color_uid == pose_colors.CAPTURED else ""
            self._append_log(s, f"Pose: {p_name} ({label})" + (f" · {color}" if color else ""))
        else:
            self._append_log(s, f"Node: {label}")

    def _ensure_snapshot(self, context, s):
        scene = context.scene
        if TEST_SNAPSHOT_KEY in scene and scene[TEST_SNAPSHOT_KEY]:
            return
        records = []
        seen = set()
        puppet_ids = {c.puppet_id for c in s.cast if not c.is_derived_product and c.puppet_id}
        # Applying a multi-puppet pose for preview also touches partners
        # that may no longer have their own entry in the cast.
        used = {n.pose_uid for c in s.cast if c.brain for n in c.brain.nodes
                if n.bl_idname == "PBNodePose" and n.pose_uid}
        for pose in scene.pose_library:
            if pose.uid in used:
                puppet_ids.update(filter(None, pose.puppet_ids.split(",")))
        for pid in sorted(puppet_ids):
            for rec in _snapshot_puppet_transforms(context, pid):
                if rec["name"] not in seen:
                    seen.add(rec["name"])
                    records.append(rec)
        scene[TEST_SNAPSHOT_KEY] = json.dumps(records, separators=(",", ":"))

    def _restore_snapshot(self, context):
        scene = context.scene
        raw = scene.get(TEST_SNAPSHOT_KEY)
        if raw:
            try:
                _restore_puppet_transforms(context, json.loads(raw))
            except (ValueError, TypeError):
                pass
        if TEST_SNAPSHOT_KEY in scene:
            del scene[TEST_SNAPSHOT_KEY]

    def _resolve_start(self, brain_tree, tree):
        resolve_fn = getattr(brain_tree, "resolve_start_node", None)
        if resolve_fn is not None:
            node = resolve_fn(tree)
            if node is not None and not getattr(node, "mute", False):
                return node
        poses = [n for n in tree.nodes if n.bl_idname == "PBNodePose" and not getattr(n, "mute", False)]
        if not poses:
            return None
        sort_fn = getattr(brain_tree, "_sort_nodes", lambda ns: sorted(ns, key=lambda n: (-n.location.y, n.location.x, n.name)))
        flagged = [n for n in poses if getattr(n, "start_here", False)]
        if flagged:
            return sort_fn(flagged)[0]
        roots = [
            n for n in poses
            if not any(
                not getattr(u, "mute", False)
                for u in (brain_tree.upstream_nodes(n) if hasattr(brain_tree, "upstream_nodes") else ())
            )
        ]
        return sort_fn(roots or poses)[0]

    def _executable_next(self, brain_tree, tree, node, branch):
        """Follow active (unmuted) outgoing edges for ``branch``; NEVER fall through Fail -> Pass."""
        if node is None or getattr(node, "mute", False):
            return []

        branch = (branch or "NEXT").upper()
        sort_fn = getattr(
            brain_tree,
            "_sort_nodes",
            lambda ns: sorted(ns, key=lambda n: (-n.location.y, n.location.x, n.name)),
        )

        # Back To resolves to its target Pose only when that target is unmuted.
        if node.bl_idname == "PBNodeBackTo":
            if branch == "FAIL":
                return []
            find_fn = getattr(brain_tree, "find_node_by_id", None)
            tid = getattr(node, "target_node_id", "")
            target = (
                find_fn(tree, tid)
                if find_fn is not None
                else next((n for n in tree.nodes if getattr(n, "node_id", "") == tid), None)
            )
            if target is not None and not getattr(target, "mute", False):
                return [target]
            return []

        # Prefer brain_tree.active_nodes_and_edges when exposed by brain_tree.py.
        active_fn = getattr(brain_tree, "active_nodes_and_edges", None)
        if active_fn is not None:
            try:
                res = active_fn(tree)
                if isinstance(res, tuple) and len(res) == 2:
                    active_nodes, edges = res
                    active_ids = {
                        getattr(n, "node_id", n) for n in (active_nodes.values() if isinstance(active_nodes, dict) else active_nodes)
                    }
                    nid = getattr(node, "node_id", "")
                    if nid not in active_ids:
                        return []
                    # Support dict keyed by (node_id, branch) or {node_id: {branch: [...]}} or list of triples.
                    raw_targets = None
                    if isinstance(edges, dict):
                        if (nid, branch) in edges:
                            raw_targets = edges[(nid, branch)]
                        elif nid in edges and isinstance(edges[nid], dict):
                            edge_map = edges[nid]
                            if node.bl_idname in ("PBNodeProximity", "PBNodeChance"):
                                key = "FAIL" if branch == "FAIL" else "PASS"
                                raw_targets = edge_map.get(key) or edge_map.get(key.title()) or []
                            elif branch != "FAIL":
                                raw_targets = (
                                    edge_map.get("NEXT")
                                    or edge_map.get("PASS")
                                    or edge_map.get("Then")
                                    or edge_map.get("Next")
                                    or []
                                )
                            else:
                                raw_targets = []
                    if raw_targets is not None:
                        resolved = []
                        find_fn = getattr(brain_tree, "find_node_by_id", None)
                        for item in raw_targets:
                            target = item if isinstance(item, bpy.types.Node) else (
                                find_fn(tree, item) if find_fn is not None else None
                            )
                            if target is not None and not getattr(target, "mute", False):
                                resolved.append(target)
                        return sort_fn(resolved)
            except Exception:
                pass

        # Deterministic muted-aware socket walk matching compiler semantics.
        if node.bl_idname in ("PBNodeProximity", "PBNodeChance"):
            sock_name = "Fail" if branch == "FAIL" else "Pass"
            sock = next((s for s in node.outputs if s.name == sock_name), None)
        else:
            if branch == "FAIL":
                return []
            sock = node.outputs[0] if len(node.outputs) else None
        if sock is None:
            return []

        def _walk_sock(s, seen):
            out = []
            for lk in s.links:
                if not lk.is_valid or getattr(lk, "is_muted", False):
                    continue
                dst = lk.to_node
                if dst.bl_idname == "NodeReroute":
                    if dst.name in seen:
                        continue
                    seen.add(dst.name)
                    for r_out in dst.outputs:
                        out.extend(_walk_sock(r_out, seen))
                elif not getattr(dst, "mute", False):
                    out.append(dst)
            return out

        return sort_fn(_walk_sock(sock, set()))

    def execute(self, context):
        from . import brain_tree, props

        scene = context.scene
        s = props.settings(scene)

        if self.action == "STOP":
            self._restore_snapshot(context)
            s.test_puppet_active = False
            s.test_puppet_node_id = ""
            self._append_log(s, "Stopped Test on Puppet")
            self.report({'INFO'}, "Restored template transforms and colors.")
            return {'FINISHED'}

        item, tree = self._resolve_cast_and_tree(context)
        if item is None or tree is None:
            self.report({'WARNING'}, "No agent brain available to test.")
            return {'CANCELLED'}
        item_uid = int(item.uid)
        item_name = str(item.name)

        if self.action == "START":
            start_node = self._resolve_start(brain_tree, tree)
            if start_node is None:
                self.report({'WARNING'}, "Brain has no active Pose nodes yet.")
                return {'CANCELLED'}
            self._ensure_snapshot(context, s)
            s.test_puppet_active = True
            s.test_puppet_cast_uid = item_uid
            s.test_puppet_log_json = "[]"
            self._visit_node(context, s, tree, start_node)
            self.report({'INFO'}, f"Testing '{item_name}' from '{start_node.label or start_node.name}'")
            return {'FINISHED'}

        find_fn = getattr(brain_tree, "find_node_by_id", None)
        cur = (
            find_fn(tree, s.test_puppet_node_id)
            if (find_fn is not None and s.test_puppet_node_id)
            else next((n for n in tree.nodes if getattr(n, "node_id", "") == s.test_puppet_node_id), None)
        )
        if cur is None or getattr(cur, "mute", False):
            cur = self._resolve_start(brain_tree, tree)
            if cur is None:
                self.report({'WARNING'}, "Brain has no active Pose nodes.")
                return {'CANCELLED'}
            self._ensure_snapshot(context, s)
            s.test_puppet_active = True
            s.test_puppet_cast_uid = item_uid

        if self.action == "PLAY_SEQUENCE":
            self._ensure_snapshot(context, s)
            visited = set()
            node = cur
            steps = 0
            while node is not None and steps < 24:
                nid = getattr(node, "node_id", node.name)
                if nid in visited:
                    break
                visited.add(nid)
                self._visit_node(context, s, tree, node)
                cands = self._executable_next(brain_tree, tree, node, "PASS")
                node = cands[0] if cands else None
                steps += 1
            self.report({'INFO'}, f"Played {steps} node step(s) on '{item_name}'.")
            return {'FINISHED'}

        branch = self.action  # PASS | FAIL | NEXT
        cands = self._executable_next(brain_tree, tree, cur, branch)
        if not cands:
            self._append_log(s, f"No outgoing '{branch}' wire from {cur.label or cur.name}")
            self.report({'INFO'}, f"No outgoing '{branch}' wire (agent stays in current state).")
            return {'FINISHED'}

        self._ensure_snapshot(context, s)
        nxt = cands[0]
        self._visit_node(context, s, tree, nxt)
        self.report({'INFO'}, f"Stepped {branch} -> {nxt.label or nxt.name}")
        return {'FINISHED'}


class PB_OT_sim_event_nav(Operator):
    """Jump to the previous or next recorded simulation event"""
    bl_idname = "pb_sim.event_nav"
    bl_label = "Navigate Simulation Events"
    bl_description = "Jump timeline and Follow Agent highlight to the previous or next event"
    bl_options = {'REGISTER'}

    direction: EnumProperty(
        name="Direction",
        items=[
            ("PREV", "Previous Event", "Jump to previous recorded simulation event"),
            ("NEXT", "Next Event", "Jump to next recorded simulation event"),
        ],
        default="NEXT",
    )

    def execute(self, context):
        from . import brain_tree, props

        scene = context.scene
        s = props.settings(scene)
        if not s.event_log_json:
            self.report({'INFO'}, "No simulation events recorded yet.")
            return {'CANCELLED'}
        try:
            events = json.loads(s.event_log_json)
        except (ValueError, TypeError):
            events = []
        if not events:
            self.report({'INFO'}, "No simulation events recorded.")
            return {'CANCELLED'}

        idx = int(s.active_event_index)
        if self.direction == "NEXT":
            idx = (idx + 1) % len(events)
        else:
            idx = (idx - 1) % len(events)
        s.active_event_index = idx
        ev = events[idx]

        frame = int(ev.get("frame", scene.frame_current))
        agent_name = str(ev.get("agent_name", ""))
        if agent_name:
            s.follow_agent_name = agent_name
            obj = bpy.data.objects.get(agent_name)
            if obj is not None and obj.name in context.view_layer.objects:
                for sel in context.selected_objects:
                    sel.select_set(False)
                obj.select_set(True)
                context.view_layer.objects.active = obj

        scene.frame_set(frame)
        try:
            brain_tree.highlight_followed_node(scene, frame)
        except Exception:
            pass

        msg = ev.get("text") or ev.get("reason") or f"Event {idx + 1}/{len(events)} at frame {frame}"
        self.report({'INFO'}, f"[{idx + 1}/{len(events)}] {msg}")
        return {'FINISHED'}


class PB_OT_sim_add_pose_node(Operator):
    """Add a Pose node for a saved ScenePose into the active Brain Editor"""
    bl_idname = "pb_sim.add_pose_node"
    bl_label = "Add Pose Node"
    bl_description = "Add this saved pose as a Pose node in the Brain Editor"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: StringProperty(name="Brain Tree", default="")
    pose_uid: StringProperty(name="Pose UID", default="")

    def execute(self, context):
        tree, _node = _resolve_tree_and_node(context, self.tree_name, "")
        if tree is None:
            self.report({'WARNING'}, "No active Brain tree found.")
            return {'CANCELLED'}

        pose = geometry.find_pose_by_uid(context.scene, self.pose_uid)
        node = tree.nodes.new("PBNodePose")
        node.pose_uid = self.pose_uid
        if pose is not None:
            node.label = pose.name

        # Place cleanly to the right of existing nodes.
        if len(tree.nodes) > 1:
            max_x = max(n.location.x for n in tree.nodes if n != node)
            avg_y = sum(n.location.y for n in tree.nodes if n != node) / (len(tree.nodes) - 1)
            node.location = (max_x + 280.0, avg_y)
        else:
            node.location = (0.0, 0.0)
            if hasattr(node, "start_here"):
                node.start_here = True

        for n in tree.nodes:
            n.select = (n == node)
        tree.nodes.active = node
        return {'FINISHED'}


class PB_OT_sim_jump_to_node(Operator):
    """Select and frame a target Pose node by its stable node_id in the Brain Editor"""
    bl_idname = "pb_sim.jump_to_node"
    bl_label = "Jump to Node"
    bl_description = "Select and center the target Pose node in the Brain Editor"
    bl_options = {'REGISTER'}

    tree_name: StringProperty(name="Brain Tree", default="")
    node_id: StringProperty(name="Target Node ID", default="")

    def execute(self, context):
        from . import brain_tree

        tree, _ = _resolve_tree_and_node(context, self.tree_name, "")
        if tree is None:
            self.report({'WARNING'}, "No Brain tree found.")
            return {'CANCELLED'}

        find_fn = getattr(brain_tree, "find_node_by_id", None)
        target = (
            find_fn(tree, self.node_id)
            if find_fn is not None
            else next((n for n in tree.nodes if getattr(n, "node_id", "") == self.node_id), None)
        )
        if target is None:
            self.report({'WARNING'}, "Target Pose node not found.")
            return {'CANCELLED'}

        for n in tree.nodes:
            n.select = (n == target)
        tree.nodes.active = target

        # Frame the selected node in any open Brain Editor area.
        wm = getattr(context, "window_manager", None)
        if wm is not None:
            for win in wm.windows:
                if win.screen is None:
                    continue
                for area in win.screen.areas:
                    if area.type == "NODE_EDITOR" and getattr(area.spaces.active, "node_tree", None) == tree:
                        region = next((r for r in area.regions if r.type == "WINDOW"), None)
                        if region is not None:
                            try:
                                with context.temp_override(window=win, area=area, region=region):
                                    bpy.ops.node.view_selected()
                            except Exception:
                                pass
        return {'FINISHED'}


class PB_OT_sim_load_example(Operator):
    """Load a worked biological Agent Simulation example"""
    bl_idname = "pb_sim.load_example"
    bl_label = "Load Worked Example"
    bl_description = "Build a complete worked Agent Simulation example using public operators"
    bl_options = {'REGISTER', 'UNDO'}

    example: EnumProperty(
        name="Example",
        items=[
            ("ADK", "Adenylate Kinase (Open/Closed)", "2-state open/closed diffusion (4AKE/1AKE)"),
            ("EFTU", "EF-Tu / EF-Ts (Dock & Release)", "Hinged domain binding and release (1EFU/1EFC)"),
            ("ECORV", "EcoRV + Duplex DNA (Cleavage)", "Full enzyme turnover with React (Split) (1RVA/1RVC)"),
        ],
        default="ADK",
    )

    def execute(self, context):
        from . import examples

        try:
            msg = examples.load_example(context, self.example)
        except Exception as exc:
            logger.exception("Failed loading worked example %s", self.example)
            self.report({'ERROR'}, f"Could not load example {self.example}: {exc}")
            return {'CANCELLED'}
        self.report({'INFO'}, msg)
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Registration inventory (EVERY Operator class above MUST be listed here)
# ---------------------------------------------------------------------------

CLASSES = (
    PB_SimCreatePuppetChoice,
    PB_OT_sim_create_simulation,
    PB_OT_sim_add_selected_puppets,
    PB_OT_sim_remove_cast,
    PB_OT_sim_edit_brain,
    PB_OT_sim_open_brain_editor,
    PB_OT_sim_return_to_pb_workspace,
    PB_OT_sim_simulate,
    PB_OT_sim_bake_keyframes,
    PB_OT_sim_unbake_keyframes,
    PB_OT_sim_clear,
    PB_OT_sim_box_action,
    PB_OT_sim_estimate_wait,
    PB_OT_sim_dock_enter,
    PB_OT_sim_dock_action,
    PB_OT_sim_react_cut_partition,
    PB_OT_sim_pose_from_structure,
    PB_OT_sim_test_on_puppet,
    PB_OT_sim_event_nav,
    PB_OT_sim_add_pose_node,
    PB_OT_sim_jump_to_node,
    PB_OT_sim_load_example,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        if getattr(cls, "is_registered", False):
            bpy.utils.unregister_class(cls)
