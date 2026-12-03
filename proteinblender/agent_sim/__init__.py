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


def _force_unregister_classes(mod):
    """Unregister whatever of ``mod.CLASSES`` is still registered.

    Idempotent safety net for a module whose own ``register()`` raised half
    way through its class loop (or whose ``unregister()`` raised early), so a
    retry never trips over a stale, already-registered class.
    """
    try:
        import bpy
    except ImportError:
        return
    for cls in reversed(tuple(getattr(mod, "CLASSES", ()) or ())):
        if getattr(cls, "is_registered", False):
            try:
                bpy.utils.unregister_class(cls)
            except Exception as exc:
                logger.warning("Could not unregister %s: %s", getattr(cls, "__name__", cls), exc)


def _unwind(mods):
    for mod in reversed(mods):
        fn = getattr(mod, "unregister", None)
        if fn is not None:
            try:
                fn()
            except Exception as exc:
                logger.warning("Error unwinding %s: %s", getattr(mod, "__name__", mod), exc)
        _force_unregister_classes(mod)


def register():
    """Register all Agent Simulation submodules in dependency order.

    If any module fails (including half way through its own class loop), the
    failing module *and* every module registered before it are unwound so a
    retry starts from a clean slate.
    """
    attempted = []
    try:
        for name in _MODULE_ORDER:
            mod = _import_submodule(name)
            attempted.append(mod)
            fn = getattr(mod, "register", None)
            if fn is not None:
                fn()
    except Exception:
        _unwind(attempted)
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
        _force_unregister_classes(mod)
