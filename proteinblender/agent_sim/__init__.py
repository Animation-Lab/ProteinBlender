"""ProteinBlender Agent-Based Simulation subsystem.

Registers PropertyGroups, the ``PBBrainTree`` node editor, ``Agent Brains``
workspace helpers, transactional 3D Dock Edit Mode handlers, slotted-Action
baking handlers, ``pb_sim.*`` operators, and Scene panels in dependency order.
"""

import logging

logger = logging.getLogger(__name__)

_MODULE_ORDER = (
    "props",
    "brain_tree",
    "workspace",
    "docking",
    "bake",
    "operators",
    "panels",
)


def _import_submodule(name):
    import importlib
    return importlib.import_module(f".{name}", package=__name__)


def register():
    """Register all Agent Simulation submodules in dependency order."""
    registered = []
    try:
        for name in _MODULE_ORDER:
            mod = _import_submodule(name)
            fn = getattr(mod, "register", None)
            if fn is not None:
                fn()
            registered.append(mod)
    except Exception:
        for mod in reversed(registered):
            fn = getattr(mod, "unregister", None)
            if fn is not None:
                try:
                    fn()
                except Exception:
                    pass
        raise


def unregister():
    """Unregister all Agent Simulation submodules cleanly in reverse dependency order."""
    for name in reversed(_MODULE_ORDER):
        try:
            mod = _import_submodule(name)
        except Exception as exc:
            logger.warning("Could not import agent_sim.%s during unregister: %s", name, exc)
            continue
        fn = getattr(mod, "unregister", None)
        if fn is not None:
            try:
                fn()
            except Exception as exc:
                logger.warning("Error unregistering agent_sim.%s: %s", name, exc)
