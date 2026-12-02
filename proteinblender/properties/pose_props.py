"""Pose properties for scene-level pose management"""

import bpy
from bpy.props import (StringProperty, IntProperty, BoolProperty, FloatVectorProperty,
                       CollectionProperty, PointerProperty)
from bpy.types import PropertyGroup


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


class ScenePose(PropertyGroup):
    """A pose that captures positions of selected groups"""
    name: StringProperty(name="Pose Name", description="Name of this pose", default="New Pose")
    
    # Puppets included in this pose
    puppet_ids: StringProperty(name="Puppet IDs", description="Comma-separated list of puppet IDs")
    puppet_names: StringProperty(name="Puppet Names", description="Comma-separated list of puppet names for display")
    
    # Transforms for all objects in the puppets
    transforms: CollectionProperty(type=PuppetTransform)

    # Shapes of the filaments these puppets hold, as JSON keyed by molecule id:
    # each one's bend rig and the numbers its copies are placed from
    # (core.filament_animation.capture_state). Neither is a chain transform.
    filament_states: StringProperty(name="Filament States", default="")
    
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