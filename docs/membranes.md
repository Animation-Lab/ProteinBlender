---
layout: default
title: Membrane Holes
---

# Membrane Holes

[Back to Home](index.html)

Open a hole in any membrane, flat or curved, then move, resize and animate it.

## Add a hole

1. In the **PB Outliner**, click the **pencil** on the membrane's row.
2. Open **Holes** and click **Add Hole**.
   The hole opens in the side of the membrane facing you, clear of any hole already there.
3. Click **OK**.

A membrane can have up to 8 holes.
Each one has its own row under the membrane in the PB Outliner.

## Move and resize it

- Click the hole's row to select it, then press **G** to move it.
- Click its **pencil** to change its **Name**, its **Radius** in nanometers, or **Stick to Membrane**.
- Press **S** to resize it by eye.
- Click its **trash** to remove it, and the membrane closes over.

The **eye** hides the handle only.
The hole stays open.

## Several holes

Each hole is as big as its handle says, however near the others are.
The lipids part around them all: they spread out around each one, and leave the gap between two as they close in.
Holes that overlap merge, and one inside another changes nothing.
A force field makes way for its protein the same way, beside holes or other force fields.

A few lipids that would have to jump across a hole shrink out of sight for a moment instead: the ones right under the middle of a moving hole, the last ones between holes that close in on each other, and those pushed off the edge of a sheet.
They are back when the hole has passed.

## Stick to Membrane

A new hole sticks to its membrane: wherever you move it, it stays on the surface, and it follows the surface when the membrane deforms or changes shape.
Turn **Stick to Membrane** off to move the hole anywhere.
Off the membrane, it closes.

Holes in files saved before this option are left unstuck.
Turn it on to bring one to the surface.

## Animate it

**Create Keyframe** on a membrane keys its holes with it: position and size.

To make a hole open slowly:

1. At the first frame, set its radius to 0 and create a keyframe for the membrane.
2. At a later frame, set the radius you want and create another.

A stuck hole keyed at two places travels over the surface between them.

## Seeing into a vesicle

In Solid shading the far wall of a vesicle is the same gray as the near one, so a hole can be hard to see.
Turn on **Shadow** in the viewport's shading menu, use Material Preview, or give the two leaflets different colors.

[Back to Home](index.html)
