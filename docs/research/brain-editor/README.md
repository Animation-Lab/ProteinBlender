# Agent brains as nodes: where we want to go and how to get there

Written December 2, 2026. Branch `feat/agent-based-ideas`.

This branch holds the working agent simulation (Agents and Simulation menus, two
built-in examples, tests) and the findings for its next step: a node-based brain
editor. The earlier design discussion is in
[`../agent-simulation-round-table.md`](../agent-simulation-round-table.md).

## Where we want to go

Feedback from the first demo:

- **No states.** A list of states and transitions is the wrong model. A protein's
  behaviour should be a **decision tree (brain)** that you draw.
- **A node editor, like Geometry Nodes.** Each saved **pose is a node** that shows
  a picture of the pose. Other nodes are **events and checks**. You connect them
  with edges in the order things happen.
- **Possibly its own editor**, separate from the sidebar menus.
- **Color changes don't matter.** Per-state colors can go.
- The target is the enzyme flowchart below: two free conformations that swap by
  half-life, an attempt to bind (proximity and orientation, then a binding
  probability), the enzyme-substrate complex, transition states, a reaction check
  (kcat), and product release or no-reaction release, all returning to the free
  state.

![Enzyme flowchart](enzyme-flowchart.png)

## What exists on this branch

| Part | Where | Status |
|---|---|---|
| Simulation engine (Brownian walk, collisions by beads, timers, meetings, binding sites, bind/release) | `proteinblender/agent_sim/engine.py` | Works, no Blender needed, unit tested |
| Agents menu (puppet, poses, states, rules, binding sites, Pose from Structure) | `agent_sim/panels.py`, `operators.py`, `props.py` | Works; the states/rules part is what the node editor replaces |
| Simulation menu (box in nm, copy counts, frames, ns per frame, skip idle wait, checklist, Simulate/Clear) | same files | Works |
| Building the scene: baked meshes, beads, keyframes, outliner refresh | `agent_sim/build.py` | Works |
| Examples: EF-Tu/EF-Ts and the simple "bump" demo, each with a load button | `agent_sim/example.py` | Works |
| Bound GDP kept out of its protein's chain | `proteinblender/core/hetero_groups.py` | Fixed |
| Tests | `tests/unit/test_agent_sim_engine.py`, `tests/integration/test_agent_sim.py`, `tests/integration/test_hetero_nucleotide_ligands.py` | Full suite: 5.1 and 5.2 pass (1406). 5.0 had one timeout in a dependency test that skips on the test machine; reruns had no failures |
| Demo scripts given at the first demo | `demo-pages/` | Static HTML |
| Node editor prototype | `prototype/` | Throwaway, not part of the add-on |

**Keeps its place with the node editor:** puppets, saved poses, Pose from Structure,
binding sites, the box, Brownian walk, collisions, baking to keyframes, the
Simulation menu.

**Replaced by the node editor:** the states list, transition rules and per-state
colors in the Agents menu.

## What the prototype showed

`prototype/brain_editor_prototype.py` draws the enzyme flowchart as a custom node
tree. Screenshot from Blender 5.2:

![Prototype](prototype-screenshot.png)

Tested on Blender 5.0, 5.1 and 5.2:

1. **A custom editor works.** A `NodeTree` subclass gets its own entry in the
   editor-type menu ("Brain Editor"), with its own Add menu, like Geometry Nodes.
   It sits beside the existing UI and needs no change to it.
2. **Pose nodes can show a picture of the pose** (`template_icon` with a preview
   image). The real version would render a thumbnail of the saved pose.
3. **Pass and Fail outputs** can be colored green and red, matching the flowchart.
   One output can feed several nodes; one input can take several links.
4. **Frames work** for grouping, e.g. "Transition states (point of no return)".
5. **Saving:** a tree needs a user (the agent pointing at it) or a fake user, or
   it is dropped on save.
6. **Loops are a problem.** The flowchart is a cycle (everything returns to the
   free state). Blender keeps looped links but marks one link in each cycle
   invalid and draws it red with a warning. Setting the link valid inside the
   tree's `update()` does not stick; setting it from a timer right after does,
   but in 5.2 the warning icon stayed on screen. Editing a saved tree in
   background mode marked five links invalid.
7. **Long return wires get messy.** Six wires run back to State 1 across the
   whole graph.

**Answer to 6 and 7:** a small **Back to: \<pose\>** node. It ends a branch and
names the pose to return to, so the graph has no cycles, no red links and no
long wires. Branches read left to right like the flowchart.

## Proposed nodes

| Node | Outputs | Meaning | Flowchart box |
|---|---|---|---|
| **Pose** (picture, "Start here" tick) | Next | Blend into this saved pose and stay in it | State 1, State 2, ES, transition states, EP |
| **Wait** | Then | Wait a fixed time or a half-life | Half life |
| **Check Proximity & Orientation** (partner, within nm, facing within °) | Pass, Fail | Is a partner close enough and facing the binding site | Check Proximity & Orientation |
| **Check Chance** (rate k) | Pass, Fail | Pass with probability P(t) = 1 − e^(−kt) | Check Binding, Check Reaction (kcat) |
| **Bind** | Then | Hold the partner; the two move as one body | Binding Successful |
| **Release** | Then | Let the partner go | Release State, Product Release |
| **Become** (agent type) | Then | Change what the held partner is, e.g. substrate to product | EP complex |
| **Back to** (pose) | — | Continue from that pose node | All return arrows |

Each Pose node gets a blend time (how long the change of shape takes); "speed = 1/kcat"
for the transition states would be the blend time of those three Pose nodes.

## How the engine runs a brain

The engine already does the hard parts (walk, collisions, meeting checks, binding
sites, binding as one body, release). What changes is how an agent picks what to
do next:

1. Each agent holds a **current node** instead of a current state.
2. Each frame the engine steps through instant nodes (checks, Bind, Release,
   Become, Back to) until it reaches one that takes time (Pose blend, Wait).
3. Check Chance draws once per attempt with P = 1 − e^(−k·Δt).
4. Check Proximity uses the existing meeting and facing-cone code.
5. The node tree is read once into plain data before the run, so the NumPy engine
   stays free of Blender and keeps its unit tests.
6. Output stays the same: ordinary keyframes, so scrubbing, saving and rendering
   need nothing special.

## Build order

Each step ends with something to show:

1. **Editor and one protein:** the Brain Editor with Pose and Wait nodes, pictures
   of saved poses, driving the EF-Tu shapes.
2. **The bump demo rebuilt as nodes.**
3. **Bind, Release and Check Chance** with EF-Tu and EF-Ts.
4. **Become and Back to:** the full enzyme flowchart. Needs a real enzyme and
   substrate chosen for it.

Keep the current menus until step 3 works, then remove the states and rules
lists.

## Open questions

1. **Exact docking position.** When the substrate binds, should it move into the
   exact position saved in the pose (guided over the last few frames, as a visible
   setting on the Bind node)? Recommended: yes. This reverses the round table's
   "bind where they land", which left a visible 0.8–0.9 nm gap between docked
   EF-Tu and EF-Ts.
2. **Whose brain.** Suggested: the enzyme owns the brain and controls the
   substrate it holds; the substrate just walks.
3. **Koff or kon.** The first binding check is labelled Koff; it reads like an
   on-rate (kon).
4. **Pass/Fail vs. racing rates.** In the ES complex, "Check Binding" and the
   step to the transition states could instead be two rates racing (unbind vs.
   react). Pass/Fail is simpler to draw; racing rates are closer to the kinetics.
5. **Failing from State 2** returns to State 1 in the flowchart. Intended?
6. **kcat appears twice** (transition speed and the reaction check). One value or
   two?
7. **Which enzyme** for step 4.

## Files in this folder

| File | What |
|---|---|
| `README.md` | This document |
| `enzyme-flowchart.png` | The target behaviour |
| `prototype/brain_editor_prototype.py` | Node editor prototype; run with `blender --factory-startup --python brain_editor_prototype.py` |
| `prototype/img/` | Pose pictures used by the prototype |
| `prototype-screenshot.png` | The prototype in Blender 5.2 |
| `demo-pages/ef-tu-demo-script.html` | Demo script: building the EF-Tu simulation from scratch |
| `demo-pages/bump-demo.html` | Demo script: two proteins that bump into each other |
