"""The Visual Set-up block shared by the per-item edit dialogs.

Color, representation, membrane force field, B-factor motion and pivot
used to live in one
selection-driven panel: pick rows in the Protein Outliner, then reach across
to a separate panel and hope it was talking about the rows you meant. They are now
edited *on the item*, from the pencil button on its own outliner row, and the
same block appears in all three dialogs:

    protein  ->  proteinblender.edit_protein_visuals
    chain    ->  proteinblender.edit_chain_domains   (the Domain Splitter)
    domain   ->  proteinblender.rename_domain

Two things this module has to work around, both of which fail silently rather
than raising (see ``operators/domain_splitter.py`` for the same two):

* the ``self`` Blender hands a property ``update=`` callback does not expose the
  operator's own methods, so every callback here routes through the live dialog
  recorded in ``_ACTIVE``;
* a plain class attribute is not reachable through that ``self`` either, so the
  re-entrancy guard is module state.

Only one dialog can be open at a time - they are all modal popups - so a single
module-level slot is exactly the right shape for "the dialog being edited".
"""

from bpy.types import Operator
from bpy.props import (
    BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty,
    StringProperty,
)

from ..core import hetero_groups, visual_style
from ..utils.scene_manager import ProteinBlenderScene, build_outliner_hierarchy
# Imported by module path, not through the package: ``operators/__init__`` is
# still executing when this module is first loaded, so anything routed through
# it would resolve against a half-built package.
from .pivot_operators import find_row, row_objects


# The dialog currently on screen. Set from invoke() and again from draw(),
# because Blender rebuilds the operator instance behind a props dialog and the
# one that ran invoke() is not always the one whose properties get edited.
_ACTIVE = {"dialog": None}

_state = {
    # Guards the update callbacks while a dialog is loading its own initial
    # values off the objects it is about to edit. Without it, seeding the
    # color field from the first target immediately writes that color back
    # to every target, which quietly flattens a multi-colored chain the
    # moment its dialog opens.
    "suspended": False,
    # The values the fields were seeded with, so execute() can tell an edit
    # from an untouched default. See commit_visual_edit for why that
    # distinction is the difference between "OK" and "flatten this chain".
    "seeded": None,
    # How many ligands, ions and waters the protein on screen has, counted once
    # when its dialog opens rather than on every redraw.
    "group_counts": {},
    # The kinds whose swatch opened on MIXED_COLOR: its ligands, say, are not
    # all one color. Cleared for a kind once a color is picked for it.
    "group_mixed": {},
}

# The protein pencil's Show checkboxes, in the order they are drawn.
_SHOW_FIELDS = (("show_ligands", hetero_groups.LIGAND),
                ("show_ions", hetero_groups.ION),
                ("show_water", hetero_groups.WATER))

# The swatch beside each, which colors all of that kind at once.
_COLOR_FIELDS = {hetero_groups.LIGAND: "ligands_color",
                 hetero_groups.ION: "ions_color",
                 hetero_groups.WATER: "water_color"}


# What the color swatch shows when the item's parts disagree. A swatch cannot
# render "mixed" the way the style dropdown can, so it shows a neutral grey and
# says so in a note beside it. Never applied on its own: see
# VisualEditMixin.commit_visual_edit.
MIXED_COLOR = (0.5, 0.5, 0.5, 1.0)

# Color channels are compared at this many decimals when deciding whether the
# parts of an item agree. Full float equality would call two domains painted
# from the same picker "different" over a rounding bit.
_COLOR_PLACES = 4


def _rgba(color):
    """A color as a comparable 4-tuple, tolerating a 3-component read."""
    channels = tuple(color)
    if len(channels) == 3:
        channels += (1.0,)
    return tuple(round(float(c), _COLOR_PLACES) for c in channels[:4])


def appearance_objects_for_row(context, row):
    """The objects that represent what ``row`` currently looks like.

    Not the same set an edit is *written* to (that is
    :func:`pivot_operators.row_objects`). A protein's molecule object is
    written to, but it is no witness: it keeps its own untouched Color Common
    node, whose carbon grey (0.202) appears nowhere on screen, and after a
    per-domain recolor its style is stale too. What draws a protein is its
    domains. Reading the molecule object instead showed a freshly imported
    4hhb - four chains in four distinct colors - as one dark grey.

    So a protein reads its domains, falling back to the molecule object only
    when it has none. A chain and a domain already resolve to what draws them.
    """
    if row is None:
        return []
    objects = row_objects(context, row)
    if row.item_type not in ('PROTEIN', 'DNA_RNA'):
        return objects

    molecule = ProteinBlenderScene.get_instance().molecules.get(row.item_id)
    parent = getattr(molecule, 'object', None) if molecule else None
    if parent is None:
        return objects
    domains = [obj for obj in objects if obj.name != parent.name]
    return domains or objects


def seed_from_objects(objects):
    """``(color, color_is_mixed, style)`` for a dialog opening on ``objects``.

    Both fields are read across *every* object, not off the first one, and
    both have an answer for "they disagree": the style dropdown has its
    "Multiple" entry, and the color swatch - which cannot render "mixed" -
    gets :data:`MIXED_COLOR` and a note. Showing one domain's color as if it
    spoke for the rest is a lie the user then commits by pressing OK.
    """
    if not objects:
        return MIXED_COLOR, False, ''

    colors = {_rgba(visual_style.get_object_color(obj)) for obj in objects}
    mixed = len(colors) > 1
    color = MIXED_COLOR if mixed else next(iter(colors))

    styles = {visual_style.get_object_style(obj) for obj in objects}
    styles.discard(None)
    style = styles.pop() if len(styles) == 1 else visual_style.MIXED_STYLE

    return color, mixed, style


def shared_group_color(objects):
    """``(color, mixed)`` for a swatch that colors all of ``objects`` (a
    protein's ligands, its ions or its water): the color they are all drawn
    in, a ligand's being its carbons', or :data:`MIXED_COLOR` and True while
    they differ. One drawn in no color of its own (by element, with no
    carbon) does not count."""
    colors = {_rgba(color) for color in map(hetero_groups.swatch_color, objects)
              if color is not None}
    if len(colors) == 1:
        return next(iter(colors)), False
    return MIXED_COLOR, len(colors) > 1


class _Suspend:
    def __enter__(self):
        _state["suspended"] = True

    def __exit__(self, *exc_info):
        _state["suspended"] = False
        return False


def active_dialog():
    return _ACTIVE["dialog"]


def _live():
    """The dialog an update callback should act on, or None."""
    if _state["suspended"]:
        return None
    return _ACTIVE["dialog"]


def _on_color_edited(_operator, context):
    dialog = _live()
    if dialog is not None:
        dialog.apply_visual_color(context)


def _style_items(self, _context):
    if getattr(self, "vs_style_is_mixed", False):
        return visual_style.NUMBERED_STYLE_ITEMS
    return visual_style.NUMBERED_REAL_STYLE_ITEMS


def _on_style_edited(_operator, context):
    dialog = _live()
    if dialog is not None:
        dialog.apply_visual_style(context)


def _on_force_field_edited(_operator, context):
    dialog = _live()
    if dialog is not None:
        dialog.apply_visual_force_field(context)


def _on_show_edited(_operator, context):
    dialog = _live()
    if dialog is not None and hasattr(dialog, 'apply_shown'):
        dialog.apply_shown(context)


def _on_group_color_edited(kind):
    def update(_operator, context):
        dialog = _live()
        if dialog is not None and hasattr(dialog, 'apply_group_color'):
            dialog.apply_group_color(context, kind)
    return update


def _group_color_property(kind, description):
    return FloatVectorProperty(
        name=f"{hetero_groups.KINDS[kind][1]} Color", description=description,
        subtype='COLOR', size=4, min=0.0, max=1.0, default=hetero_groups.KINDS[kind][3],
        options={'SKIP_SAVE'}, update=_on_group_color_edited(kind))


def _on_thermal_edited(_operator, context):
    dialog = _live()
    if dialog is not None and hasattr(dialog, 'apply_thermal'):
        dialog.apply_thermal(context)


class VisualEditMixin:
    """Color / style / force-field properties plus the block that draws them.

    A dialog mixes this in, points ``visual_row()`` at the outliner row it is
    editing, and calls ``load_visual_state()`` from ``invoke()`` and
    ``draw_visual_setup()`` from ``draw()``. Everything else - resolving the
    row to objects, applying edits live, the pivot buttons - is handled here.

    Deliberately not an ``Operator`` subclass: it is never registered, and a
    bare unregistered Operator subclass trips the repository contract that
    every first-party operator appears in a CLASSES inventory. Blender collects
    property annotations across the whole MRO, so these still register on each
    concrete dialog.
    """

    vs_color: FloatVectorProperty(
        name="Color",
        description="Color for every object this item covers",
        subtype='COLOR', size=4, min=0.0, max=1.0,
        default=(0.8, 0.1, 0.8, 1.0),
        update=_on_color_edited,
    )
    vs_style: EnumProperty(
        name="Representation",
        description="How this item is drawn",
        items=_style_items,
        default=visual_style.style_number('surface'),
        update=_on_style_edited,
    )
    # Set while the item's parts wear different styles, so the dropdown can
    # offer "Multiple" to show it; never a style to choose otherwise.
    vs_style_is_mixed: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})
    vs_force_field: BoolProperty(
        name="Membrane Force Field",
        description="Part the lipids of any membrane around this item",
        default=False,
        update=_on_force_field_edited,
    )
    vs_force_field_spacing: FloatProperty(
        name="Spacing (nm)",
        description="How far the lipids stand off",
        default=1.5, min=0.0, soft_max=10.0,
        update=_on_force_field_edited,
    )
    # Set while the swatch is showing MIXED_COLOR rather than a real color, so
    # draw() can say so. An operator property rather than module state because
    # Blender rebuilds the operator behind a props dialog and draw() has to be
    # able to ask the instance it is drawing.
    vs_color_is_mixed: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

    # B-factor motion, per item: a protein row sets every chain, a chain or
    # domain row only its own objects (asked for 2026-10-30: motion on the
    # flexible chain, not on the whole complex).
    bfactor_motion: BoolProperty(name='B-factor (Temperature) Motion',
        description='Animate gentle motion weighted by the imported temperature factors',
        default=False, update=_on_thermal_edited)
    bfactor_intensity: FloatProperty(name='Motion Intensity',
        description='Scale the jiggle amplitude: 0 is still, 1 is the imported B-factor strength, '
                    '2 is twice as much motion. This is an illustrative effect, not a temperature in kelvin',
        default=1.0, min=0.0, max=5.0, soft_max=2.0, precision=2,
        update=_on_thermal_edited)
    # Set while only some of the item's parts move; the checkbox cannot say so.
    vs_motion_is_mixed: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

    # ------------------------------------------------------------------
    # What the dialog is editing. Subclasses supply the row.
    # ------------------------------------------------------------------

    def visual_row(self, context):
        """The outliner row this dialog edits, or None."""
        raise NotImplementedError

    def visual_objects(self, context):
        """Every Blender object the row draws through.

        ``row_objects``, not ``row_pivot_objects``: a color or a style has to
        reach every domain of a protein, whereas its *pivot* may only be
        written to the molecule object. Using the pivot set here left a
        protein's domains wearing their old color.
        """
        row = self.visual_row(context)
        if row is None:
            return []
        return row_objects(context, row)

    def appearance_objects(self, context):
        """What the item currently looks like. See
        :func:`appearance_objects_for_row`."""
        return appearance_objects_for_row(context, self.visual_row(context))

    def force_field_objects(self, context):
        """The objects the membrane force field is set on - a narrower set.

        Color, style and pivot are properties of *everything* a row draws,
        so they go to every object. A force field is not: it plants a hidden
        anchor Empty that the membrane parts around, and one protein wants one
        anchor at its centre, not one per domain. So a protein row owns its
        force field through the molecule object alone. A chain does keep one
        per domain - the domains of a split chain move independently, and a
        single anchor could not follow them.
        """
        row = self.visual_row(context)
        if row is not None and row.item_type in ('PROTEIN', 'DNA_RNA'):
            molecule = ProteinBlenderScene.get_instance().molecules.get(
                row.item_id)
            obj = getattr(molecule, 'object', None) if molecule else None
            return [obj] if obj is not None and obj.type == 'MESH' else []
        return [obj for obj in self.visual_objects(context)
                if obj.type == 'MESH']

    # ------------------------------------------------------------------
    # Seeding the fields from what is already on screen
    # ------------------------------------------------------------------

    def load_visual_state(self, context):
        """Fill the fields from what the item currently looks like.

        Both fields are read across *every* object that draws the item, not
        off the first one, and both have an answer for "they disagree":

        * style falls back to the "Multiple" entry in the dropdown;
        * color falls back to :data:`MIXED_COLOR`, a neutral grey, with a
          note beside it. A color swatch has no way to render "mixed", and
          showing one domain's color as if it spoke for the rest is a lie the
          user then commits by pressing OK.

        Neither placeholder is ever applied on the way out: ``commit_visual_edit``
        only writes fields that differ from what they were seeded with, so a
        dialog opened and OK'd without a choice leaves the variety intact.

        Suspended throughout: these writes are property writes like any other,
        and unguarded they would fire the apply callbacks and flatten exactly
        the variety they are trying to report.
        """
        objects = self.appearance_objects(context)
        if not objects:
            return

        color, mixed, style = seed_from_objects(objects)

        with _Suspend():
            for index in range(4):
                self.vs_color[index] = color[index]
            self.vs_color_is_mixed = mixed
            # First: "Multiple" is only a value the dropdown can hold while
            # it is offered.
            self.vs_style_is_mixed = style == visual_style.MIXED_STYLE
            self.vs_style = style

            owners = self.force_field_objects(context)
            first_owner = owners[0] if owners else objects[0]
            self.vs_force_field = bool(
                getattr(first_owner, "pb_force_field_enabled", False))
            self.vs_force_field_spacing = float(
                getattr(first_owner, "pb_force_field_spacing", 1.5))

            from ..core import thermal_motion
            moving = [obj for obj in objects if thermal_motion.is_enabled(obj)]
            self.bfactor_motion = bool(moving) and len(moving) == len(objects)
            self.vs_motion_is_mixed = bool(moving) and len(moving) < len(objects)
            self.bfactor_intensity = (thermal_motion.intensity_of(moving[0])
                                      if moving else 1.0)

        _state["seeded"] = self.visual_snapshot()

    def visual_snapshot(self):
        """The fields as plain comparable values."""
        return {
            "color": tuple(round(channel, 6) for channel in self.vs_color),
            "style": self.vs_style,
            "force_field": bool(self.vs_force_field),
            "spacing": round(float(self.vs_force_field_spacing), 6),
            "motion": bool(self.bfactor_motion),
            "intensity": round(float(self.bfactor_intensity), 6),
        }

    # ------------------------------------------------------------------
    # Applying edits, live
    # ------------------------------------------------------------------

    def before_visual_edit(self, context):
        """Hook for a dialog that has to get out of its own way first.

        The Domain Splitter overrides it: it ghosts and re-colors the chain
        while a boundary is being dragged, and restores those colors when it
        closes. A color set on top of a live preview would be restored right
        back off again, so the preview is dropped before the edit lands.
        """

    def apply_visual_color(self, context):
        self.before_visual_edit(context)
        for obj in self.visual_objects(context):
            visual_style.apply_color_to_object(obj, self.vs_color)
        # Whatever the parts disagreed about, they now agree on this.
        self.vs_color_is_mixed = False
        self._after_visual_edit(context)

    def apply_visual_style(self, context):
        # "Multiple" means "these objects disagree"; it is a thing the list
        # can display, not a style anything can be set to.
        if self.vs_style in ('', visual_style.MIXED_STYLE):
            return
        self.before_visual_edit(context)
        row = self.visual_row(context)
        for obj in self.visual_objects(context):
            visual_style.apply_style_to_object(obj, self.vs_style)
        # The parts agree now, so "Multiple" leaves the list.
        self.vs_style_is_mixed = False
        self._persist_style(context, row)
        self._after_visual_edit(context)

    def apply_visual_force_field(self, context):
        for obj in self.force_field_objects(context):
            # Assigning re-runs the property's own update, which is what
            # rebuilds the membranes; only write when it actually changes.
            if getattr(obj, "pb_force_field_enabled", False) != self.vs_force_field:
                obj.pb_force_field_enabled = self.vs_force_field
            if obj.pb_force_field_enabled:
                obj.pb_force_field_spacing = self.vs_force_field_spacing
        self._after_visual_edit(context)

    def thermal_objects(self, context):
        """The objects B-factor motion is set on: everything the row draws."""
        return self.visual_objects(context)

    def apply_thermal(self, context):
        """Set motion on this item's objects.

        A field the caller did not set is left alone, so a script that only
        passes an intensity changes the strength of what already moves and
        turns nothing on.
        """
        from ..core import thermal_motion
        enabled = (self.bfactor_motion
                   if self.properties.is_property_set('bfactor_motion') else None)
        intensity = (self.bfactor_intensity
                     if self.properties.is_property_set('bfactor_intensity') else None)
        thermal_motion.set_objects(self.thermal_objects(context), enabled, intensity)
        if enabled is not None:
            self.vs_motion_is_mixed = False
        self._after_visual_edit(context)

    def _persist_style(self, context, row):
        """Mirror the new style onto the model, not just the node trees.

        ``Domain.style`` / ``MoleculeWrapper.style`` are what a save/load and
        a newly-created domain inherit from; writing only the geometry nodes
        leaves the next domain built on this chain wearing the old style.
        """
        scene_manager = ProteinBlenderScene.get_instance()
        if row is not None and row.item_type in ('PROTEIN', 'DNA_RNA'):
            molecule = scene_manager.molecules.get(row.item_id)
            if molecule is None:
                return
            molecule.style = self.vs_style
            for domain in molecule.domains.values():
                domain.style = self.vs_style
            return

        # Chains, domains, and the row-less case: match by object name, which
        # works whatever the dialog resolved its objects through.
        names = {obj.name for obj in self.visual_objects(context)}
        for molecule in scene_manager.molecules.values():
            for domain in getattr(molecule, 'domains', {}).values():
                obj = getattr(domain, 'object', None)
                if obj is not None and obj.name in names:
                    domain.style = self.vs_style

    def _after_visual_edit(self, context):
        # Keep the outliner's color swatches pointing at what the items now
        # look like - a dialog edit changes them out from under the rows.
        from ..core.outliner_colors import sync_outliner_colors
        sync_outliner_colors(context)

        for window in getattr(context.window_manager, "windows", []):
            for area in window.screen.areas:
                if area.type in ('VIEW_3D', 'PROPERTIES'):
                    area.tag_redraw()

    # ------------------------------------------------------------------
    # Drawing
    # ------------------------------------------------------------------

    def draw_visual_setup(self, layout, context, *, show_color=True, show_pivot=True):
        """The Visual Set-up block: color, representation, motion, pivot."""
        _ACTIVE["dialog"] = self

        row = self.visual_row(context)
        objects = self.visual_objects(context)

        box = layout.box()
        box.label(text="Visual Set-up", icon='SHADING_RENDERED')

        if not objects:
            box.label(text="Nothing to style on this item", icon='INFO')
            return

        grid = box.row(align=True)
        if show_color:
            left = grid.column(align=True)
            left.label(text="Color", icon='COLOR')
            left.prop(self, "vs_color", text="")
        right = grid.column(align=True)
        right.label(text="Representation", icon='MESH_UVSPHERE')
        right.prop(self, "vs_style", text="")

        # The style dropdown says "Multiple" for itself; the swatch cannot, so
        # the grey placeholder is spelled out rather than passing for a color
        # the item actually has.
        if show_color and self.vs_color_is_mixed:
            box.label(text="Multiple colors: pick one to apply it to all.",
                      icon='INFO')

        # Straight into the box, like the color note: a label in a nested
        # column is drawn brighter than one in the box itself.
        box.separator()
        box.prop(self, 'bfactor_motion')
        if self.vs_motion_is_mixed:
            box.label(text="Only some parts move: tick to move them all.",
                      icon='INFO')
        if self.bfactor_motion:
            box.prop(self, 'bfactor_intensity', slider=True)
            box.label(text='Play the timeline to see temperature motion.',
                      icon='INFO')

        if show_pivot:
            box.separator()
            pivot = box.column(align=True)
            pivot.label(text="Pivot Point", icon='PIVOT_CURSOR')
            # First / Center / Last only. "Custom" is not a fourth choice here: it
            # is a placement *mode* that needs the viewport and the move gizmo, and
            # launching it from a dialog would tear it straight back down when the
            # dialog closed. It lives on the outliner row instead, where the button
            # stays on screen for the whole placement.
            buttons = pivot.row(align=True)
            buttons.scale_y = 1.2
            for operator_id, label in (("proteinblender.set_pivot_first", "Start"),
                                       ("proteinblender.set_pivot_center", "Center"),
                                       ("proteinblender.set_pivot_last", "End")):
                operator = buttons.operator(operator_id, text=label)
                operator.item_id = row.item_id if row is not None else ""


    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def begin_visual_edit(self, context):
        """Call from ``invoke()``, after the row is resolvable."""
        _ACTIVE["dialog"] = self
        self.load_visual_state(context)

    def end_visual_edit(self):
        """Call from ``execute()`` and ``cancel()``.

        Every edit has already been applied live, so there is nothing to
        commit here - this only lets go of the dialog so a stale instance
        cannot be handed a later callback.

        Cleared unconditionally rather than only when the slot still holds
        *this* instance: Blender rebuilds the operator behind a props dialog,
        so "this instance" is not a question the slot can answer, and only one
        dialog is ever open at a time anyway.
        """
        _ACTIVE["dialog"] = None
        _state["seeded"] = None

    def commit_visual_edit(self, context):
        """Apply, from ``execute()``, the fields the *user* actually chose.

        Two things have to be told apart here, and getting either wrong is a
        silent data loss rather than an error.

        A field is only applied when the caller set it. Headless Blender
        routes INVOKE_DEFAULT straight to execute(), so a script never gets
        the seeding invoke() does, and applying unconditionally there would
        paint the default purple over an object whose color the caller never
        mentioned.

        A field is also only applied when it *differs from what it was seeded
        with*. Opening a dialog writes every field, which marks them all set,
        so "set" alone cannot distinguish a choice from a default. A chain
        whose domains are different colors shows the first domain's color -
        the field has nowhere to display "mixed" - and re-applying that on the
        way out would repaint the whole chain in it. Pressing OK without
        touching anything has to change nothing.
        """
        seeded = _state["seeded"]
        current = self.visual_snapshot()

        def chosen(prop, key):
            if not self.properties.is_property_set(prop):
                return False
            return seeded is None or seeded[key] != current[key]

        if chosen("vs_color", "color"):
            self.apply_visual_color(context)
        if chosen("vs_style", "style"):
            self.apply_visual_style(context)
        if (chosen("vs_force_field", "force_field")
                or chosen("vs_force_field_spacing", "spacing")):
            self.apply_visual_force_field(context)
        if chosen("bfactor_motion", "motion") or chosen("bfactor_intensity", "intensity"):
            self.apply_thermal(context)


class PROTEINBLENDER_OT_edit_protein_visuals(VisualEditMixin, Operator):
    """Edit this protein's color and representation"""
    bl_idname = "proteinblender.edit_protein_visuals"
    bl_label = "Edit Protein"
    bl_options = {'REGISTER', 'UNDO'}

    item_id: StringProperty(
        name="Protein Row",
        description="item_id of the protein row in the Protein Outliner")

    show_ligands: BoolProperty(
        name="Ligands", default=False, options={'SKIP_SAVE'}, update=_on_show_edited,
        description="Draw the structure's bound ligands and cofactors, and list them in the PB Outliner")
    show_ions: BoolProperty(
        name="Ions", default=False, options={'SKIP_SAVE'}, update=_on_show_edited,
        description="Draw the structure's ions, and list them in the PB Outliner")
    show_water: BoolProperty(
        name="Water", default=False, options={'SKIP_SAVE'}, update=_on_show_edited,
        description="Draw the structure's water molecules, and list them in the PB Outliner")
    ligands_color: _group_color_property(
        hetero_groups.LIGAND, "Color every ligand: its carbons, or every atom of one not "
                              "colored by element")
    ions_color: _group_color_property(hetero_groups.ION, "Color all the ions")
    water_color: _group_color_property(hetero_groups.WATER, "Color all the water")

    def visual_row(self, context):
        return find_row(context.scene, self.item_id)

    # ------------------------------------------------------------------
    # Show: the structure's ligands, ions and water
    # ------------------------------------------------------------------

    def _molecule(self, context):
        row = self.visual_row(context)
        return (ProteinBlenderScene.get_instance().molecules.get(row.item_id)
                if row is not None else None)

    def _groups(self, context):
        molecule = self._molecule(context)
        return hetero_groups.group_objects(molecule) if molecule is not None else {}

    def apply_shown(self, context, fields=None):
        """Show or hide the groups as ticked (``fields``: only these)."""
        groups = self._groups(context)
        changed = False
        for field, kind in _SHOW_FIELDS:
            if fields is not None and field not in fields:
                continue
            for obj in groups.get(kind, ()):
                if hetero_groups.is_shown(obj) != getattr(self, field):
                    hetero_groups.set_shown(obj, getattr(self, field))
                    changed = True
        if changed:
            build_outliner_hierarchy(context)
            self._after_visual_edit(context)

    def apply_group_color(self, context, kind):
        """Color all of the protein's ligands, ions or water at once: what each
        one's own swatch does, a ligand keeping its other elements' colors."""
        color = getattr(self, _COLOR_FIELDS[kind])
        for obj in self._groups(context).get(kind, ()):
            hetero_groups.set_color(obj, color)
        _state["group_mixed"][kind] = False
        self._after_visual_edit(context)

    def load_visual_state(self, context):
        groups = self._groups(context)
        molecule = self._molecule(context)
        _state["group_counts"] = (hetero_groups.counts(molecule)
                                  if molecule is not None else {})
        _state["group_mixed"] = {}
        with _Suspend():
            for field, kind in _SHOW_FIELDS:
                setattr(self, field,
                        any(hetero_groups.is_shown(obj) for obj in groups.get(kind, ())))
                color, mixed = shared_group_color(groups.get(kind, ()))
                setattr(self, _COLOR_FIELDS[kind], color)
                _state["group_mixed"][kind] = mixed
        VisualEditMixin.load_visual_state(self, context)

    def visual_snapshot(self):
        return {**VisualEditMixin.visual_snapshot(self),
                **{field: bool(getattr(self, field)) for field, _kind in _SHOW_FIELDS},
                **{field: tuple(round(channel, 6) for channel in getattr(self, field))
                   for field in _COLOR_FIELDS.values()}}

    def commit_visual_edit(self, context):
        seeded = _state["seeded"]
        VisualEditMixin.commit_visual_edit(self, context)
        current = self.visual_snapshot()

        def chosen(field):
            return (self.properties.is_property_set(field)
                    and (seeded is None or seeded.get(field) != current[field]))

        shown = [field for field, _kind in _SHOW_FIELDS if chosen(field)]
        if shown:
            self.apply_shown(context, shown)
        # After the ticks: a kind ticked for the first time has its objects now.
        for kind, field in _COLOR_FIELDS.items():
            if chosen(field):
                self.apply_group_color(context, kind)

    def draw_shown(self, layout):
        counts = _state["group_counts"]
        if not counts:
            return
        box = layout.box()
        box.label(text="Show", icon='HIDE_OFF')
        # Built as Visual Set-up's Color and Representation are, so the
        # swatches start where its dropdown does.
        grid = box.row(align=True)
        ticks, swatches = grid.column(align=True), grid.column(align=True)
        differ = []
        for field, kind in _SHOW_FIELDS:
            if kind not in counts:
                continue
            label = hetero_groups.KINDS[kind][1]
            ticks.prop(self, field, text=f"{label} ({counts[kind]})")
            # The swatch colors all of them; greyed while they are not shown.
            swatch = swatches.row(align=True)
            swatch.enabled = bool(getattr(self, field))
            swatch.prop(self, _COLOR_FIELDS[kind], text="")
            if getattr(self, field) and _state["group_mixed"].get(kind):
                differ.append(label)
        # The swatch cannot say "mixed"; the grey it shows is spelled out.
        for label in differ:
            box.label(text=f"{label} differ in color: pick one to apply it to all.",
                      icon='INFO')

    def invoke(self, context, event):
        if self.visual_row(context) is None:
            self.report({'ERROR'}, "Could not resolve the protein to edit")
            return {'CANCELLED'}
        self.begin_visual_edit(context)
        return context.window_manager.invoke_props_dialog(self, width=420)

    def check(self, context):
        """Re-draw after any field changes.

        The force-field spacing slider only exists while the toggle is on, so
        the dialog has to be re-laid-out when it flips.
        """
        return True

    def draw(self, context):
        layout = self.layout
        row = self.visual_row(context)
        if row is not None:
            layout.label(text=row.name, icon=row.icon or 'MESH_DATA')
        self.draw_visual_setup(layout, context, show_pivot=False)
        self.draw_shown(layout)

    def execute(self, context):
        row = self.visual_row(context)
        if row is None:
            self.end_visual_edit()
            self.report({'ERROR'}, "Could not resolve the protein to edit")
            return {'CANCELLED'}
        self.commit_visual_edit(context)
        self.end_visual_edit()
        return {'FINISHED'}

    def cancel(self, context):
        self.end_visual_edit()


CLASSES = [
    PROTEINBLENDER_OT_edit_protein_visuals,
]
