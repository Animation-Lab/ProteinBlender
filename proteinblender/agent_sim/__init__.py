"""Agent simulations: puppets as agents, brains that pick their saved poses.

``engine`` is the bpy-free simulation, ``props`` the stored setup, ``build``
turns puppets and poses into agents and the result into keyframed copies,
``operators`` and ``panels`` are the Agents and Simulation menus.
"""


def register():
    from . import operators, panels, props
    props.register()
    operators.register()
    panels.register()


def unregister():
    from . import operators, panels, props
    panels.unregister()
    operators.unregister()
    props.unregister()
