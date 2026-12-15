"""Pose properties for scene-level pose management"""

import bpy
from bpy.props import (StringProperty, IntProperty, BoolProperty, FloatProperty, EnumProperty,
                       FloatVectorProperty, CollectionProperty, PointerProperty)
from bpy.types import PropertyGroup
from ..core import pose_colors


class PuppetTransform(PropertyGroup):
    """Stores transform data for a single puppet in a pose"""
    puppet_id: StringProperty(name="Puppet ID", description="ID of the puppet")
    puppet_name: StringProperty(name="Puppet Name", description="Display name of the puppet")
    
    # Store transforms for each object in the group
    object_name: StringProperty(name="Object Name", description="Name of the object")
    location: FloatVectorProperty(name="Location", size=3)
    rotation_euler: FloatVectorProperty(name="Rotation", size=3, subtype='EULER')
    scale: FloatVectorProperty(name="Scale", size=3, default=(1, 1, 1))

    # When True this entry is the puppet's CONTROLLER, and its transform is
    # stored relative to the parent protein (protein_object_name) rather than
    # relative to the controller. Applying a pose restores the controller from
    # this entry first, then the member chains relative to the controller.
    # Defaults keep older poses (which have no controller entry) working as-is.
    is_controller: BoolProperty(
        name="Is Controller",
        description="This entry stores the puppet controller relative to its protein",
        default=False
    )
    protein_object_name: StringProperty(
        name="Protein Object",
        description="Parent protein object the controller transform is relative to"
    )
    
    # Color data (RGBA)
    color: FloatVectorProperty(
        name="Color", 
        size=4, 
        subtype='COLOR',
        default=(0.8, 0.1, 0.8, 1.0),
        min=0.0,
        max=1.0
    )
    has_color: BoolProperty(
        name="Has Color",
        description="Whether this transform includes color data",
        default=False
    )

    # Stable member identity: "<puppet id>:<outliner item id>" for a member
    # object, "<puppet id>:controller" for the controller entry. Object names
    # change when chains are renamed or split; the outliner ids do not.
    # Older poses have none and are backfilled when looked up.
    slot_id: StringProperty(
        name="Slot ID",
        description="Stable identity of this pose member",
        default="",
    )

    # Multi-puppet poses: the first puppet is the anchor, and each partner's
    # CONTROLLER entry also stores its transform relative to the anchor
    # controller, so a dock survives moving either protein.
    anchor_puppet_id: StringProperty(
        name="Anchor Puppet",
        description="Puppet whose controller the anchor-relative transform is relative to",
        default="",
    )
    has_anchor_relative: BoolProperty(
        name="Has Anchor Relative",
        description="This controller entry stores a transform relative to the anchor controller",
        default=False,
    )
    anchor_relative_location: FloatVectorProperty(
        name="Anchor Relative Location",
        size=3,
    )
    anchor_relative_rotation: FloatVectorProperty(
        name="Anchor Relative Rotation",
        description="Rotation relative to the anchor controller (quaternion, WXYZ)",
        size=4,
        default=(1.0, 0.0, 0.0, 0.0),
    )

    # Dock tolerance, carried by a partner's controller entry in a complex
    # pose: how far off (offset and full 3D rotation, twist included) the
    # partner may be and still count as docked.
    capture_offset_nm: FloatProperty(
        name="Capture Offset (nm)",
        description="Largest offset from the docked placement that still docks",
        default=0.55,
        min=0.05,
        max=10.0,
    )
    capture_rotation_deg: FloatProperty(
        name="Capture Rotation (deg)",
        description="Largest rotation from the docked placement that still docks",
        default=45.0,
        min=5.0,
        max=180.0,
    )
    two_fold_symmetry: BoolProperty(
        name="2-fold Symmetry",
        description="The partner also docks turned 180 degrees (palindromic DNA)",
        default=False,
    )
    dock_patches_json: StringProperty(
        name="Dock Patches",
        description="Cached interface contact patches (JSON)",
        default="",
    )
    baseline_overlap_json: StringProperty(
        name="Baseline Overlap",
        description="Cached bead overlap of the docked placement itself (JSON)",
        default="",
    )


class ScenePose(PropertyGroup):
    """A pose that captures positions of selected groups"""
    name: StringProperty(name="Pose Name", description="Name of this pose", default="New Pose")
    
    # Puppets included in this pose
    puppet_ids: StringProperty(name="Puppet IDs", description="Comma-separated list of puppet IDs")
    puppet_names: StringProperty(name="Puppet Names", description="Comma-separated list of puppet names for display")
    
    # Transforms for all objects in the puppets
    transforms: CollectionProperty(type=PuppetTransform)

    # The original colors stay on the transforms, including in old files.
    # Variants store only swatches, never a second copy of the conformation.
    color_variants: CollectionProperty(type=pose_colors.PoseColorVariant)
    color_uid: StringProperty(default=pose_colors.CAPTURED)
    color_choice: EnumProperty(
        name="Pose color", description="Colors to use when applying this pose",
        items=pose_colors.choice_items, get=pose_colors.choice_get, set=pose_colors.choice_set)

    # Shapes of the filaments these puppets hold, as JSON keyed by molecule id:
    # each one's bend rig and the numbers its copies are placed from
    # (core.filament_animation.capture_state). Neither is a chain transform.
    filament_states: StringProperty(name="Filament States", default="")

    # Shapes of DNA/RNA builder strands these puppets hold, as JSON keyed by
    # molecule id: pivot, bend-rig presence, spline Bezier points, and control
    # node hook deformations (dna_builder.bender.capture_pose_state).
    dna_bend_states: StringProperty(name="DNA/RNA Bend States", default="")
    
    # Stable identity: pose names repeat ("Pose 1" again after a delete), so
    # anything keyed per pose (its thumbnail image's name) uses this instead.
    uid: StringProperty(name="UID", description="Unique identifier for this pose", default="")

    # The pose's picture: a packed image this pose holds (so it is saved with
    # the .blend), with its UI preview filled at full resolution. A capture
    # makes a fresh image rather than rewriting this one, so an undo step or a
    # copied scene still holding the old one keeps its own picture.
    thumbnail: PointerProperty(
        name="Thumbnail",
        description="Packed thumbnail image for this pose",
        type=bpy.types.Image,
    )
    # Where the thumbnail was taken from, relative to the first puppet's
    # controller, so later poses of the same puppet can be seen the same way.
    thumbnail_view: FloatVectorProperty(
        name="Thumbnail View",
        description="Controller-local camera rotation quaternion",
        size=4,
        default=(1.0, 0.0, 0.0, 0.0),
    )
    has_thumbnail_view: BoolProperty(name="Has Thumbnail View", default=False)
    thumbnail_stale: BoolProperty(
        name="Thumbnail Stale",
        description="Thumbnail could not be captured or needs updating",
        default=False,
    )

    # Legacy: a screenshot in the OS temp folder. Only read to migrate old files.
    preview_path: StringProperty(name="Preview Path", description="Path to preview image")
    
    # Metadata
    created_timestamp: StringProperty(name="Created", description="Creation timestamp")
    modified_timestamp: StringProperty(name="Modified", description="Last modified timestamp")


def register():
    """Register pose properties"""
    bpy.utils.register_class(PuppetTransform)
    bpy.utils.register_class(ScenePose)
    
    # Add pose library to scene
    bpy.types.Scene.pose_library = CollectionProperty(
        type=ScenePose,
        name="Pose Library",
        description="Collection of saved poses"
    )
    
    # Active pose index for UI
    bpy.types.Scene.active_pose_index = IntProperty(
        name="Active Pose",
        description="Index of the currently selected pose",
        default=0,
        min=0
    )


def unregister():
    """Unregister pose properties"""
    # Remove properties from scene
    if hasattr(bpy.types.Scene, "pose_library"):
        del bpy.types.Scene.pose_library
    if hasattr(bpy.types.Scene, "active_pose_index"):
        del bpy.types.Scene.active_pose_index
    
    # Unregister classes
    bpy.utils.unregister_class(ScenePose)
    bpy.utils.unregister_class(PuppetTransform)
