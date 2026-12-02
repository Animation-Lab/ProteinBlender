"""The pencil and the trash on a ligand's row, and the pencil on Ions and Water.

The pencil is a smaller cousin of the Visual Set-up block
(operators/visual_edit.py). A ligand is not a protein part: it has no backbone
to draw as a cartoon, no B-factor motion worth animating and no chain of its
own, so it gets its own dialog with only the choices that make sense:

* Name, on one ligand;
* Representation, limited per kind (core.hetero_groups.STYLES_FOR_KIND);
* Color, by element (carbon takes the color, N/O/P/S keep theirs) or solid;
* Size, scaling the spheres and bonds of whichever style is drawn.

It edits a list of objects: where they differ, a field says so and changes
nothing until it is set. Each row has one object.

The look is edited live, as in the other pencil dialogs; the name is taken when
the dialog is confirmed. Every value lives on the group's node tree, so all of
it can be keyed from Create Keyframe.

The same two Blender quirks as visual_edit.py apply: an ``update=`` callback's
``self`` cannot reach the operator's methods, so callbacks go through the live
dialog recorded in ``_ACTIVE``, and seeding the fields from the object must not
fire those callbacks.
"""

import bpy
from bpy.types import Operator
from bpy.props import BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty, StringProperty

from ..core import hetero_groups, visual_style
from ..utils.scene_manager import ProteinBlenderScene, build_outliner_hierarchy
from .pivot_operators import find_row
from .visual_edit import MIXED_COLOR

_ACTIVE = {"dialog": None, "suspended": False}
# The open dialog's fields that its objects differ in.
_MIXED = {"style": False, "color": False, "element": False, "size": False}


def _ligand(row):
    """The object of a row that is one ligand, else None."""
    objects = hetero_groups.row_objects(row) if row is not None and row.object_name else []
    return objects[0] if objects and hetero_groups.is_ligand(objects[0]) else None


def is_ligand_row(row):
    """Whether this row is one ligand, which can be renamed and deleted."""
    return _ligand(row) is not None


def styles_for(row):
    """The style identifiers offered for this row, in menu order."""
    objects = hetero_groups.row_objects(row)
    kind = hetero_groups.kind_of(objects[0]) if objects else None
    return list(hetero_groups.STYLES_FOR_KIND.get(kind, ()))


_LABELS = {identifier: (name, description)
           for identifier, name, description in visual_style.STYLE_ITEMS}
# Every identifier keeps one fixed number, so the dynamic enum's stored value
# never points at a different style when the list is filtered.
_NUMBERS = {identifier: number for number, (identifier, *_rest)
            in enumerate(visual_style.REAL_STYLE_ITEMS)}
_NUMBERS[visual_style.MIXED_STYLE] = len(_NUMBERS)

_ITEMS_CACHE = []   # Blender requires dynamic enum strings to stay referenced


def _style_items(self, context):
    row = find_row(context.scene, self.item_id) if context else None
    offered = styles_for(row) or [s for s in _NUMBERS if s != visual_style.MIXED_STYLE]
    if _MIXED["style"] and _ACTIVE["dialog"] is not None:
        offered = [visual_style.MIXED_STYLE, *offered]
    items = [(s, *_LABELS[s], _NUMBERS[s]) for s in offered]
    _ITEMS_CACHE[:] = items
    return items


def _live():
    return None if _ACTIVE["suspended"] else _ACTIVE["dialog"]


def _on_style(_self, context):
    dialog = _live()
    if dialog is not None:
        dialog.apply_style(context)


def _on_color(_self, context):
    dialog = _live()
    if dialog is not None:
        dialog.apply_color(context)


def _on_element(_self, context):
    dialog = _live()
    if dialog is not None:
        dialog.apply_element(context)


def _on_size(_self, context):
    dialog = _live()
    if dialog is not None:
        dialog.apply_size(context)


class PROTEINBLENDER_OT_edit_hetero_group(Operator):
    """Change how this protein's ligands, ions or water are drawn"""
    bl_idname = "proteinblender.edit_hetero_group"
    bl_label = "Edit Ligands / Ions / Water"
    bl_options = {'REGISTER', 'UNDO'}

    item_id: StringProperty(name="Row", description="item_id of the ligand, Ligands, Ions or Water row")

    new_name: StringProperty(name="Name", options={'SKIP_SAVE'},
                             description="What the PB Outliner calls this ligand")
    vs_style: EnumProperty(name="Representation", description="How these atoms are drawn",
                           items=_style_items, update=_on_style)
    vs_color: FloatVectorProperty(
        name="Color", subtype='COLOR', size=4, min=0.0, max=1.0,
        default=(0.2, 0.78, 0.35, 1.0), update=_on_color,
        description="Carbon color when coloring by element, otherwise the color of every atom")
    vs_by_element: BoolProperty(
        name="Color by Element", default=True, update=_on_element,
        description="Keep nitrogen blue, oxygen red and so on; only carbons take the color")
    vs_size: FloatProperty(
        name="Size", default=1.0, min=0.0, soft_min=0.1, soft_max=3.0, max=10.0,
        precision=2, update=_on_size,
        description="Scale the atoms and bonds: 1 is the representation's own size")

    @classmethod
    def description(cls, context, properties):
        row = find_row(context.scene, properties.item_id)
        if is_ligand_row(row):
            return "Change this ligand's name and how it is drawn"
        return cls.__doc__

    # ------------------------------------------------------------------

    def _row(self, context):
        return find_row(context.scene, self.item_id)

    def _objects(self, context):
        return hetero_groups.row_objects(self._row(context))

    def apply_style(self, context):
        if self.vs_style == visual_style.MIXED_STYLE:
            return
        for obj in self._objects(context):
            # The Size node is not part of the style, so the new style is
            # drawn at the size the group already had.
            hetero_groups.set_style(obj, self.vs_style)
        _MIXED["style"] = False
        _redraw(context)

    def apply_color(self, context):
        for obj in self._objects(context):
            element = hetero_groups.by_element(obj) if _MIXED["element"] else self.vs_by_element
            hetero_groups.set_color(obj, self.vs_color, element=element)
        _MIXED["color"] = False
        _redraw(context)

    def apply_element(self, context):
        for obj in self._objects(context):
            # Each keeps its own color.
            color = hetero_groups.get_color(obj) or self.vs_color
            hetero_groups.set_color(obj, color, element=self.vs_by_element)
        _MIXED["element"] = False
        _redraw(context)

    def apply_size(self, context):
        for obj in self._objects(context):
            hetero_groups.set_size(obj, self.vs_size)
        _MIXED["size"] = False
        _redraw(context)

    def apply_name(self, context):
        row = self._row(context)
        obj = _ligand(row)
        if obj is None or not self.new_name.strip():
            return
        wrapper = ProteinBlenderScene.get_instance().molecules.get(obj.get(hetero_groups.OWNER_PROP))
        if wrapper is not None:
            hetero_groups.rename(wrapper, obj, self.new_name)
            build_outliner_hierarchy(context)

    def _seed(self, context):
        row, objects = self._row(context), self._objects(context)

        def seen(read):
            values = [read(obj) for obj in objects]
            return values[0], any(value != values[0] for value in values)

        _ACTIVE["suspended"] = True
        try:
            style, _MIXED["style"] = seen(hetero_groups.get_style)
            if _MIXED["style"]:
                self.vs_style = visual_style.MIXED_STYLE
            elif style in styles_for(row):
                self.vs_style = style
            color, _MIXED["color"] = seen(_color)
            if _MIXED["color"]:
                self.vs_color = MIXED_COLOR
            elif color is not None:
                self.vs_color = color
            self.vs_by_element, _MIXED["element"] = seen(hetero_groups.by_element)
            self.vs_size, _MIXED["size"] = seen(lambda obj: round(hetero_groups.get_size(obj), 4))
            ligand = _ligand(row)
            self.new_name = hetero_groups.ligand_name(ligand) if ligand is not None else ""
        finally:
            _ACTIVE["suspended"] = False

    # ------------------------------------------------------------------

    def invoke(self, context, event):
        if not self._objects(context):
            self.report({'ERROR'}, "Could not find the ligands, ions or water to edit")
            return {'CANCELLED'}
        _ACTIVE["dialog"] = self
        self._seed(context)
        row = self._row(context)
        what = "Ligand" if is_ligand_row(row) else row.name.split(" (")[0]
        return context.window_manager.invoke_props_dialog(self, width=360, title=f"Edit {what}")

    def check(self, context):
        return True

    def draw(self, context):
        _ACTIVE["dialog"] = self
        layout = self.layout
        row, objects = self._row(context), self._objects(context)
        if not objects:
            return
        if is_ligand_row(row):
            layout.prop(self, "new_name")
        else:
            layout.label(text=row.name, icon=row.icon or 'PHYSICS')
        box = layout.box()
        box.label(text="Visual Set-up", icon='SHADING_RENDERED')

        styles = box.column(align=True)
        styles.label(text="Representation", icon='MESH_UVSPHERE')
        styles.prop(self, "vs_style", text="")
        # A single entry is still shown, greyed, so it is clear what draws them.
        styles.enabled = len(styles_for(row)) > 1

        box.separator()
        colors = box.column(align=True)
        elements = set().union(*(hetero_groups.elements(obj) for obj in objects))
        carbons = hetero_groups.CARBON in elements
        label = "Carbon Color" if self.vs_by_element and carbons else "Color"
        colors.label(text=f"{label} (multiple)" if _MIXED["color"] else label, icon='COLOR')
        field = colors.row()
        field.prop(self, "vs_color", text="")
        # By element with no carbon, nothing is drawn in it.
        field.enabled = carbons or not self.vs_by_element
        # One element (water) has nothing to tell apart.
        if len(elements) > 1 or self.vs_by_element:
            colors.prop(self, "vs_by_element", text="Color by Element (multiple)"
                        if _MIXED["element"] else "Color by Element")

        box.separator()
        box.prop(self, "vs_size", slider=True,
                 text="Size (multiple)" if _MIXED["size"] else "Size")
        box.label(text="Visibility, color and size can be keyed in Create Keyframe.",
                  icon='KEYFRAME')

    def execute(self, context):
        """Headless and scripted calls land here without invoke: apply what
        the caller set. From the dialog, everything but the name is already
        applied."""
        objects = self._objects(context)
        try:
            if not objects:
                self.report({'ERROR'}, "Could not find the ligands, ions or water to edit")
                return {'CANCELLED'}
            props = self.properties
            if _ACTIVE["dialog"] is None:
                for field in _MIXED:
                    _MIXED[field] = False
                if props.is_property_set("vs_style"):
                    self.apply_style(context)
                if props.is_property_set("vs_color") or props.is_property_set("vs_by_element"):
                    element = (self.vs_by_element if props.is_property_set("vs_by_element")
                               else None)
                    for obj in objects:
                        color = (self.vs_color if props.is_property_set("vs_color")
                                 else hetero_groups.get_color(obj))
                        hetero_groups.set_color(obj, color, element=element)
                if props.is_property_set("vs_size"):
                    self.apply_size(context)
                _redraw(context)
            if props.is_property_set("new_name"):
                self.apply_name(context)
            return {'FINISHED'}
        finally:
            _ACTIVE["dialog"] = None

    def cancel(self, context):
        _ACTIVE["dialog"] = None


class PROTEINBLENDER_OT_delete_ligand(Operator):
    """Delete this ligand"""
    bl_idname = "proteinblender.delete_ligand"
    bl_label = "Delete Ligand"
    bl_options = {'REGISTER', 'UNDO'}

    item_id: StringProperty(name="Row", description="item_id of the ligand's row")

    def invoke(self, context, event):
        row = find_row(context.scene, self.item_id)
        return context.window_manager.invoke_confirm(
            self, event, title=f"Delete {row.name}" if row is not None else self.bl_label)

    def execute(self, context):
        row = find_row(context.scene, self.item_id)
        obj = _ligand(row)
        if obj is None:
            self.report({'ERROR'}, "Could not find the ligand to delete")
            return {'CANCELLED'}
        name = row.name
        hetero_groups.delete_ligand(obj)
        build_outliner_hierarchy(context)
        self.report({'INFO'}, f"Deleted {name}")
        return {'FINISHED'}


def _color(obj):
    color = hetero_groups.get_color(obj)
    return tuple(round(float(c), 4) for c in color) if color is not None else None


def _redraw(context):
    # The row's swatch shows the group's color, so it follows the dialog.
    from ..core.outliner_colors import sync_outliner_colors
    sync_outliner_colors(context)
    for window in getattr(context.window_manager, "windows", []):
        for area in window.screen.areas:
            if area.type in ('VIEW_3D', 'PROPERTIES'):
                area.tag_redraw()


CLASSES = [PROTEINBLENDER_OT_edit_hetero_group, PROTEINBLENDER_OT_delete_ligand]
