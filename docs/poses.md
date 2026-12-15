---
layout: default
title: Manage Poses
---

# Manage Poses

[Back to Home](index.html)

Save and restore different protein conformations using the Pose Library.

Watch the full tutorial:

[![ProteinBlender Tutorial](https://img.youtube.com/vi/XLPvo1Ax3G4/0.jpg)](https://www.youtube.com/watch?v=XLPvo1Ax3G4 "ProteinBlender Tutorial")
## What is a Pose?

A **pose** saves the position, rotation, scale and available colors of one or more puppets.
One pose can have several named color choices, such as **Inactive** and **Active**.
Each choice can affect just one member or a whole complex.

## Creating a Pose

### Prerequisites

Before creating poses, you need:
1. At least one puppet created (see [Protein Puppets](puppets.html))
2. Puppets positioned as desired in the 3D viewport

### Step-by-Step

1. **Position your puppets** in the 3D viewport
   - Use transform tools (G for move, R for rotate, S for scale)
   - Arrange proteins to show the conformation you want to save

2. **Open Pose Library** panel

3. Click **Create Pose**. The button is disabled until the scene has a puppet.

4. In the dialog:
   - **Name the pose** (e.g., "Open State", "Bound", "Closed")
   - **Select which puppets** to include
   - Check the boxes next to puppets you want to save

5. Click **OK**

The new pose appears as a card in the Pose Library panel.

## Understanding Pose Cards

Each card shows a thumbnail of the conformation, its name and the included puppets.
The color menu starts on **Captured**, the colors saved when you created or updated the pose.

## Saving named colors

1. On the pose card, click **+** beside the color menu. The dialog starts with the current member colors.
2. Enter a label such as **Inactive**. Click the swatches to choose colors.
3. Leave only the members you want to recolor checked. For a complex, clear **All members** and check just the substrate. Turn on **One color** to use a single swatch for all checked members.
4. Click **Save Color**. Repeat for **Active**. The same pose now has both choices.

Choose a label and click **Color Only** to try it without moving any puppets.
To restore a conformation while keeping the current colors, choose **Keep current** and click **Apply**.
Use the pencil to edit the swatches or rename a label. A rename keeps Brain references intact.
The **×** removes a label once no Brain node uses it. Colors already keyed on the timeline keep their values.

For ligands colored by element, the swatch controls carbon and preserves the other element colors.
DNA/RNA Builder strands keep their per-base coloring.

## Changing color in a Brain

1. Choose the same saved pose on two **Pose** nodes. Select **Inactive** on the starting node and **Active** on the other. You can also create a color directly with the **+** on a node.
2. Connect the nodes through a **Wait** or the event in your Brain. Pick **Instant** or **Gradual** on the destination node. For a fade, set its duration in **Frames** or playback **Seconds**.
3. Use **Test on Puppet** to step through the destination colors. **Stop** restores the original appearance. Run **Simulate** to see the timing on each copy.

The starting color is visible on the first frame. Later changes begin when each copy enters the pose.
For a docking pose this happens after the partner has settled. Only checked members of that complex change.
The color duration is independent of **Blend** and **Wait**. An interrupted fade continues from the color reached at that frame.

**Keep current** is the default for Brain nodes, including existing files. It leaves the current appearance alone.
**Captured** uses the pose's original colors. The selection on each node is independent of the pose card.
After changing a color used in a simulation, run **Simulate** again to refresh the result.
View the result in **Material Preview** or **Rendered** shading. Simulation colors support ProteinBlender's standard Principled and Illustration materials. Custom materials without a Principled shader keep their existing appearance.

## Timing a Brain

Each simulated copy starts at **Start Here** and follows the wires. To try a loop, set **Blend** to 0 on both poses and connect them like this.

**Open → Wait (Fixed, 12 frames) → Closed → Wait (Fixed, 8 frames) → Back To Open**

Start on frame 1 and run **Simulate**. The copy is open on frames 1–12, closed on 13–20, then open again on 21.

In the Brain editor, choose a copy under **Brain → Follow Agent**. Press **N** if the sidebar is hidden. As you scrub, the yellow highlight stays on the current **Pose** while its timer runs. The text beside **Next Event** shows the event selected in the log. Use **Test on Puppet** to step through individual nodes by hand.

### Choosing a Wait

- **Random** is the default for new Wait nodes. Each copy picks a delay once per visit. Every whole number from **Min Frames** to **Max Frames** is equally likely, including both ends. If you move one limit past the other, the other follows.
- **Fixed** uses the same duration on every visit. Setting both Random limits to the same number also gives an exact delay.
- Under **Advanced**, **Exponential** uses a median. Half the delays last longer, with no upper limit. Waits saved with the previous **Random** or **Half Life** setting open as **Exponential** and keep their timing. Select **Random** to give them a frame range.

With **Random** set to **1–40**, the timer has a 25% chance of finishing within 10 frames, 50% within 20, and 100% within 40. If the pose starts on scene frame 1, the next pose can start as early as frame 2 or as late as frame 41. Choose **30–40** for a longer pause. Each of the 11 possible delays has the same chance.

A **Wait** starts when the copy enters the pose. A 12-frame wait with a 4-frame **Blend** leaves 8 frames at the finished pose. A shorter wait can interrupt a blend. Set **Min Frames** longer than **Blend** to leave time at the finished pose.

Two **Wait** nodes connected directly to the same **Pose** start together. The first timer to finish takes its branch. Tied timers share the chance equally. The percentages on the pose compare just the timers. For very large ranges or many branches, the editor shows **First timer wins** to keep the graph responsive. Another trigger, such as a nearby partner, can also end the pose early.

To run two waits in sequence, put a **Pose** between them. Both nodes can use the same saved pose with different colors.

Run **Simulate** again after changing a timer or wire to update the baked animation. With the same scene, settings and **Seed**, you get the same sequence. Change the seed to try a different run.

## Applying a Pose

To restore a saved pose:

1. Find the pose card in the Pose Library panel
2. Click the **Apply** button
3. All puppets in the pose snap to their saved positions and the selected colors are applied

This is useful for:
- Switching between conformational states
- Returning to a reference position
- Creating keyframes at specific poses

## Updating a Pose

If you've adjusted puppet positions and want to update an existing pose:

1. **Position puppets** as desired
2. Find the pose card you want to update
3. Click **Update**
4. Current positions and **Captured** colors replace the previous snapshot. Named colors stay saved.

## Deleting a Pose

To remove a pose from the library:

1. Find the pose card
2. Click the **Delete** (trash) button
3. The pose is removed permanently

## Multiple Poses Workflow

Create multiple poses to represent different states:

### Example: Enzyme Catalytic Cycle

1. **Pose 1: "Substrate Free"** - Open active site
2. **Pose 2: "Substrate Bound"** - Closed around substrate
3. **Pose 3: "Transition State"** - Intermediate conformation
4. **Pose 4: "Product Release"** - Reopening

### Example: Protein-Protein Interaction

1. **Pose 1: "Dissociated"** - Proteins far apart
2. **Pose 2: "Approaching"** - Proteins near each other
3. **Pose 3: "Bound"** - Proteins in complex

## Poses and Animation

For a color change on its own, select a label on the pose card and click **Key Color** at the starting frame.
Choose **Instant** or set a **Gradual** transition in frames or seconds. See [Timing a color change](keyframes.html#color) for a worked example.

To animate a change in conformation, key the positions of the puppets.

1. Create poses for key conformations
2. Apply a pose
3. Add a keyframe (see [Keyframe Animation](keyframes.html))
4. Move to next frame
5. Apply different pose
6. Add another keyframe

Blender interpolates between poses automatically!

## Tips and Best Practices

### Naming

Use descriptive pose names that indicate the biological state:
- "ATP_Bound"
- "Open_Conformation"
- "Active_State"
- "Inhibitor_Complex"

### Organization

- Create poses for distinct conformational states
- Save intermediate poses for smoother animations
- Group related poses by naming (e.g., "Complex_1", "Complex_2")

### Testing

Before creating final poses:
- Test that puppets return to correct positions when applied
- Verify all needed puppets are included
- Check that transformations look correct

## Pose Storage

Poses are stored:
- **Per-scene**: Poses are saved with the Blender file
- **Not per-file**: Poses don't transfer between different .blend files
- **In blend file**: Saving the .blend file preserves all poses

To share poses between files, you would need to manually recreate them.

## Troubleshooting

### Pose Doesn't Apply Correctly

- **Puppets deleted**: If puppets in the pose no longer exist, application fails
- **Puppets renamed**: Pose references puppets by ID, not name
- **Objects moved**: Make sure you're applying to the correct scene

### Can't Create Pose

- **No puppets exist**: Create at least one puppet first
- **No puppets selected**: Check at least one puppet in the creation dialog
- **Duplicate name**: Pose names should be unique (though not enforced)

### Puppets Don't Move When Applying Pose

- Check that the pose includes those puppets
- Verify puppets still exist in the scene
- Check Blender console for errors

## Advanced Usage

### Partial Pose Application

**Apply** restores the positions of all included puppets. Use separate poses to move different groups independently.
For selective recoloring, save a label with just the desired members checked, then use **Color Only** or **Key Color** on that same pose.

### Pose Interpolation

For smooth transitions between poses:
1. Create keyframes at two different poses
2. Blender interpolates positions automatically
3. Adjust interpolation curve in Graph Editor

## Next Steps

Now that you understand poses, learn how to:

- [Keyframe Animation](keyframes.html) - Animate transitions between poses
- [Update Visuals](visuals.html) - Combine pose changes with color animations

---

[Back to Home](index.html) | [Previous: Create Puppets](puppets.html) | [Next: Keyframe Animation](keyframes.html)

