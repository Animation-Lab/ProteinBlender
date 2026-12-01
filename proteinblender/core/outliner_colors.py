"""The color swatches on the Protein Outliner's rows.

Every protein, chain and domain row carries a ``row_color`` swatch
(`ProteinOutlinerItem.row_color`): click it, pick a color, and the item is
recolored on the spot - no dialog to open. This module owns both directions
of that binding:

* :func:`apply_row_color` - the property's update callback. Routes the pick
  through the same per-item apply helpers the Visual Set-up dialogs use, so a
  chain pick reaches every domain of the chain and a protein pick reaches the
  whole molecule.
* :func:`sync_outliner_colors` - reads what every row currently looks like
  back into its swatch. Called after an outliner rebuild and after anything
  else recolors objects (the Visual Set-up dialogs, the Domain Splitter), so
  the swatches track the viewport instead of going stale.

A mixed row shows up to four bands of its actual domain colors. The complete
palette and domain count are refreshed alongside the solid swatch; a click
opens a shared-color picker without changing any colors until the user picks.

Seeding a swatch is a property write like any other, so it would fire the
apply callback and repaint the item with its own color - worse, a mixed row
would be flattened to grey. The module guard suspends the callback while
swatches are being seeded, the same pattern the dialogs use.
"""

import json

import bpy

_state = {
    # True while sync_outliner_colors is writing swatches, so the writes do
    # not re-enter apply_row_color and repaint items with their own colors.
    "suspended": False,
}

# Row types that carry a color swatch. DNA/RNA strands and membranes color
# through their own builders; puppets have no color of their own. A HETERO row
# (a ligand, all of them, the ions or the water) shows its carbon color, or its
# solid color when it is not colored by element (core/hetero_groups.py).
COLORABLE_TYPES = ('PROTEIN', 'CHAIN', 'DOMAIN', 'MORPH_MEMBER', 'HETERO')


class _Suspend:
    def __enter__(self):
        _state["suspended"] = True

    def __exit__(self, *exc_info):
        _state["suspended"] = False
        return False


def row_has_swatch(item):
    """Whether this outliner row gets a color swatch.

    Reference rows (a chain shown again under a puppet) do not: their
    original row is the canonical place to recolor them.
    """
    return (item.item_type in COLORABLE_TYPES
            and "_ref_" not in item.item_id
            and item.item_id != "puppets_separator")


def palette_for_row(item):
    return json.loads(item.row_palette_json) if item.row_palette_json else []


def palette_description(item):
    count = len(palette_for_row(item))
    domains = item.row_domain_count
    noun = "ligand" if item.item_type == 'HETERO' else "domain"
    noun += "" if domains == 1 else "s"
    if count <= 1:
        return "Click to set a shared color"
    text = f"Multiple colors across {domains} {noun}. Click to set a shared color"
    if count > 4:
        text += f". Showing 4 of {count} colors"
    return text


def draw_row_swatch(layout, item):
    """Equal native color bands share one fixed-width swatch and color binding."""
    swatch = layout.row(align=True)
    swatch.ui_units_x = 1.0
    count = min(4, len(palette_for_row(item)))
    if count > 1:
        for band in range(count):
            part = swatch.row(align=True)
            part.scale_x = 1.0 / count
            part.prop(item, f"palette_color_{band}", text="")
    else:
        swatch.prop(item, "row_color", text="")


def apply_row_color(item, context):
    """Recolor everything ``item`` covers with its swatch's color."""
    if _state["suspended"] or not row_has_swatch(item):
        return

    from ..utils.scene_manager import ProteinBlenderScene
    from .visual_style import (apply_chain_color_direct,
                               apply_domain_color_direct,
                               apply_protein_color_direct)

    scene_manager = ProteinBlenderScene.get_instance()
    color = tuple(item.row_color)
    if item.item_type == 'PROTEIN':
        apply_protein_color_direct(scene_manager, item, color)
    elif item.item_type == 'CHAIN':
        apply_chain_color_direct(scene_manager, item, color)
    elif item.item_type == 'DOMAIN':
        apply_domain_color_direct(scene_manager, item, color)
    elif item.item_type == 'HETERO':
        # Keeps the group's mode: by element, only its carbons take the color
        # (with no carbons, every atom does).
        from .hetero_groups import row_objects, set_color
        for obj in row_objects(item):
            set_color(obj, color)
    elif item.item_type == 'MORPH_MEMBER':
        from .morphsets import row_member
        from .visual_style import apply_color_to_object
        member = row_member(context.scene, item.item_id)
        obj = member.get('object') if member is not None else None
        if obj is not None:
            apply_color_to_object(obj, color)

    # Recoloring one row moves what its relatives look like too: a domain
    # pick can turn its chain "mixed", a chain pick can un-mix its protein.
    sync_outliner_colors(context)

    for window in getattr(context.window_manager, "windows", []):
        for area in window.screen.areas:
            if area.type in ('VIEW_3D', 'PROPERTIES'):
                area.tag_redraw()


def sync_outliner_colors(context=None):
    """Point every row's swatch at the color its item currently shows."""
    if context is None:
        context = bpy.context
    scene = getattr(context, "scene", None)
    if scene is None or not hasattr(scene, "outliner_items"):
        return

    # Function-level import: operators.visual_edit reaches back into utils
    # and core at import time, and this module is imported during property
    # registration.
    from ..operators.visual_edit import appearance_objects_for_row, _rgba, MIXED_COLOR
    from .visual_style import get_object_color

    with _Suspend():
        for item in scene.outliner_items:
            if not row_has_swatch(item):
                continue
            if item.item_type == 'HETERO':
                _sync_group_swatch(item)
                continue
            objects = appearance_objects_for_row(context, item)
            if not objects:
                continue
            palette = list(dict.fromkeys(_rgba(get_object_color(obj)) for obj in objects))
            item.row_palette_json = json.dumps(palette)
            item.row_domain_count = len(objects)
            mixed = len(palette) > 1
            color = MIXED_COLOR if mixed else palette[0]
            current = tuple(round(float(c), 4) for c in item.row_color)
            wanted = tuple(round(float(c), 4) for c in color)
            if current != wanted:
                item.row_color = color


def _sync_group_swatch(item):
    """A ligand, ion or water swatch shows the one color its atoms are in, and
    the Ligands row's shows each color its ligands are in.

    Read from the group's own nodes: by element that is the carbon color, which
    the generic reader would not find on a group tree. By element with no
    carbon it is in no one color, and the swatch is the "mixed" grey. Call only
    while suspended.
    """
    from ..operators.visual_edit import MIXED_COLOR
    from .hetero_groups import row_objects, swatch_color
    objects = row_objects(item)
    palette = list(dict.fromkeys(
        tuple(round(float(c), 4) for c in swatch_color(obj) or MIXED_COLOR) for obj in objects))
    if not palette:
        return
    color = palette[0] if len(palette) == 1 else MIXED_COLOR
    item.row_palette_json = json.dumps(palette)
    item.row_domain_count = len(objects)
    if tuple(round(float(c), 4) for c in item.row_color) != tuple(round(float(c), 4) for c in color):
        item.row_color = color
