# proteinblender/core/__init__.py
from .molecule_wrapper import MoleculeWrapper
from .molecule_manager import MoleculeManager
from .pose_colors import PoseColorMember, PoseColorVariant

__all__ = ['MoleculeWrapper', 'MoleculeManager']

CLASSES = (
    PoseColorMember,
    PoseColorVariant,
)
