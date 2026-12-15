import bpy
from bpy.props import StringProperty, EnumProperty, BoolProperty, IntProperty, FloatProperty, FloatVectorProperty, CollectionProperty
from bpy.types import PropertyGroup

# REMOVED: on_outliner_selection_change callback
# We no longer use row selection - only checkbox selection is allowed
# This prevents confusion between row highlighting and actual selection state

def _on_row_color_edited(item, context):
    """A color picked on an outliner row's swatch: apply it to the item.

    The logic lives in core.outliner_colors (with a guard that keeps swatch
    *seeding* from re-applying colors); imported lazily because properties
    register before the rest of the package is importable.
    """
    from ..core.outliner_colors import apply_row_color
    apply_row_color(item, context)



def _palette_get(index):
    def get(item):
        from ..core.outliner_colors import palette_for_row
        colors = palette_for_row(item)
        return colors[index] if index < len(colors) else tuple(item.row_color)
    return get


def _palette_set(item, value):
    # Every band edits the shared color, just like the solid row swatch.
    item.row_color = value


class ProteinOutlinerItem(PropertyGroup):
    """Unified item for protein outliner display"""
    item_type: EnumProperty(
        name="Item Type",
        items=[
            ('PROTEIN', 'Protein', 'Protein molecule'),
            ('CHAIN', 'Chain', 'Protein chain'),
            ('DOMAIN', 'Domain', 'Protein domain'),
            ('PUPPET', 'Puppet', 'Protein Puppet'),
            ('DNA_RNA', 'DNA/RNA', 'DNA or RNA molecule'),
            ('MEMBRANE', 'Membrane', 'Lipid bilayer membrane'),
            ('MEMBRANE_HOLE', 'Membrane hole', 'A hole in a lipid bilayer membrane'),
            ('SYMMETRY', 'Assembly', 'Generated symmetry or deposited biological assembly'),
            ('MORPHSET', 'Morphset', 'A collection of independently keyframed morphs'),
            ('MORPH_MEMBER', 'Morphset member', 'A chain or domain owned by a Morphset'),
            ('HETERO', 'Ligands / Ions / Water', 'Non-polymer atoms of a protein, kept out of its chains'),
        ],
        default='PROTEIN'
    )
    
    item_id: StringProperty(
        name="Item ID",
        description="Unique identifier for this item"
    )
    
    parent_id: StringProperty(
        name="Parent ID",
        description="ID of parent item for hierarchy"
    )
    
    # Reference to actual object/data
    object_name: StringProperty(
        name="Object Name",
        description="Name of the Blender object this item represents"
    )
    
    # Visual states
    is_expanded: BoolProperty(
        name="Expanded",
        description="Whether this item is expanded in the outliner",
        default=True
    )
    
    is_selected: BoolProperty(
        name="Selected",
        description="Whether this item is selected",
        default=False
    )
    
    is_visible: BoolProperty(
        name="Visible",
        description="Whether this item is visible",
        default=True
    )

    # The color swatch on protein / chain / domain rows. Seeded from what the
    # item currently looks like (core.outliner_colors.sync_outliner_colors);
    # editing it recolors the item live. Mixed rows expose the same binding
    # through up to four native color bands.
    row_color: FloatVectorProperty(
        name="Color",
        description="Color of this item. Click to recolor it",
        subtype='COLOR', size=4, min=0.0, max=1.0,
        default=(0.5, 0.5, 0.5, 1.0),
        update=_on_row_color_edited
    )
    palette_color_0: FloatVectorProperty(
        name="Shared Color", description="Set one color for this entire item",
        subtype='COLOR', size=4, min=0, max=1,
        get=_palette_get(0), set=_palette_set)
    palette_color_1: FloatVectorProperty(
        name="Shared Color", description="Set one color for this entire item",
        subtype='COLOR', size=4, min=0, max=1,
        get=_palette_get(1), set=_palette_set)
    palette_color_2: FloatVectorProperty(
        name="Shared Color", description="Set one color for this entire item",
        subtype='COLOR', size=4, min=0, max=1,
        get=_palette_get(2), set=_palette_set)
    palette_color_3: FloatVectorProperty(
        name="Shared Color", description="Set one color for this entire item",
        subtype='COLOR', size=4, min=0, max=1,
        get=_palette_get(3), set=_palette_set)
    row_palette_json: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    row_domain_count: IntProperty(default=0, options={'HIDDEN', 'SKIP_SAVE'})
    
    # Display properties
    indent_level: IntProperty(
        name="Indent Level",
        description="Indentation level for hierarchy display",
        default=0,
        min=0
    )
    
    icon: StringProperty(
        name="Icon",
        description="Icon to display for this item",
        default='DOT'
    )
    
    # Item-specific data
    chain_id: StringProperty(
        name="Chain ID",
        description="For chain items, the chain identifier"
    )
    
    chain_start: IntProperty(
        name="Chain Start",
        description="For chain items, start residue number",
        default=1,
        min=1
    )
    
    chain_end: IntProperty(
        name="Chain End",
        description="For chain items, end residue number",
        default=1,
        min=1
    )
    
    domain_start: IntProperty(
        name="Domain Start",
        description="For domain items, start residue"
    )
    
    domain_end: IntProperty(
        name="Domain End",
        description="For domain items, end residue"
    )
    
    # For PUPPET items only: comma-separated list of member item IDs
    puppet_memberships: StringProperty(
        name="Puppet Members",
        description="For PUPPET items: comma-separated list of member item IDs",
        default=""
    )
    
    # For reference items (shown under puppets): ID of the original item this references
    reference_target_id: StringProperty(
        name="Reference Target",
        description="For reference items: the item_id of the original item this references",
        default=""
    )
    
    controller_object_name: StringProperty(
        name="Controller Object",
        description="Name of the Empty object that controls this puppet's transform",
        default=""
    )
    
    # Track if a chain has domains (for UI purposes)
    has_domains: BoolProperty(
        name="Has Domains",
        description="Whether this chain has domain children",
        default=False
    )

    # Tooltip text for this item
    tooltip: StringProperty(
        name="Tooltip",
        description="Tooltip text to display for this item",
        default=""
    )

class ProteinProperties(bpy.types.PropertyGroup):
    import_method: EnumProperty(
        items=[
            ('PDB', 'PDB', 'Download PDB file from RCSB'),
            ('MMCIF', 'mmCIF', 'Download mmCIF file from RCSB'),
            ('ALPHAFOLD', 'AlphaFold', 'Download structure from AlphaFold'),
        ],
        name="Import Method",
        default='PDB'
    )
    
    pdb_id: StringProperty(
        name="PDB ID",
        description="PDB ID to import",
        default=""
    )
    
    uniprot_id: StringProperty(
        name="UniProt ID",
        description="UniProt ID for AlphaFold structure",
        default=""
    )

    mmcif_path: StringProperty(
        name="mmCIF File",
        description="Path to the mmCIF file to import",
        default="",
        subtype="FILE_PATH"
    )

    remote_format: EnumProperty(
        name="Remote Format",
        description="File format to download from the PDB",
        items=[
            ('cif', 'mmCIF', 'Download as .cif (mmCIF)'),
            ('pdb', 'PDB', 'Download as .pdb (legacy format)'),
        ],
        # mmCIF is the wwPDB's own default and the only format that can carry a
        # large structure at all: legacy PDB runs out of atom serial numbers at
        # 99,999 and chain identifiers at 62, so a viral capsid or a big
        # biological assembly is unreachable through it.
        default='cif',
    )

def _symmetry_kind_items(self, context):
    from ..core.symmetry_builder import SYMMETRY_KINDS
    return list(SYMMETRY_KINDS)


def _bend_rig():
    """Imported lazily: ``core`` reaches back into this module at import time."""
    from ..core import bend_rig
    return bend_rig


def _symmetry_builder():
    """Imported lazily, for the same reason."""
    from ..core import symmetry_builder
    return symmetry_builder


_ANGSTROM_PER_NM = 10.0


def _symmetry_setting_changed(self, context):
    """Show the change in the assembly an open Create/Edit Assembly is on.

    These settings are that dialog's controls, so with no dialog open there
    is nothing to show and this does nothing - see
    ``symmetry_dialog.live_update``.
    """
    from ..operators import symmetry_dialog
    symmetry_dialog.live_update(context)


def _get_symmetry_length(self):
    """The filament's length in nanometres: its subunits times its rise.

    Worked out rather than stored, so it cannot disagree with the two
    controls it is made of.
    """
    return _symmetry_builder().length_for_count(
        self.pb_symmetry_count, self.pb_symmetry_rise) / _ANGSTROM_PER_NM


def _set_symmetry_length(self, nanometres):
    builder = _symmetry_builder()
    count = builder.count_for_length(nanometres * _ANGSTROM_PER_NM,
                                     self.pb_symmetry_rise)
    if count is not None:
        self.pb_symmetry_count = min(count, builder.MAX_COUNT)


# The Subunits panel's color field shows the first selected subunit and,
# edited, applies to every selected one at once. With no filament selected or
# no subunit selected it keeps the last value given.
_SUBUNIT_COLOR_KEY = "pb_subunit_color_value"


def _subunit_selection():
    """``(filament, selected keys)`` of the Subunits panel, or ``(None, [])``."""
    from ..core import subunit_colors
    from ..operators.subunit_operators import subunit_filament
    try:
        molecule = subunit_filament(bpy.context)
        if molecule is None:
            return None, []
        return molecule, subunit_colors.selected_keys(molecule)
    except (AttributeError, ReferenceError):
        return None, []


def _get_subunit_color(scene):
    molecule, keys = _subunit_selection()
    if keys:
        from ..core import subunit_colors
        return subunit_colors.shown(molecule, keys[0])[0]
    return tuple(scene.get(_SUBUNIT_COLOR_KEY, (0.9, 0.2, 0.2)))


def _set_subunit_color(scene, value):
    scene[_SUBUNIT_COLOR_KEY] = tuple(value)
    molecule, keys = _subunit_selection()
    if keys:
        from ..core import subunit_colors
        subunit_colors.recolor(molecule, keys, value)


def _get_subunit_hide(scene):
    """The eye beside the color field: closed while every selected subunit is hidden."""
    molecule, keys = _subunit_selection()
    if not keys:
        return False
    from ..core import subunit_colors
    hidden = subunit_colors.hidden_keys(molecule)
    return all(key in hidden for key in keys)


def _set_subunit_hide(scene, value):
    molecule, keys = _subunit_selection()
    if keys:
        from ..core import subunit_colors
        subunit_colors.set_hidden(molecule, keys, bool(value))


def _get_subunit_style(scene):
    """The style field under the color field: the first selected subunit's
    style, or with none selected the filament's own."""
    from ..core import subunit_colors, visual_style
    molecule, keys = _subunit_selection()
    style = None
    if keys:
        style = subunit_colors.style_of(molecule, keys[0])
    elif molecule is not None:
        chains = sorted({str(d.chain_id) for d in molecule.domains.values()})
        style = subunit_colors.own_style(molecule, chains[0]) if chains else None
    return visual_style.style_number(style or 'surface')


def _set_subunit_style(scene, value):
    from ..core import subunit_colors, visual_style
    molecule, keys = _subunit_selection()
    style = next((ident for ident, _name, _desc, number
                  in visual_style.NUMBERED_REAL_STYLE_ITEMS if number == value), None)
    if keys and style is not None:
        subunit_colors.set_style(molecule, keys, style)


def _subunit_filament_items(self, context):
    from ..operators.subunit_operators import filament_items
    return filament_items(self, context)


def _assembly_enum_items(self, context):
    """Deposited assemblies worth offering for the active protein.

    Imported lazily: ``core.assembly`` reaches the scene manager, which imports
    this module back.
    """
    from ..operators.assembly_operators import assembly_enum_items
    return assembly_enum_items(self, context)


def register():
    from bpy.utils import register_class

    # Safe registration - unregister first if already registered
    try:
        unregister()
    except Exception:
        pass

    # Now register
    register_class(ProteinOutlinerItem)
    register_class(ProteinProperties)

    # Add properties to scene
    bpy.types.Scene.protein_props = bpy.props.PointerProperty(type=ProteinProperties)
    # Legacy build_assembly operator fallback. The Assembly dialog owns its picker.
    # Scene-level
    # rather than per-molecule because it is a transient UI choice, not state
    # worth persisting - what is *built* is read back off the node itself.
    bpy.types.Scene.pb_assembly_id = EnumProperty(
        name="Assembly",
        description=("What to show this structure as - the asymmetric unit "
                     "the file deposited, or one of its biological "
                     "assemblies"),
        items=_assembly_enum_items,
    )
    bpy.types.Scene.pb_symmetry_kind = EnumProperty(
        name="Symmetry",
        description="What kind of symmetry to generate",
        items=_symmetry_kind_items,
        update=_symmetry_setting_changed,
    )
    bpy.types.Scene.pb_symmetry_order = IntProperty(
        name="Order",
        description="n, for Cn or Dn - how many copies around the axis",
        default=3, min=1, max=60,
        update=_symmetry_setting_changed,
    )
    bpy.types.Scene.pb_symmetry_count = IntProperty(
        name="Subunits",
        description=("How many subunits to place along the helix - along "
                     "each strand, if it has more than one"),
        default=10, min=1, soft_max=500, max=_symmetry_builder().MAX_COUNT,
        update=_symmetry_setting_changed,
    )
    bpy.types.Scene.pb_symmetry_length = FloatProperty(
        name="Length",
        description=("How long the filament is, in nanometres. Another way "
                     "of setting Subunits: the length divided by the rise"),
        min=0.0, soft_max=1000.0, precision=1,
        get=_get_symmetry_length, set=_set_symmetry_length,
    )
    bpy.types.Scene.pb_symmetry_strands = IntProperty(
        name="Strands",
        description=("How many strands run side by side round the axis. 1 is "
                     "a single helix; a microtubule has 13 protofilaments"),
        default=1, min=1, max=64,
        update=_symmetry_setting_changed,
    )
    bpy.types.Scene.pb_symmetry_stagger = FloatProperty(
        name="Stagger",
        description=("Angstrom each strand sits further along the axis than "
                     "the strand before it"),
        default=0.0, min=-500.0, max=500.0,
        update=_symmetry_setting_changed,
    )
    bpy.types.Scene.pb_symmetry_strand_twist = FloatProperty(
        name="Strand Twist",
        description=("Degrees round the axis from one strand to the next. "
                     "0 spaces the strands evenly"),
        default=0.0, min=-360.0, max=360.0,
        update=_symmetry_setting_changed,
    )
    bpy.types.Scene.pb_symmetry_shrink_plus = IntProperty(
        name="Shrink Plus End",
        description=("Subunits taken off the plus end of every strand - the "
                     "end a filament grows at, the barbed end of actin. The "
                     "rest stay where they are"),
        default=0, min=0, soft_max=500, max=_symmetry_builder().MAX_COUNT,
        update=_symmetry_setting_changed,
    )
    bpy.types.Scene.pb_symmetry_shrink_minus = IntProperty(
        name="Shrink Minus End",
        description=("Subunits taken off the minus end of every strand - the "
                     "end the filament started from, the pointed end of "
                     "actin. The rest stay where they are"),
        default=0, min=0, soft_max=500, max=_symmetry_builder().MAX_COUNT,
        update=_symmetry_setting_changed,
    )
    bpy.types.Scene.pb_symmetry_rise = FloatProperty(
        name="Rise",
        description="Angstrom advanced along the axis per subunit",
        default=27.5, min=-500.0, max=500.0,
        update=_symmetry_setting_changed,
    )
    bpy.types.Scene.pb_symmetry_twist = FloatProperty(
        name="Twist",
        description="Degrees rotated about the axis per subunit",
        default=-166.7, min=-360.0, max=360.0,
        update=_symmetry_setting_changed,
    )
    bpy.types.Scene.pb_symmetry_axis = FloatVectorProperty(
        name="Axis",
        description="Direction of the symmetry axis",
        default=(0.0, 0.0, 1.0), size=3, subtype="XYZ",
        update=_symmetry_setting_changed,
    )
    bpy.types.Scene.pb_symmetry_centre = FloatVectorProperty(
        name="Center",
        description="Point in Angstrom that the symmetry axis passes through",
        default=(0.0, 0.0, 0.0), size=3, subtype="XYZ",
        update=_symmetry_setting_changed,
    )
    bpy.types.Scene.pb_subunit_color = FloatVectorProperty(
        name="Subunit Color",
        description=("The color of the selected subunits. Change it to paint "
                     "every selected subunit at once"),
        size=3, subtype="COLOR", min=0.0, max=1.0, default=(0.9, 0.2, 0.2),
        get=_get_subunit_color, set=_set_subunit_color,
        # Not keyable: played back, it would paint whatever is selected on
        # each frame. A subunit's color is keyed on the subunit itself.
        options=set(),
    )
    bpy.types.Scene.pb_subunit_hide = BoolProperty(
        name="Hide Selected Subunits",
        description=("Hide every selected subunit in the viewport and renders, "
                     "or show them all again"),
        get=_get_subunit_hide, set=_set_subunit_hide,
        # Not keyable, for the same reason as the color field.
        options=set(),
    )
    from ..core.visual_style import NUMBERED_REAL_STYLE_ITEMS
    bpy.types.Scene.pb_subunit_style = EnumProperty(
        name="Style of Selected Subunits",
        description=("Draw every selected subunit in this style. Choose the "
                     "filament's own style to have them follow it again"),
        items=NUMBERED_REAL_STYLE_ITEMS,
        get=_get_subunit_style, set=_set_subunit_style,
        # Not keyable: a style is not something that can be in between.
        options=set(),
    )
    bpy.types.Scene.pb_subunit_filament = EnumProperty(
        name="Filament",
        description="Which filament's subunits the list shows",
        items=_subunit_filament_items,
    )
    bpy.types.Scene.pb_bend_nodes = IntProperty(
        name="Nodes",
        description=("How many control nodes a bend added to a filament "
                     "starts with"),
        default=_bend_rig().RES_DEFAULT,
        min=_bend_rig().RES_MIN, max=_bend_rig().RES_MAX,
    )
    bpy.types.Scene.pb_cutaway_normal = FloatVectorProperty(
        name="Cut Direction",
        description="The side of the assembly to take away",
        default=(0.0, -1.0, 0.0), size=3, subtype="XYZ",
    )
    bpy.types.Scene.pb_cutaway_offset = FloatProperty(
        name="Cut Depth",
        description=("Angstrom to move the cut plane along the cut direction. "
                     "0 cuts through the centre; larger values take less away"),
        default=0.0, min=-1000.0, max=1000.0,
    )
    bpy.types.Scene.outliner_items = CollectionProperty(type=ProteinOutlinerItem)
    # outliner_index is kept for UIList compatibility but has no update callback
    # We don't use row selection - only checkbox selection
    bpy.types.Scene.outliner_index = IntProperty(
        name="Outliner Index",
        default=-1  # Default to -1 to indicate no row selection
    )
    # A read-only list cursor prevents Blender's generic property-edit menu
    # (drivers, keyframes, defaults) on PB rows. Selection uses our checkboxes.
    bpy.types.Scene.pb_outliner_menu_index = IntProperty(
        name="PB Outliner", get=lambda scene: scene.outliner_index, options=set())

def unregister():
    from bpy.utils import unregister_class
    if hasattr(bpy.types.Scene, 'pb_outliner_menu_index'):
        del bpy.types.Scene.pb_outliner_menu_index
    
    # Safe unregistration with try/except blocks
    for name in ("pb_cutaway_offset", "pb_cutaway_normal", "pb_bend_nodes", "pb_symmetry_centre", "pb_symmetry_axis", "pb_symmetry_twist", "pb_symmetry_rise",
                 "pb_symmetry_strand_twist", "pb_symmetry_stagger", "pb_symmetry_strands", "pb_symmetry_length",
                 "pb_symmetry_shrink_plus", "pb_symmetry_shrink_minus",
                 "pb_subunit_color", "pb_subunit_strength", "pb_subunit_hide", "pb_subunit_style",
                 "pb_subunit_filament",
                 "pb_symmetry_count", "pb_symmetry_order", "pb_symmetry_kind",
                 "pb_assembly_id"):
        if hasattr(bpy.types.Scene, name):
            delattr(bpy.types.Scene, name)

    if hasattr(bpy.types.Scene, "outliner_index"):
        del bpy.types.Scene.outliner_index
    
    if hasattr(bpy.types.Scene, "outliner_items"):
        del bpy.types.Scene.outliner_items
    
    if hasattr(bpy.types.Scene, "protein_props"):
        del bpy.types.Scene.protein_props
    
    try:
        unregister_class(ProteinProperties)
    except Exception:
        pass
    
    try:
        unregister_class(ProteinOutlinerItem)
    except Exception:
        pass
