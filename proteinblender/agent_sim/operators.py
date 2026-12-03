"""All ``pb_sim.*`` Blender operators for ProteinBlender Agent Simulation.

NOTE: Postponed annotations are intentionally omitted because Blender RNA
property annotations must evaluate immediately at class registration time.
Every ``Operator`` subclass defined here MUST be listed in ``CLASSES``.
"""

import json
import logging
import math

import bpy
from bpy.props import EnumProperty, IntProperty, StringProperty
from bpy.types import Operator
from mathutils import Vector

from . import bake, docking, geometry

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
    geometry.backfill_pose_uids(scene)
    existing = geometry.poses_for_puppet(scene, puppet_item.item_id)
    if existing:
        return existing[0]
    try:
        bpy.ops.proteinblender.create_pose(
            pose_name=f"{puppet_item.name} Free",
            puppet_ids=puppet_item.item_id,
        )
        geometry.backfill_pose_uids(scene)
        poses = geometry.poses_for_puppet(scene, puppet_item.item_id)
        if poses:
            return poses[-1]
    except Exception as exc:
        logger.warning("Could not auto-capture Free pose for '%s': %s", puppet_item.name, exc)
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
    """Add ``puppet_items`` to ``scene.pb_agent_sim.cast`` (skipping duplicates)."""
    from . import props

    scene = context.scene
    s = props.settings(scene)
    existing_pids = {
        c.puppet_id for c in s.cast if not getattr(c, "is_derived_product", False)
    }
    added = []
    for it in puppet_items:
        if it.item_id in existing_pids:
            continue
        _ensure_free_pose_for_puppet(context, it)
        row = s.cast.add()
        row.uid = props.new_uid(scene)
        row.name = it.name
        row.puppet_id = it.item_id
        row.count = 1
        row.mobility = 1.0
        row.tumbling = 1.0
        existing_pids.add(it.item_id)
        added.append(row)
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


def _apply_pose_uid_to_templates(context, pose_uid):
    """Apply ``pose_uid`` to live scene template puppets (used by Test on Puppet)."""
    scene = context.scene
    for idx, pose in enumerate(getattr(scene, "pose_library", ())):
        if pose.uid == pose_uid:
            bpy.ops.proteinblender.apply_pose(pose_index=idx)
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


# ---------------------------------------------------------------------------
# 1. Create / Cast / Workspace Operators
# ---------------------------------------------------------------------------

class PB_OT_sim_create_simulation(Operator):
    """Initialize an Agent Simulation box and cast (or load a worked example)"""
    bl_idname = "pb_sim.create_simulation"
    bl_label = "Create Agent Simulation"
    bl_description = "Spawn a Simulation Box around selected puppets or load a worked example"
    bl_options = {'REGISTER', 'UNDO'}

    example: EnumProperty(
        name="Start From",
        description="Use current scene puppets or load a ready-to-run worked example",
        items=[
            ("SCENE", "Current Scene Puppets", "Use puppets already in this scene"),
            ("ADK", "Example: Adenylate Kinase (Open/Closed)", "2-state conformational switching (4AKE/1AKE)"),
            ("EFTU", "Example: EF-Tu / EF-Ts (Dock & Release)", "Hinged domain binding and release"),
            ("ECORV", "Example: EcoRV + DNA (Enzyme Cleavage)", "Full cleavage cycle with React (Split)"),
        ],
        default="SCENE",
        options={'SKIP_SAVE'},
    )

    def invoke(self, context, event):
        if bpy.app.background:
            return self.execute(context)
        return context.window_manager.invoke_props_dialog(self, width=340)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "example")
        if self.example == "SCENE":
            sel = _selected_scene_puppets(context)
            all_p = _all_scene_puppets(context)
            chosen = sel if sel else all_p
            box = layout.box()
            if chosen:
                box.label(text=f"Will include {len(chosen)} puppet(s):", icon='ARMATURE_DATA')
                for it in chosen[:8]:
                    box.label(text=f"  • {it.name}")
                if len(chosen) > 8:
                    box.label(text=f"  ... and {len(chosen) - 8} more")
            else:
                box.label(text="No puppets in scene yet — an empty box will be created.", icon='INFO')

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
        chosen = _selected_scene_puppets(context) or _all_scene_puppets(context)

        _add_puppets_to_cast(context, chosen)
        _fit_box_to_puppets(context, [it.item_id for it in chosen])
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
        # Remove derived products referencing target_uid first, then target itself.
        for idx in range(len(s.cast) - 1, -1, -1):
            row = s.cast[idx]
            if row.uid == target_uid:
                removed_name = row.name
                s.cast.remove(idx)
            elif getattr(row, "is_derived_product", False) and row.source_cast_uid == target_uid:
                s.cast.remove(idx)

        if not removed_name:
            self.report({'WARNING'}, "Cast member not found.")
            return {'CANCELLED'}

        s.cast_index = max(0, min(s.cast_index, len(s.cast) - 1))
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
    """Run the offline simulation and bake native Blender 5.0+ slotted Actions"""
    bl_idname = "pb_sim.simulate"
    bl_label = "Simulate"
    bl_description = "Run deterministic Brownian + brain simulation and bake keyframes"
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
        self.report({'INFO'}, f"Simulation baked: {s.summary}")
        return {'FINISHED'}


class PB_OT_sim_clear(Operator):
    """Remove baked simulation copies and restore hidden template originals"""
    bl_idname = "pb_sim.clear"
    bl_label = "Clear Simulation"
    bl_description = "Delete baked simulation copies/actions and restore hidden originals"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        bake.clear(context.scene)
        self.report({'INFO'}, "Cleared baked simulation and restored originals.")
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

    def execute(self, context):
        from . import engine

        try:
            config, meta = bake.build_sim_config(context)
        except Exception as exc:
            self.report({'ERROR'}, f"Cannot build simulation config: {exc}")
            return {'CANCELLED'}

        try:
            est = engine.estimate_wait(config, trials=12, max_frames=1000)
            parts = []
            if isinstance(est, dict):
                med_frames = est.get("median_frames")
                hit_frac = float(est.get("hit_fraction", 0.0))
                if med_frames is not None and math.isfinite(float(med_frames)):
                    med_ns = float(med_frames) * config.ns_per_frame
                    parts.append(f"Median encounter: {float(med_frames):.0f} frames ({med_ns:.1f} ns)")
                else:
                    parts.append("No encounter within 1000 frames")
                parts.append(f"hit rate {hit_frac * 100.0:.0f}%")
            else:
                parts.append(str(est))

            for dock_id in config.docks:
                try:
                    rate = float(engine.probe_settle_feasibility(config, dock_id, samples=200))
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

        pose_uid = getattr(node, "dock_pose_uid", "") if node is not None else ""
        partner_pid = self.partner_puppet_id or (getattr(node, "partner_slot", "") if node is not None else "")

        # Resolve partner puppet ID from cast UID or other cast members if not explicit.
        if partner_pid and geometry.find_puppet_item(scene, partner_pid) is None:
            if partner_pid.isdigit():
                p_cast = props.cast_by_uid(scene, int(partner_pid))
                if p_cast is not None:
                    partner_pid = p_cast.puppet_id
        if not partner_pid:
            for item in s.cast:
                if not item.is_derived_product and item.puppet_id != anchor_cast.puppet_id:
                    partner_pid = item.puppet_id
                    break
        if not partner_pid:
            self.report({'ERROR'}, "Add a second partner puppet to the cast before editing a dock.")
            return {'CANCELLED'}

        try:
            pose, entry_mode = docking.enter_dock_edit(
                context,
                pose_uid,
                anchor_cast.puppet_id,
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
        self.report({'INFO'}, f"Dock Edit ({pose.name}): {mode_hint}")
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
        if len(members) < 2:
            self.report(
                {'ERROR'},
                f"Substrate '{src_cast.name}' needs at least 2 chains/domains to Split.",
            )
            return {'CANCELLED'}
        try:
            ga, gb = docking.suggest_split_partition(context, src_cast.puppet_id)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.group_a_csv = ",".join(str(i) for i in ga)
        self.group_b_csv = ",".join(str(i) for i in gb)
        self.p1_name = f"{src_cast.name}_P1"
        self.p2_name = f"{src_cast.name}_P2"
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

        try:
            if not self.group_a_csv.strip() and not self.group_b_csv.strip():
                ga, gb = docking.suggest_split_partition(context, src_cast.puppet_id)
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
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}

        self.report({'INFO'}, f"Partitioned '{src_cast.name}' -> {p1.name} + {p2.name}")
        return {'FINISHED'}


class PB_OT_sim_pose_from_structure(Operator):
    """Create a fresh pose from the current state (shortcut on Release / Pose Inspector)"""
    bl_idname = "pb_sim.pose_from_structure"
    bl_label = "New Pose from This"
    bl_description = "Create a new pose from the current template arrangement to resolve overlaps"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: StringProperty(name="Brain Tree", default="")
    node_name: StringProperty(name="Node Name", default="")

    def execute(self, context):
        from . import props

        scene = context.scene
        s = props.settings(scene)
        tree, _node = _resolve_tree_and_node(context, self.tree_name, self.node_name)
        anchor_cast = _find_cast_for_tree(scene, tree)
        if anchor_cast is None and 0 <= s.cast_index < len(s.cast):
            anchor_cast = s.cast[s.cast_index]
        if anchor_cast is None:
            self.report({'WARNING'}, "No cast puppet found.")
            return {'CANCELLED'}

        # If a second cast puppet exists, open Dock Edit Mode with a fresh complex pose.
        partner_cast = next(
            (c for c in s.cast if not c.is_derived_product and c.puppet_id != anchor_cast.puppet_id),
            None,
        )
        if partner_cast is not None:
            try:
                pose, _mode = docking.enter_dock_edit(
                    context,
                    "",
                    anchor_cast.puppet_id,
                    partner_cast.puppet_id,
                    pose_name=f"{anchor_cast.name} Release Pose",
                )
            except Exception as exc:
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
            self.report({'INFO'}, f"Opened '{pose.name}' in Dock Edit Mode — nudge partner clear and Save.")
            return {'FINISHED'}

        # Single-puppet fallback: capture a fresh ScenePose immediately.
        bpy.ops.proteinblender.create_pose(
            pose_name=f"{anchor_cast.name} Pose {len(scene.pose_library) + 1}",
            puppet_ids=anchor_cast.puppet_id,
        )
        self.report({'INFO'}, f"Captured new pose for '{anchor_cast.name}'.")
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
            pose = _apply_pose_uid_to_templates(context, pose_uid)
            p_name = pose.name if pose is not None else pose_uid
            self._append_log(s, f"Pose: {p_name} ({label})")
        else:
            self._append_log(s, f"Node: {label}")

    def execute(self, context):
        from . import brain_tree, props

        scene = context.scene
        s = props.settings(scene)

        if self.action == "STOP":
            s.test_puppet_active = False
            s.test_puppet_node_id = ""
            self._append_log(s, "Stopped Test on Puppet")
            self.report({'INFO'}, "Stopped Test on Puppet.")
            return {'FINISHED'}

        item, tree = self._resolve_cast_and_tree(context)
        if item is None or tree is None:
            self.report({'WARNING'}, "No agent brain available to test.")
            return {'CANCELLED'}

        if self.action == "START":
            start_node = next(
                (n for n in tree.nodes if n.bl_idname == "PBNodePose" and getattr(n, "start_here", False)),
                None,
            )
            if start_node is None:
                start_node = next((n for n in tree.nodes if n.bl_idname == "PBNodePose"), None)
            if start_node is None:
                self.report({'WARNING'}, "Brain has no Pose nodes yet.")
                return {'CANCELLED'}
            s.test_puppet_active = True
            s.test_puppet_cast_uid = int(item.uid)
            s.test_puppet_log_json = "[]"
            self._visit_node(context, s, tree, start_node)
            self.report({'INFO'}, f"Testing '{item.name}' from '{start_node.label or start_node.name}'")
            return {'FINISHED'}

        find_fn = getattr(brain_tree, "find_node_by_id", None)
        cur = (
            find_fn(tree, s.test_puppet_node_id)
            if (find_fn is not None and s.test_puppet_node_id)
            else next((n for n in tree.nodes if getattr(n, "node_id", "") == s.test_puppet_node_id), None)
        )
        if cur is None:
            # Auto-start if user clicked Next/Pass/Play Sequence directly.
            cur = next(
                (n for n in tree.nodes if n.bl_idname == "PBNodePose" and getattr(n, "start_here", False)),
                next((n for n in tree.nodes if n.bl_idname == "PBNodePose"), None),
            )
            if cur is None:
                self.report({'WARNING'}, "Brain has no Pose nodes.")
                return {'CANCELLED'}
            s.test_puppet_active = True
            s.test_puppet_cast_uid = int(item.uid)

        next_fn = getattr(brain_tree, "next_nodes", None)

        def _get_next(node, branch):
            if next_fn is not None:
                return list(next_fn(tree, node, branch))
            outs = []
            for sock in node.outputs:
                if branch in ("PASS", "FAIL") and sock.name.upper() != branch:
                    continue
                for lk in sock.links:
                    if lk.is_valid:
                        outs.append(lk.to_node)
            return outs

        if self.action == "PLAY_SEQUENCE":
            visited = set()
            node = cur
            steps = 0
            while node is not None and steps < 24:
                nid = getattr(node, "node_id", node.name)
                if nid in visited:
                    break
                visited.add(nid)
                self._visit_node(context, s, tree, node)
                cands = _get_next(node, "PASS") or _get_next(node, "NEXT")
                node = cands[0] if cands else None
                steps += 1
            self.report({'INFO'}, f"Played {steps} node step(s) on '{item.name}'.")
            return {'FINISHED'}

        branch = self.action  # PASS | FAIL | NEXT
        cands = _get_next(cur, branch)
        if not cands and branch != "NEXT":
            cands = _get_next(cur, "NEXT")
        if not cands:
            self._append_log(s, f"No outgoing '{branch}' wire from {cur.label or cur.name}")
            self.report({'INFO'}, f"No outgoing '{branch}' wire (agent stays in current state).")
            return {'FINISHED'}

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
            ("EFTU", "EF-Tu / EF-Ts (Dock & Release)", "Hinged domain binding and release (1EFC/1EFU/1OB2)"),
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
    PB_OT_sim_create_simulation,
    PB_OT_sim_add_selected_puppets,
    PB_OT_sim_remove_cast,
    PB_OT_sim_edit_brain,
    PB_OT_sim_open_brain_editor,
    PB_OT_sim_return_to_pb_workspace,
    PB_OT_sim_simulate,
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
