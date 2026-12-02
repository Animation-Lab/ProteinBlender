# protein_workspace/panels/__init__.py

# Import all panel modules
from .panel_import_protein import PROTEIN_PB_PT_import_protein
from .subunit_panel import PROTEINBLENDER_PT_subunits, PROTEINBLENDER_UL_subunits
from .protein_outliner_panel import (
    PROTEINBLENDER_UL_outliner,
    draw_outliner_context_menu,
    PROTEINBLENDER_OT_toggle_expand,
    PROTEINBLENDER_OT_outliner_select,
    PROTEINBLENDER_OT_toggle_visibility,
    PROTEINBLENDER_OT_outliner_item_info,
    PROTEINBLENDER_PT_outliner
)
from .group_maker_panel import (
    PROTEINBLENDER_OT_create_puppet,
    PROTEINBLENDER_OT_edit_puppet,
    PROTEINBLENDER_OT_delete_puppet,
    PROTEINBLENDER_PT_puppet_maker
)
from .pose_library_panel import (
    PROTEINBLENDER_PT_pose_library,
    PROTEINBLENDER_OT_toggle_puppet_selection,
    PROTEINBLENDER_OT_create_pose,
    PROTEINBLENDER_OT_apply_pose,
    PROTEINBLENDER_OT_capture_pose,
    PROTEINBLENDER_OT_delete_pose,
    PROTEINBLENDER_OT_preview_pose_thumbnail,
)
from .animation_panel import (
    PROTEINBLENDER_KeyframeListItem,
    PROTEINBLENDER_UL_keyframes,
    PROTEINBLENDER_PT_animation,
    PROTEINBLENDER_OT_delete_keyframe as PROTEINBLENDER_OT_anim_delete_keyframe,
    PROTEINBLENDER_OT_jump_to_keyframe,
    PROTEINBLENDER_OT_edit_keyframe,
    register_props as animation_register_props,
    unregister_props as animation_unregister_props,
)
# Export all for clarity
__all__ = [
    'PROTEIN_PB_PT_import_protein',
    'PROTEINBLENDER_UL_outliner',
    'PROTEINBLENDER_OT_toggle_expand',
    'PROTEINBLENDER_OT_outliner_select',
    'PROTEINBLENDER_OT_toggle_visibility',
    'PROTEINBLENDER_OT_outliner_item_info',
    'PROTEINBLENDER_PT_outliner',
    'PROTEINBLENDER_OT_create_puppet',
    'PROTEINBLENDER_OT_edit_puppet',
    'PROTEINBLENDER_OT_delete_puppet',
    'PROTEINBLENDER_PT_puppet_maker',
    'PROTEINBLENDER_PT_pose_library',
    'PROTEINBLENDER_OT_toggle_puppet_selection',
    'PROTEINBLENDER_OT_create_pose',
    'PROTEINBLENDER_OT_apply_pose',
    'PROTEINBLENDER_OT_capture_pose',
    'PROTEINBLENDER_OT_delete_pose',
    'PROTEINBLENDER_OT_preview_pose_thumbnail',
    'PROTEINBLENDER_PT_animation',
    'CLASSES',
    'register',
    'unregister'
]

# All classes in correct registration order
CLASSES = [
    # Operators first
    PROTEINBLENDER_UL_outliner,
    PROTEINBLENDER_OT_toggle_expand,
    PROTEINBLENDER_OT_outliner_select,
    PROTEINBLENDER_OT_toggle_visibility,
    PROTEINBLENDER_OT_outliner_item_info,
    PROTEINBLENDER_OT_create_puppet,
    PROTEINBLENDER_OT_edit_puppet,
    PROTEINBLENDER_OT_delete_puppet,
    PROTEINBLENDER_OT_toggle_puppet_selection,
    PROTEINBLENDER_OT_create_pose,
    PROTEINBLENDER_OT_apply_pose,
    PROTEINBLENDER_OT_capture_pose,
    PROTEINBLENDER_OT_delete_pose,
    PROTEINBLENDER_OT_preview_pose_thumbnail,
    PROTEINBLENDER_OT_anim_delete_keyframe,
    PROTEINBLENDER_OT_jump_to_keyframe,
    PROTEINBLENDER_OT_edit_keyframe,

    # Data types used by the animation panel's template_list. Both must
    # be registered before PROTEINBLENDER_PT_animation references them.
    PROTEINBLENDER_KeyframeListItem,
    PROTEINBLENDER_UL_keyframes,
    PROTEINBLENDER_UL_subunits,

    # Panels in order (top to bottom)
    PROTEIN_PB_PT_import_protein,      # 0: Importer
    PROTEINBLENDER_PT_outliner,        # 1: Protein Outliner
    PROTEINBLENDER_PT_subunits,        # 2: Cytoskeleton Subunits
    PROTEINBLENDER_PT_puppet_maker,    # 3: Puppet Maker
    PROTEINBLENDER_PT_pose_library,    # 4: Pose Library
    PROTEINBLENDER_PT_animation,       # 5: Animation
]

def register():
    """Register all panel properties"""
    animation_register_props()
    from ..operators.conformation_library import register_props
    register_props()
    import bpy
    bpy.types.UI_MT_list_item_context_menu.append(draw_outliner_context_menu)

def unregister():
    """Unregister all panel properties"""
    import bpy
    bpy.types.UI_MT_list_item_context_menu.remove(draw_outliner_context_menu)
    animation_unregister_props()
    from ..operators.conformation_library import unregister_props
    unregister_props()
