---
layout: default
title: Keyframe Animation
---

# Keyframe Animation

[Back to Home](index.html)

Create animations by keyframing Morphsets, puppet positions, poses, and colors.

For structural changes, see [Morphsets](morphsets.html).

Use **Set Up Lighting** above the keyframe controls to light your current scene.
See [Scene Lighting](lighting.html) for presets and options.

Watch the full tutorial:

[![ProteinBlender Tutorial](https://img.youtube.com/vi/XLPvo1Ax3G4/0.jpg)](https://www.youtube.com/watch?v=XLPvo1Ax3G4 "ProteinBlender Tutorial")

## What is Keyframing?

**Keyframing** is the process of defining specific values at specific points in time. Blender automatically interpolates between keyframes to create smooth animation.

In ProteinBlender, you can keyframe:
- **Models and member visibility** (independently for each Morphset)
- **Puppet positions** (location, rotation, scale)
- **Poses** (apply different conformations)
- **Colors** (change appearance over time)

## Animation Panel

The **Animation** panel provides tools for creating keyframes.

### Panel Sections

- **Puppet Selection**: Choose which puppet to animate
- **Keyframe Options**: Select what to keyframe (Location, Rotation, Scale, Pose, Color)
- **Create Keyframe** button: Adds keyframe at current frame

## Creating Your First Animation

### Simple Position Animation

1. **Select a puppet** from the dropdown in Animation panel

2. **Set first keyframe** at frame 1:
   - Move to frame 1 in timeline (bottom of screen)
   - Position the puppet where you want it to start
   - Check **Location** in Keyframe Options
   - Click **Create Keyframe**

3. **Set second keyframe** at frame 60:
   - Move to frame 60 in timeline
   - Move the puppet to a different position
   - Check **Location**  
   - Click **Create Keyframe**

4. **Play animation**:
   - Press Spacebar or click Play in timeline
   - Watch the puppet move smoothly from start to end position

## Keyframe Options

### Location, Rotation, Scale

- **Location (L)**: Keyframe position in 3D space
- **Rotation (R)**: Keyframe rotation angles
- **Scale (S)**: Keyframe size changes

You can keyframe any combination:
- **L + R**: Movement and rotation
- **L + R + S**: Full transformation
- **Just R**: Rotation in place

### Pose

The **Pose** option works with your saved poses:

1. Create poses in Pose Library (see [Manage Poses](poses.html))
2. At keyframe 1: Apply Pose A, check Pose, create keyframe
3. At keyframe 60: Apply Pose B, check Pose, create keyframe
4. Blender interpolates between the two conformations!

**Important**: Pose must be applied BEFORE creating the keyframe.

### Color

To time a color change without moving the puppet, use **Key Color** on a [pose card](poses.html#saving-named-colors).

1. At frame 1, choose **Inactive** on the card and use **Key Color** with **Instant**.
2. At frame 30, choose **Active** and use **Key Color** with **Gradual** and **12 Frames**.
3. Scrub the timeline. The color holds until frame 30, reaches the midpoint at frame 36 and finishes at frame 42.

**Instant** switches on the chosen frame. **Gradual** starts there and fades linearly.
**Seconds** uses the scene's playback rate, rounded to the nearest whole frame with a minimum of one frame.
At 24 fps, **0.5 Seconds** takes 12 frames.

To combine a color change with motion, open **Create/Edit Keyframe**, select your puppet, check **Color** and choose a pose and label from the menu under its row.
The pose and transform checkboxes still control movement independently.
Choose **Current colors** to key the colors you set in the outliner with Blender's usual interpolation.

Edit or delete a timed change at its starting frame in the Animation panel. ProteinBlender manages the supporting keys for the fade or hold.
Each change stores a copy of the colors. If you later edit or delete a label, **Create/Edit Keyframe** shows **Keyed colors** so you can adjust motion or timing while keeping the original colors. To use an updated swatch, select its label again at the starting frame.

## Advanced Animation Workflows

### Conformational Change Animation

1. **Create poses** for different states (e.g., Open, Closed)
2. **Timeline**:
   - Frame 1: Apply "Open" pose, keyframe Pose
   - Frame 30: Apply "Closed" pose, keyframe Pose
   - Frame 60: Apply "Open" pose, keyframe Pose
3. **Result**: Protein opens and closes smoothly

### Multi-Property Animation

Combine multiple properties for richer animations:

**Frame 1:**
- Position puppet at (0, 0, 0)
- Apply "Unbound" pose
- Set color to blue
- Keyframe: Location + Pose + Color

**Frame 60:**
- Position puppet at (10, 0, 0)
- Apply "Bound" pose
- Set color to red
- Keyframe: Location + Pose + Color

**Result**: Protein moves, changes conformation, and changes color simultaneously.

### Growing, Twisting and Bending a Filament

An actin filament or a microtubule from **Create New Cytoskeleton**, or any helical assembly from **Create New Assembly**, is listed in **Create Keyframe** under its protein's name.
Ticking its row keys three things at once:

- where it stands (Location, Rotation and Scale, as for any row),
- how it bends (every bend control node),
- the numbers it is built from: Subunits, Rise, Twist, Strands, Stagger, Strand Twist and how many subunits are shrunk off each end,
- the colors of the subunits painted in the Cytoskeleton Subunits panel.

To animate one:

1. At frame 1, press **Create Keyframe**, tick the filament and press OK.
2. Move to frame 60 and change the filament: open **Edit Assembly** from its row and change the length or the twist, or drag its bend nodes.
3. Press **Create Keyframe** again, tick the filament and press OK.

Playing back, the filament moves between the two: a longer length grows it subunit by subunit, a twist turns its subunits, and dragged nodes bend it.
A larger Shrink takes subunits off that end one at a time, and a subunit painted a new color changes color smoothly.
**Edit Assembly** opened at any frame shows the numbers on screen at that frame.

Two things to know:

- Once its bend nodes are keyed, a filament's path keeps its nodes and its length.
  A filament keyed to grow longer than its path carries straight on past the last node.
- Like any keyframed value, a change made at a frame that is not then keyed is replaced by the animation when the frame changes.
- Clearing a subunit's color also removes its color keyframes.

### Multi-Puppet Coordination

Animate multiple puppets in the same scene:

1. **Puppet A** (Enzyme):
   - Keyframe at frames 1, 30, 60

2. **Puppet B** (Substrate):
   - Keyframe at frames 1, 30, 60
   - Coordinate timing to show binding

3. **Result**: Choreographed interaction between proteins

## Timeline Tips

### Navigating the Timeline

- **Scrub**: Drag the blue playhead to preview
- **Jump to frame**: Click in timeline or type frame number
- **Play**: Spacebar
- **Step forward/back**: Left/Right arrow keys

### Frame Rate

- Default: 24 frames per second (fps)
- 60 frames = 2.5 seconds of animation at 24fps
- Adjust in Output Properties panel

## Editing Keyframes

### Graph Editor

For precise control over interpolation:

1. Switch an editor to **Graph Editor**
2. Select your puppet object
3. See keyframes as curves
4. Edit curves to control animation timing

### Dope Sheet

For overview of all keyframes:

1. Switch an editor to **Dope Sheet**
2. See all keyframes across timeline
3. Move, copy, or delete keyframes

## Rendering Animation

Once you're happy with the animation:

1. Set output format in Output Properties
2. Set frame range (start and end frames)
3. Choose output path
4. Render > Render Animation (Ctrl+F12)

## Common Animation Scenarios

### Protein Folding

1. Create poses: Unfolded, Intermediate, Folded
2. Keyframe pose transitions
3. Add rotation for visual interest

### Enzyme-Substrate Binding

1. **Puppet 1** (Enzyme): Static or small movement
2. **Puppet 2** (Substrate): Approaches enzyme
3. Both change to "Bound" pose when close
4. Color changes to show activation

### Conformational Dynamics

1. Create multiple poses representing motion
2. Keyframe through poses in sequence
3. Loop by returning to first pose at end

## Tips and Best Practices

### Planning

- Sketch out key moments before keyframing
- Create all necessary poses first
- Test timing with rough keyframes

### Timing

- Fast movements: Fewer frames between keyframes
- Slow movements: More frames between keyframes
- Hold pose: Create two keyframes at same position

### Smooth vs. Mechanical

- Use Graph Editor to adjust curves for natural motion
- Ease-in and ease-out for realistic acceleration
- Linear interpolation for mechanical movements

### Performance

- Complex animations may slow viewport playback
- Reduce viewport complexity while animating
- Final render will be smoother

## Troubleshooting

### Keyframe Not Created

- Check that a puppet is selected
- Make sure at least one option is checked (Location, Rotation, etc.)
- Look for error messages in console

### Animation Jumps Instead of Interpolating

- Make sure you have keyframes at both start and end
- Check that you're keyframing the same properties
- Verify puppet wasn't deleted/recreated between keyframes

### Pose Changes Don't Animate Smoothly

- Poses must have same puppets
- Objects in poses must exist at both keyframes
- Check that pose was applied before keyframing

### Color Doesn't Animate

- Check the result in **Material Preview** or **Rendered** shading.
- **Gradual** starts at the previous color. Scrub forward by the specified duration to see the target color.
- In **Create/Edit Keyframe**, check **Color** and select the intended label. On a pose card, **Key Color** does this directly.
- If a simulation is hiding the puppet, clear its bake to see the original puppet's timeline keys. For a simulated copy, choose a color on its [Brain node](poses.html#changing-color-in-a-brain) and run **Simulate** again.

## Next Steps

You now have the tools to create complete protein animations!

For more advanced topics:
- [Update Visuals](visuals.html) - Advanced coloring techniques
- [Manage Poses](poses.html) - Creating complex pose libraries

## Resources

- **Blender Animation Manual**: https://docs.blender.org/manual/en/latest/animation/
- **Graph Editor**: https://docs.blender.org/manual/en/latest/editors/graph_editor/
- **Rendering**: https://docs.blender.org/manual/en/latest/render/

---

[Back to Home](index.html) | [Previous: Manage Poses](poses.html)

For structural transitions, create a [Morphset](morphsets.html) from the protein's
chains/domains. In **Create/Edit Keyframe**, check its row and choose an imported
model. For example, key Model 1 at frame 1, Model 4 at frame 45, and Model 8 at
frame 90. ProteinBlender interpolates directly between consecutive keyed models;
the dialog shows neighboring keys to explain each transition.
