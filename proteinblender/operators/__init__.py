"""Operators module for ProteinBlender.

This module exports all operator classes used by the ProteinBlender addon.
"""

from .molecule_operators import (
    MOLECULE_PB_OT_delete,
    MOLECULE_PB_OT_delete_chain,
    MOLECULE_PB_OT_update_identifier,
    MOLECULE_PB_OT_snap_protein_pivot_center,
    MOLECULE_PB_OT_toggle_protein_pivot_edit,
    MOLECULE_PB_OT_toggle_visibility,
    MOLECULE_PB_OT_center_protein,
    MOLECULE_PB_OT_duplicate_protein,
)
from .operator_import_protein import MOLECULE_OT_import_protein
from .operator_import_local import MOLECULE_OT_import_local, MOLECULE_FH_import_structure
from .selection_operators import MOLECULE_PB_OT_select_object
from .domain_operators import (
    MOLECULE_PB_OT_copy_domain,
    MOLECULE_PB_OT_copy_chain,
    MOLECULE_PB_OT_delete_domain,
    MOLECULE_PB_OT_keyframe_protein,
    MOLECULE_PB_OT_select_keyframe,
    MOLECULE_PB_OT_delete_keyframe,
    MOLECULE_PB_OT_edit_keyframe,
    MOLECULE_PB_OT_create_domain,
    MOLECULE_PB_OT_toggle_domain_expanded,
    MOLECULE_PB_OT_update_domain_color,
    MOLECULE_PB_OT_update_domain_style,
    MOLECULE_PB_OT_update_domain_name,
    MOLECULE_PB_OT_initialize_domain_temp_name,
    MOLECULE_PB_OT_toggle_pivot_edit,
    MOLECULE_PB_OT_set_parent_domain,
    MOLECULE_PB_OT_update_parent_domain,
    MOLECULE_PB_OT_reset_domain_transform,
    MOLECULE_PB_OT_snap_pivot_to_residue,
    MOLECULE_PB_OT_split_domain,
)
from .pose_operators import (
    MOLECULE_PB_OT_create_pose,
    MOLECULE_PB_OT_apply_pose,
    MOLECULE_PB_OT_apply_pose_and_keyframe,
    MOLECULE_PB_OT_update_pose,
    MOLECULE_PB_OT_delete_pose,
    MOLECULE_PB_OT_rename_pose,
)
from .domain_ops import (
    PROTEINBLENDER_OT_split_domain_popup,
    PROTEINBLENDER_OT_split_domain,
    PROTEINBLENDER_OT_merge_domains,
    PROTEINBLENDER_OT_rename_domain,
)
from .assembly_operators import (
    MOLECULE_PB_OT_build_assembly,
    MOLECULE_PB_OT_build_symmetry,
    MOLECULE_PB_OT_toggle_symmetry_axes,
    MOLECULE_PB_OT_realize_copies,
    MOLECULE_PB_OT_cutaway,
    MOLECULE_PB_OT_clear_assembly,
    CLASSES as ASSEMBLY_CLASSES,
)
from .symmetry_bend_operators import (
    MOLECULE_PB_OT_add_filament_bend,
    MOLECULE_PB_OT_edit_filament_bend,
    MOLECULE_PB_OT_set_filament_bend_nodes,
    MOLECULE_PB_OT_remove_filament_bend,
    CLASSES as SYMMETRY_BEND_CLASSES,
)
from .symmetry_axis_operators import (
    MOLECULE_PB_OT_toggle_symmetry_axis_handle,
    MOLECULE_PB_OT_select_symmetry_axis_handle,
    MOLECULE_PB_OT_reset_symmetry_axis,
    CLASSES as SYMMETRY_AXIS_CLASSES,
)
from .symmetry_dialog import (
    MOLECULE_PB_OT_symmetry_dialog,
    CLASSES as SYMMETRY_DIALOG_CLASSES,
)
from .filament_operators import (
    MOLECULE_PB_OT_build_filament,
    CLASSES as FILAMENT_CLASSES,
)
from .subunit_operators import CLASSES as SUBUNIT_CLASSES
from .domain_splitter import CLASSES as DOMAIN_SPLITTER_CLASSES
from .outliner_color_picker import CLASSES as OUTLINER_COLOR_CLASSES
from .pose_color_operators import CLASSES as POSE_COLOR_CLASSES
from .lighting_operators import CLASSES as LIGHTING_CLASSES
from .visual_edit import (
    PROTEINBLENDER_OT_edit_protein_visuals,
    CLASSES as VISUAL_EDIT_CLASSES,
)
from .hetero_edit import CLASSES as HETERO_EDIT_CLASSES
from .keyframe_operators import (
    PBPoseColorKeyframeRow,
    PBHeteroKeyframeRow,
    PBLigandsKeyframeFolder,
    PuppetKeyframeSettings,  # Must be imported and registered before operators that use it
    PROTEINBLENDER_OT_create_keyframe,
    PROTEINBLENDER_OT_keyframe_select_all_puppets,
    PROTEINBLENDER_OT_keyframe_select_none_puppets,
)
from .pivot_operators import (
    PROTEINBLENDER_OT_set_pivot_first,
    PROTEINBLENDER_OT_set_pivot_last,
    PROTEINBLENDER_OT_set_pivot_center,
    PROTEINBLENDER_OT_set_pivot_custom,
)
from .brownian_operators import (
    PROTEINBLENDER_OT_brownian_settings,
    PROTEINBLENDER_OT_brownian_disable,
    PROTEINBLENDER_OT_brownian_rebuild,
    PROTEINBLENDER_OT_brownian_clear_all,
)

from .conformation_library import CLASSES as CONFORMATION_LIBRARY_CLASSES
from .morphset_operators import CLASSES as MORPHSET_CLASSES

CLASSES = (
    *MORPHSET_CLASSES,
    # PropertyGroups must be registered before operators that use them
    PuppetKeyframeSettings,
    PBPoseColorKeyframeRow,
    PBHeteroKeyframeRow,
    PBLigandsKeyframeFolder,
    # Operators
    MOLECULE_PB_OT_delete,
    MOLECULE_PB_OT_delete_chain,
    MOLECULE_PB_OT_update_identifier,
    MOLECULE_OT_import_protein,
    MOLECULE_OT_import_local,
    MOLECULE_FH_import_structure,
    MOLECULE_PB_OT_snap_protein_pivot_center,
    MOLECULE_PB_OT_toggle_protein_pivot_edit,
    MOLECULE_PB_OT_toggle_visibility,
    MOLECULE_PB_OT_center_protein,
    MOLECULE_PB_OT_duplicate_protein,
    MOLECULE_PB_OT_create_domain,
    MOLECULE_PB_OT_copy_domain,
    MOLECULE_PB_OT_copy_chain,
    MOLECULE_PB_OT_delete_domain,
    MOLECULE_PB_OT_keyframe_protein,
    MOLECULE_PB_OT_select_keyframe,
    MOLECULE_PB_OT_delete_keyframe,
    MOLECULE_PB_OT_edit_keyframe,
    MOLECULE_PB_OT_toggle_domain_expanded,
    MOLECULE_PB_OT_update_domain_color,
    MOLECULE_PB_OT_update_domain_style,
    MOLECULE_PB_OT_update_domain_name,
    MOLECULE_PB_OT_initialize_domain_temp_name,
    MOLECULE_PB_OT_toggle_pivot_edit,
    MOLECULE_PB_OT_set_parent_domain,
    MOLECULE_PB_OT_update_parent_domain,
    MOLECULE_PB_OT_select_object,
    MOLECULE_PB_OT_reset_domain_transform,
    MOLECULE_PB_OT_snap_pivot_to_residue,
    MOLECULE_PB_OT_split_domain,
    MOLECULE_PB_OT_create_pose,
    MOLECULE_PB_OT_apply_pose,
    MOLECULE_PB_OT_apply_pose_and_keyframe,
    MOLECULE_PB_OT_update_pose,
    MOLECULE_PB_OT_delete_pose,
    MOLECULE_PB_OT_rename_pose,
    PROTEINBLENDER_OT_split_domain_popup,
    PROTEINBLENDER_OT_split_domain,
    PROTEINBLENDER_OT_merge_domains,
    PROTEINBLENDER_OT_rename_domain,
    PROTEINBLENDER_OT_create_keyframe,
    PROTEINBLENDER_OT_keyframe_select_all_puppets,
    PROTEINBLENDER_OT_keyframe_select_none_puppets,
    # Pivot operators
    PROTEINBLENDER_OT_set_pivot_first,
    PROTEINBLENDER_OT_set_pivot_last,
    PROTEINBLENDER_OT_set_pivot_center,
    PROTEINBLENDER_OT_set_pivot_custom,
    # Brownian motion operators
    PROTEINBLENDER_OT_brownian_settings,
    PROTEINBLENDER_OT_brownian_disable,
    PROTEINBLENDER_OT_brownian_rebuild,
    PROTEINBLENDER_OT_brownian_clear_all,
    # Deposited biological assemblies
    *ASSEMBLY_CLASSES,
    *SYMMETRY_BEND_CLASSES,
    *SYMMETRY_AXIS_CLASSES,
    # The Symmetry Builder dialog and its in-dialog Apply
    *SYMMETRY_DIALOG_CLASSES,
    # The Filament builder: actin and microtubules, by length
    *FILAMENT_CLASSES,
    *SUBUNIT_CLASSES,
    # Domain Splitter dialog (row PropertyGroup first, then its operators)
    *DOMAIN_SPLITTER_CLASSES,
    # Per-item Visual Set-up dialog (proteins)
    *VISUAL_EDIT_CLASSES,
    *HETERO_EDIT_CLASSES,
    *OUTLINER_COLOR_CLASSES,
    *POSE_COLOR_CLASSES,
    *LIGHTING_CLASSES,
    *CONFORMATION_LIBRARY_CLASSES,
)
