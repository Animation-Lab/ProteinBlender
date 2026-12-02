---
layout: default
title: Update Visuals
---

# Update Visuals

[Back to Home](index.html)

Customize the appearance of your proteins with colors and molecular representation styles.

## Overview

Every protein, chain and domain carries its own **Visual Set-up**:
- Color
- Molecular representation style
- Membrane force field
- Pivot point

You reach it from the item itself, so what you are editing is never in doubt.

## Accessing Visual Set-up

1. Import a protein (see [Import Proteins](import.html))
2. In the **Protein Outliner**, find the row you want to change
3. Click the **pencil** button on that row

Each row opens the dialog that suits it:

| Row | Pencil opens | Contains |
|-----|--------------|----------|
| Protein | **Edit Protein** | Visual Set-up for the whole molecule, which of its ligands, ions and water to show, and a color for each of those kinds |
| Chain | **Edit Chain** | chain name, domain layout, and Visual Set-up |
| Domain | **Edit Domain** | domain name and Visual Set-up |
| One ligand | **Edit Ligand** | its name, color, representation and size |
| Ions or Water | **Edit Ions** or **Edit Water** | color, representation and size of all of them |

## Changing Colors

1. Click the **pencil** on the row you want to recolor
2. Click the **Color** swatch and pick a color

The color applies as you pick it, to everything that row covers:
- **Protein row**: the molecule and all of its chains and domains
- **Chain row**: every domain in that chain
- **Domain row**: only that domain

### Color Tips

- **Distinct chains**: Use different colors for each chain
- **Functional domains**: Color active sites or binding sites differently
- **Emphasis**: Use bright colors for regions of interest
- **Publication**: Use standard color schemes (e.g., blue/red for charges)

## Changing Molecular Styles

### Available Styles

ProteinBlender supports multiple molecular representations:

- **Cartoon**: Classic ribbon/cartoon representation (how a local file comes in)
- **Surface**: Molecular surface (good for visualizing shape; how a downloaded structure comes in)
- **Ribbon**: Simplified backbone ribbon
- **Ball and Stick**: Atomic detail with bonds
- **Spheres**: Space-filling representation (how a local file with no protein or nucleic acid chain, such as a lone ligand, comes in)
- **And more**: Additional styles from MolecularNodes

### Apply a Style

1. Click the **pencil** on the row you want to restyle
2. Choose a **Representation** from the dropdown

Like colors, the style reaches everything the row covers, immediately.

The dialog opens showing what the item currently looks like. If its parts
disagree - say a chain whose domains are half cartoon and half surface - the
dropdown reads **Multiple**, and the color swatch shows a neutral grey with a
note saying so, since a swatch has no way to draw "mixed". Picking a real value
resolves them all; leaving it alone changes nothing. **Multiple** is only in the
list while the parts disagree; it is not a style you can choose.

## Ligands, Ions and Water

A protein imports with its ligands on screen, and without its ions and water molecules.
To show or hide a kind:

1. Click the **pencil** on the protein's row
2. Under **Show**, tick or untick **Ligands**, **Ions** or **Water**

The number beside each is how many the structure has, and only the kinds it has are listed.
Ticking Ions or Water draws them and adds their row beneath the protein in the Protein Outliner, with a color swatch, a pencil and an eye of its own.
Ticking Ligands draws them and lists each one under its chain.
Unticking takes it off the screen and out of the list, and keeps its look and keyframes for when you tick it again.

The swatch beside each colors all of them at once: every ligand, every ion or all the water.
A ligand colored by element keeps its nitrogen, oxygen and other elements in their own colors, and only its carbons take the new color, as with its own swatch.
When the ligands are not all one color, the swatch shows grey and the pencil says so; picking a color applies it to all of them.
A filament starts with its ligands unticked, as they are inside its surface.

### Each ligand

Each ligand has a row under the chain it follows, named for its residue code in the PDB file: `ligand: NAD`.
In a chain split into domains it is listed under the domain it follows, and in a copy of a chain under the copy.
Where a code occurs more than once, the chain and residue number tell them apart: `ligand: HEM A 142`.
Sugars that are linked to each other are one ligand: `ligand: NAG-NAG-BMA`.
Hover over a ligand's name for its full chemical name and where it is.

Every ligand has its own:

- **swatch**: its color
- **pencil**: its name, color, representation and size
- **trash**: deletes it, and Undo brings it back
- **checkbox**: selects it in the viewport, where it can be moved or turned about its own center, and puts it in the next puppet you make
- **eye**: hides or shows it

To show or hide all of a protein's ligands at once, tick or untick **Ligands** in the protein's pencil.
Ticking the protein's checkbox ticks every one of its ligands, and you can untick any of them.

Color, size and visibility can be keyframed from **Create Keyframe**, which lists each protein's ligands on one row to key them together, and one by one under that row's arrow.
Water and ions start in the one color their swatch shows; ions can be colored by element from their pencil instead.
A ligand is colored by element, and its swatch is the color of its carbons.

A ligand follows its chain: it moves, turns and hides with the chain, whether you move it by hand, with keyframes, in a puppet or in a pose, and it is copied and deleted with it.
Ticking a chain ticks its ligands too, so a puppet made from it carries them.
Untick a ligand before making the puppet and it stays where it is when the puppet moves; it follows its chain again once the chain leaves the puppet.
A ligand ticked on its own can go in a puppet of its own, apart from its chain.
In a chain split into domains it follows the domain it touches most, and sugars in a chain of their own follow the protein chain they are attached to.
Hover over a ligand's name to see which one that is.
You can still move a ligand by itself; it follows its chain from where you put it.
Ions and water follow the whole protein, or the puppet they are put in.
A protein saved with an earlier version keeps its ligands in one row; import it again to have a row for each.

### Residues that are part of a chain

A residue the structure file lists in a chain's sequence is part of that chain, not a ligand, even when it is not a standard amino acid or nucleotide.
An acetyl cap (`ACE`) at the start of a chain, as in 1ATN, is drawn, moved, hidden and split with its chain.
The file says which residues those are: the chain's sequence numbering in an mmCIF file, or the residues before the chain's `TER` record in a PDB file.
Residues numbered before a chain's first residue, such as a cap at 0, go with the chain's first domain when it is split.

Water stays where the structure file puts it: it moves with the protein, but not between conformations.
A protein imported with an earlier version has no water stored, so import it again to show it.

## B-factor Motion

Open the protein's **Edit Protein** dialog and enable **B-factor (Temperature)
Motion**, then play the timeline. **Motion Intensity** adjusts how much the
protein jiggles and updates the viewport immediately:

- **0**: no jiggle.
- **0.25**: one quarter of the usual movement.
- **1**: the default movement based on the imported B-factors.
- **2**: twice the movement. You can enter values up to **5**.

This controls the amplitude of an illustrative animation, not a physical
temperature in kelvin. Atoms with missing or zero B-factors remain still.
Cartoon ribbons keep their connections during the motion, while gaps already
present in the structure remain open. The setting applies to the protein's
chains, domains and Morphset outputs, and is retained when you change styles,
turn motion off and back on, or save and reopen the project.

## Independent Domain Styling

One of ProteinBlender's powerful features is **independent domain styling**:

1. Split a chain into domains with the **pencil** on its chain row
2. Open each domain's own **pencil**
3. Give each one its own color and style

Example: Show an active site as ball-and-stick while keeping the rest as cartoon.

## Pivot Point

The same dialog sets what the item rotates about:

- **Start** - the first residue (N-terminus)
- **Center** - the centroid of the item's alpha carbons
- **End** - the last residue (C-terminus)

A protein gets a *single* pivot shared by all of its chains and domains, so the
whole molecule swings about one point.

### Edit Pivot

To place a pivot by hand, use the **pivot** button on the outliner row rather
than the dialog - it needs the viewport for as long as you are dragging, and a
dialog would close over it.

1. Click the **pivot** button on the row. An orange helper appears on the
   item's current pivot and the Move tool activates
2. Drag the helper where you want the pivot
3. Click the **pivot** button again. The helper's position becomes the pivot
   and the helper disappears

The button stays pressed for as long as the mode is open, so you can orbit,
select other things and come back - only the button ends it. Opening and
closing it without dragging changes nothing.

Clicking another row's pivot button applies the one you are holding and moves
on to that row. Choosing Start, Center or End abandons an open placement.

## Membrane Force Field

Turn **Membrane Force Field** on to make the lipids of any membrane part around
the item, and set how far they stand off with **Spacing**.

To open a hole with no protein in it, see [Membrane Holes](membranes.html).

## Tips and Best Practices

### For Publications

- Use consistent color schemes
- High contrast for clarity
- Cartoon for overall structure, ball-and-stick for details

### For Presentations

- Bold, distinct colors
- Larger molecular styles (surface, spheres)
- Color code by function or region

### For Animations

- Start with simpler styles (faster rendering)
- Use color changes to highlight dynamics
- Test render times before committing

## Troubleshooting

### Color Doesn't Change

- Check you opened the pencil on the row you meant - the dialog names the item
- If the domain is in a puppet, color the puppet instead

### Style Doesn't Update

- Styles may take a moment to update (especially surface)
- Check Blender console for errors
- Try switching to another style and back

### Colors Look Different Than Expected

- Blender's lighting affects color appearance
- Adjust viewport shading (top-right of viewport)
- Try Material Preview or Rendered view mode

## Advanced: Custom Colors

For more advanced color control:

1. Select a domain
2. Use Blender's shader editor to modify materials
3. ProteinBlender creates unique materials per domain

Note: Manual material edits may be overwritten the next time you pick a color
in the dialog.

## Next Steps

Now that you know how to style proteins, learn how to:

- [Create Puppets](puppets.html) - Group parts for coordinated changes
- [Manage Poses](poses.html) - Save different conformations

---

[Back to Home](index.html) | [Previous: Import Proteins](import.html) | [Next: Create Puppets](puppets.html)
