# Agent simulation: round table and red team

Findings and suggestions, written December 1, 2026 from discussions held November 30, 2026.
Participants: Claude, codex (`gpt-6.2-astra`, high) and agy (`gemini-4-neon-high`).
Both outside models read exported source of `alpha` and `feat/agent-brains-demo`; neither ran Blender.
Rounds 1 and 2 were the round table (what to build). Round 3 was the red team (what breaks).
Their complete answers are in the appendix, as given.

## Short version

1. A puppet becomes an **agent**; its saved poses become **states**; **transitions** connect them. Agents and Simulation are separate menus.
2. Agents move by Brownian motion only. The simulation owns where an agent is; a pose only arranges its parts.
3. Simulate runs offline and writes ordinary keyframes, so scrubbing, saving and rendering need nothing special.
4. Steering two proteins into the crystal position is a hidden pull, however it is dressed up. **Decision: they bind where they land.**
5. An unguided walk rarely lands on the crystal position inside one shot. Skip the wait, label it, and expect a visible offset.
6. The authoring steps are the largest risk for a new user: reference structures, pose saving and nine panels in a column.

## What everyone agreed on

| Topic | Agreement |
|---|---|
| Template | The puppet stays the editable original. Copies are separate objects. |
| State | A pose plus a color: the pose's own colors, or one replacement. |
| Timers | Both fixed and random (average) waits. |
| Pose application | Skip the controller entry, or the agent jumps back to its protein. |
| Identity | Poses need permanent ids. Names make poor references. |
| Color | Never edit node trees per frame. Key each object's own color, read by one shared material. |
| Baking | Run in NumPy, write native keyframes, replace only the run's own copies. |
| Brain editor | List first. Add a node view over the same data later. |
| Container | A real box in the scene, sized in nm. |

## Where they differed

| Question | codex | agy | Outcome |
|---|---|---|---|
| Copies | Live modifiers first, for fidelity | Shared frozen meshes, for speed | Frozen meshes. Recoloring 30 live surface copies measured 0.55 s |
| Trigger during a blend | Let the blend finish | Redirect from the current pose, once touch triggers exist | Not settled |
| Touch changes | Only the agent that notices | Either or both | Either or both |
| Box scaling | Conceded to normal gizmo scaling | Normal gizmo scaling | Size is a field in nm for now |
| First real proteins | Barnase and barstar, then EF-Tu | Same | EF-Tu and EF-Ts as the user example, the owner's preference |

## Red team findings

### The docking rule

- A walk conditioned to end in a fixed pose has an expected step toward the target that grows as time runs out. Mathematically it is a drift force.
- Capturing at 30 Å and 90° looks fake: it is nearly a full docked spacing away and a quarter-turn sideways.
- Picking a lucky seed shows a real path but misrepresents how long binding takes. Say so on screen.
- A timer cannot make an overlapping pose physically reachable. EF-Tu's Off-state loop 44-53 clashes with EF-Ts.
- Suggested instead: continue the unbiased walk, bind on close, facing, clash-free contact, keep the placement reached. agy would add a short, labelled lock-in.
- Suggested for speed: more copies, a smaller box, and a labelled "skip idle wait".

### Measured by rough Monte Carlo, 200 runs per row

Few-hit averages are very uncertain. A 250-frame shot at 10 ns per frame covers 2,500 ns.

| Pair and box | Rule | Docked | Average wait | Within 2,500 ns | Landing, RMSD to crystal |
|---|---|---|---|---|---|
| Barnase-barstar, 12 nm | 10 Å, 45° | 190/200 | 4,400 ns | 46% | 18 Å |
| Barnase-barstar, 12 nm | 10 Å, 45°, total under 60° | 117/200 | 13,600 ns | 18% | 12 Å |
| Barnase-barstar, 12 nm | 6 Å, 30°, total under 45° | 10/200 | 234,000 ns | 2% | 9 Å |
| EF-Tu / EF-Ts, 20 nm | 10 Å, 45° | 16/200 | 120,000 ns | 2% | 30 Å |
| EF-Tu / EF-Ts, 20 nm | 6 Å, 30°, total under 45° | 3/200 | 661,000 ns | 0% | 16 Å |

### Where a new user fails

1. "8-745" for a 393-residue protein, and a split part that loses its typed name.
2. Create Pose ticks every puppet, so poses silently include the wrong one.
3. Imported reference structures pile up at the origin.
4. No way to copy a pose from another structure. Both called this the hard stop.
5. Which chain of a multi-chain file to use.
6. Nine panels in one narrow column.

Suggested: a readiness checklist beside Simulate, a one-click worked example, automatic hiding, and no rigid wizard.

### QA rules

- Edit a pose or rule: mark the run out of date, keep it until replaced.
- Delete something referenced: name what is missing and block Simulate, never crash.
- Rename: references survive. Undo: one step restores everything.
- Re-simulate: replace only its own copies. Never touch puppets or their keyframes.
- Same frame, same picture: no per-frame handlers.

### Acceptance tests they asked for

- Free paths follow mean-square displacement 6Dt, with no drift.
- No overlapping agents in any frame.
- Poses checked against the PDB files by code outside the add-on.
- Rendered pixels carry the state colors, in every style, on 5.0, 5.1 and 5.2.
- Someone with no Blender background rebuilds the example from written steps, unaided.
- codex's veto test: put the last free frame beside the first bound frame. If docking needs a visible correction, the rule failed.

## Status on December 1, 2026

First version in `proteinblender/agent_sim/` on `agent-based-dev`, not committed.

| Suggestion | Status |
|---|---|
| Separate Agents and Simulation menus | Built |
| States from poses, colors, start state, show on puppet | Built |
| Fixed and random timers, touch triggers, let go, partner change | Built |
| Pose from Structure | Built; matches the PDB hinge angles within 3° (1EFU, 1OB2) |
| Bind where they land, sites must face | Built; no steering. Binding sites fill in from a complex structure |
| Walls, no overlaps, 6Dt | Built and tested, with beads standing in for surfaces |
| Skip the Wait, labelled | Built; the menu says how many frames were skipped |
| Native keyframes, one shared color material | Built |
| Checklist, out-of-date notice, auto-hide, one-click example | Built |
| GDP and water out of the chain range | Fixed and merged |
| Permanent pose ids | **Not done**: renaming or duplicating a pose name breaks its state |
| Create Pose ticking, split-part names, controller capture for domain puppets | **Not done** |
| Docking ghost, hand-placed docking, site markers | **Not done** |
| Landing error shown to the user | **Not done** |
| Per-element or per-residue palettes on copies | **Not done**: each part is one color |
| Scaling the box with the gizmo | **Not done**: it would scale the agents. Use Box Size |
| Pose changes are not checked for overlap as they happen | **Not done**: shapes can briefly intersect |
| Node view | **Not done** |
| Morphsets, filaments, linkers inside agents | **Not done** |
| Render pixel checks in every style, novice run | **Not done** |

## Suggested next

1. Permanent pose ids, and the three pose and naming fixes.
2. Docking ghost, and show the landing error.
3. A novice run of the written steps. Their confusion sets the order after that.
4. Node view, then palettes and deforming parts.

# Appendix: complete answers

Local file links were turned into plain names and headings were re-leveled. Nothing else is changed.

## Round 1: proposals

### codex

**I’d build the first slice around one real puppet opening while it tumbles.** Put its two saved poses at deliberately different places on the source protein. If the simulated agent opens in place, keeps tumbling, and shows the right member colors when rendered directly at the last frame, we’ve proved the part the sphere demo couldn’t.

1. **Data model.** An **Agent Type** identifies a source puppet and its member slots, collision radius, and mobility defaults. Its **Brain** owns states, directed transitions, and one initial state. Each **State** selects the type’s puppet within a saved pose and sets a color policy. Each **Transition** has a source, destination, trigger, and blend duration. A **Population** is one container’s request for N instances of a type. An **Instance** is one occurrence with its own root transform, state, and clock.

   Store types and brains in scene property groups, populations on the container, and generated output in a container-owned collection. Give poses, states, transitions, populations, and member slots persistent IDs. Use Blender object pointers for source objects, including the controller, and a slot per resolved member object since one outliner row can resolve to several. Upgrade legacy pose entries by matching within their recorded puppet. Surface unresolved entries for repair. Names make good labels and poor foreign keys. Deleting a referenced pose should identify the affected state before the next bake.

2. **Color.** Default to each member’s captured pose color. Where a pose has no color, use the member’s authored base appearance. Two states can share a pose. An optional state override can then make one green without duplicating geometry data. I’d make that override an explicit *replace all member colors* choice. Multiplying green into a red member can produce black. Blend resolved endpoint colors in scene-linear RGB on the same clock as the pose. Start with opaque, flat per-member colors. Alpha needs a renderable material path, and a single captured RGBA cannot reconstruct an atom-wise palette.

3. **Copies.** *Make Agent Type* registers the selected puppet as a template. *Add Population* creates one generated Empty and real child objects per occurrence. Share immutable meshes and node groups. Give each child its own transform, animation, and keyable modifier color input. Isolate any node tree or material the bake must edit. Strip copied source animation and ownership tags, and keep generated objects outside the puppet membership registry. Plain collection instances share their children’s evaluated pose, which rules them out for independent transitions.

   My **unmeasured** planning assumptions: at **10**, full copies are a reasonable target for modest puppets. At **50**, benchmark surface evaluation and scrubbing with the owner’s actual asset. At **200**, a 20-member puppet means 4,000 evaluated children before counting roots or animation curves. At that scale I’d prototype Geometry Nodes instancing **per member**, driven by baked transforms and colors, with shared evaluated member geometry. Whole-puppet instances work for discrete pose variants but don’t solve continuous blends.

4. **Pose transitions.** Simulation owns the instance root’s translation and rotation. The brain reads only the selected puppet’s member entries, already expressed relative to its controller. Compose those with the moving root using a normalized parent inverse on generated children. Calling the existing Apply Pose operator would also restore the saved controller position and could touch other puppets. Interpolate local translation and scale linearly and rotation by shortest-arc quaternion interpolation. A timer waits from completed state entry. Its expiry starts the edge blend. Zero duration cuts immediately. During a blend, motion continues and triggers are ignored. On simultaneous triggers, the first eligible outgoing edge in displayed order wins.

5. **Motion.** Use seeded translational and rotational Brownian increments in container-local coordinates. Give each type a mobility multiplier with population overrides. Apply it to diffusion coefficients so doubling mobility doubles mean-square displacement over a given time. Expose physical nanoseconds per animation frame separately from the artist’s timer in frames. Start with a cube and a conservative root-centered sphere enclosing the puppet through its supported poses and blends. Project wall crossings inward by the radius, as the demo does. Reject impossible fits. Alpha’s endpoint-to-endpoint jitter serves authored travel and would bias a free walk.

6. **Container.** *Add Simulation Box* creates a selectable wire-display cube Empty at the cursor. Its panel owns side length in nm, seed, frame range, populations, and Bake/Rebake. Draw the box and place agents using the same molecular-to-Blender scale. Allow rigid placement and rotation of the box. Edit dimensions through the side-length field so object scale cannot silently distort diffusion. An Empty makes the boundary visible while composing the shot and keeps it out of the render.

7. **Execution.** Bake offline into native Blender Actions. Sample roots each frame, key held member channels sparsely, and sample rotations through blends as needed. Key the actual color input consumed by the generated geometry. Alpha’s `pb_color` handler scans objects and pushes color into node trees, so I’d keep generated color off that path. Scrubbing and background rendering then evaluate the requested frame directly. Retain the previous bake until its replacement succeeds, make replacement one undoable operation, and flag stale output after input edits. Keep random streams for motion and rules separate so changing a timer alone preserves the walk. Live stepping, handler-played arrays, and Simulation Nodes each add another playback contract before we’ve proved puppet fidelity.

8. **Authoring.** Use separate **Agent Setup** and **Simulation Box** panels. *Create Brain* lists compatible saved poses, preselects them for import as states, and asks for the initial state. The artist then adds explicit edges such as “Closed → Open after 12 frames, blend over 6.” Never infer edges from pose-library order. Start with a state list and ordered outgoing transitions. A later node editor can edit those same records once branching becomes difficult to read in a list.

9. **Demo reuse.** Keep the Blender-independent NumPy engine, seeded placement, quaternion math, diffusion, spherical separation, and tests. Keep the distinction between diffusion time and animation time. Introduce an exact-frame timer for choreography and label the demo’s exponential timer **mean dwell** when exposed. Drop sphere drawing as the product preview. Defer binding and release. Profile the demo’s all-pairs distance calculation before promising crowd performance.

10. **Delivery order and acceptance.** Write the first acceptance case before implementation. Use a two-member puppet with visibly closed and open poses. Save Open far across the source protein, with one member changing white to green and the other staying blue. Bake one mobile instance starting Closed at frame 1, waiting 12 frames and blending over 6. At frame 13 it is still closed, at 16 it is halfway open, and at 19 it is open. Its controller follows the same positions and orientations as a same-seed bake with the edge disabled. Only the intended member changes color. Jump directly to 19 after reopening the file and compare the viewport and a background render against sequential playback. Undoing the bake restores the prior scene. Run this case on Blender 5.0, 5.1, and 5.2.

    Next, prove **two copies in different states on the same frame**, then benchmark 10/50/200. Third, add proximity based on sphere-surface gap, followed by a named local site and facing cone for relative orientation. Fourth, extend coverage to morphset internal animation and filament shape payloads, with copy-local ownership tested before enabling either.

11. **Top risks.** First, a copied modifier, material, or morphset reference can still act on the template or a sibling. Second, pose capture and parent-inverse conventions can give a convincing result until the root rotates. Third, evaluated surface geometry and bake size can exhaust the shot budget even when the simulation itself is fast.

    **Two owner decisions:** Which real puppet, representation, population, and shot length should define acceptable playback? For the first proximity behavior, should an encounter change one agent, change both, or keep the pair attached? Those are three visibly different animations.

### agy

Here is my position across all 11 points, grounded in `alpha/` and `brains-demo/`.

---

#### 1. Data Model & Vocabulary
Keep **definition** (what an agent is) separate from **simulation** (how many live in a box), matching the PO’s two-menu mental model:

- **Puppet** *(existing)*: Rigged prototype (Empty controller + exclusive members). Stays the authoring/posing workbench.
- **Agent Type** (`scene.pb_agents.agent_types`, stable int `uid`): Links one source Puppet (`puppet_id` + `PointerProperty` to controller Empty), physical/speed attributes (auto-derived bounding radius from `evaluated_bounds`, mobility, tumbling, optional binding site), and its **Brain**.
- **Brain** *(owned 1:1 by Agent Type)*: Ordered list of **States** and **Transitions**.
- **State** (stable `uid`): **`pose_uid` + color mode/override**, not two separate state machines. A state points to a saved pose of that puppet (or "keep current pose") and either inherits the pose’s colors or applies a state color override/tint.
- **Transition** (stable `uid`): Edge `from_state_uid → to_state_uid` with trigger (`TIMER`, later `MEET`/`BOUND`), trigger parameters, optional partner effect, and **blend duration** (visual morph time).
- **Container** (`Object` with `PointerProperty` `pb_agent_container`): A real Blender Empty/wireframe volume owning shape, boundary mode, seed, frame range, time scale, and **Populations**.
- **Population** (on Container): `(agent_type_uid, count, initial_state_shares)`.
- **Instance**: A generated copy `#k` of a population inside a container, tagged with `(container_uid, agent_type_uid, instance_idx)`.

**Persistence (save/load/undo/rename):** Store everything in Blender `PropertyGroup`s (never Python globals). Use `PointerProperty(type=Object)` for object references and stable `uid`s for types/states/transitions (as in `brains-demo/agent_props.py`). **Prerequisite fix in `alpha/`:** `ScenePose` (`pose_props.py`) currently lacks a `uid` and keys members by mutable `object_name`. Add a persistent `pose_uid` (UUID, backfilled on load) and a stable member slot/id on `PuppetTransform` so renaming or reordering poses never breaks brains, and poses can be applied to cloned agents.

*Rejected alternative:* Standalone reusable `Brain` datablocks decoupled from puppets (breaks because poses are puppet-specific) and parallel Pose + Color state machines (doubles authoring complexity for little v1 gain).

---

#### 2. Color
Give every State a `color_mode`:
1. **`FROM_POSE`** *(default when a pose is selected)*: Uses the per-member RGBA already captured in `ScenePose.transforms`. Preserves multi-chain/multi-domain coloring.
2. **`OVERRIDE`**: Replaces all members with one flat state RGBA (directly supports "white → green" without duplicating poses).
3. **`TINT`**: Multiplies/mixes a state color over each member’s pose color.

During a transition, linearly blend RGB and alpha over the transition’s blend duration in lockstep with the pose transform blend.

**Critical pipeline change:** Do **not** drive agent copy colors with `apply_color_to_object` (`visual_style.py`) or `frame_change_handler.py` — that mutates per-object Geometry Nodes trees, duplicates `MN_Transparent_*` materials, triggers `obj.data.update()`, and calls `obj.select_set(True)` every frame. Instead, give agent copies one shared material that reads `Object Info → Color` (`obj.color`, or `Attribute` with `attribute_type='INSTANCER'` in GN crowd mode) and mixes/overrides MolecularNodes’ `Color` attribute in the shader. Zero GN re-evaluation, zero per-copy materials, Cycles + EEVEE parity, natively keyframeable.

*Rejected alternative:* Duplicating `DomainNodes` and `MN_Transparent_*` per copy and driving `pb_color` via frame-change handler (freezes playback and corrupts viewport selection).

---

#### 3. Puppet → Agent & Getting N Copies on Screen
**Making an agent:** Non-destructive "Make Agent from Puppet" keeps the user’s original Puppet intact as the **master prototype** (parked/hidden from render when simulated, still editable for creating new poses). Record its ordered member list (`0..M-1`) and auto-compute default collision radius from evaluated bounds.

**Instancing strategy (two-tier on one sim engine):**
- **Tier 1 (Slice 1–3, N ≤ ~50): Real object clones sharing one evaluated mesh per prototype member.** Evaluate each prototype member’s `MolecularNodes`/`DomainNodes` modifier **once** into a shared static `Mesh` datablock (retaining the `Color` attribute). Each copy is an Empty controller + `M` child Mesh objects sharing those `M` datablocks and the single `obj.color`-aware shader. Full per-copy member poses, per-member colors, standard Blender rendering/motion blur, and individual copies remain inspectable/tweakable.
- **Tier 2 (Slice 4, N = 50–200+): Single Geometry Nodes Population object per Agent Type** instancing the `M` evaluated member meshes from cached per-frame transforms + `INSTANCE`-domain RGBA attributes.

**What breaks at scale:**
- **10 agents (~40–50 objects):** Naive live-GN clones already stutter on `Style Surface` (40+ Marching Cubes evaluations) and `frame_change_handler` slows scrubbing. Evaluated-mesh clones run at 60 fps.
- **50 agents (~200–250 objects):** Live-GN clones freeze/OOM on `Style Surface`. Evaluated-mesh clones stay smooth; baking F-curves takes ~1–2 s and adds a few MB to `.blend`.
- **200 agents (~800–1000 objects):** Real object clones hit depsgraph overhead, outliner clutter, slow F-curve baking (5–15 s), and large Action data. Tier 2 GN instancing is needed here (1 depsgraph object instead of 1000).

*Caveat:* Morphsets (deforming vertices inside a member) and Filaments cannot share one static mesh across copies at different phases; defer to Slice 4 (sampled mesh bank or shape keys).

*Rejected alternative:* Blender Collection instances (`instance_type='COLLECTION'`) — cannot vary internal member transforms per copy, so per-copy pose transitions are impossible.

---

#### 4. Pose Transitions
- **Fixing the controller problem:** `PROTEINBLENDER_OT_apply_pose` (`pose_library_panel.py`) restores `is_controller=True` entries relative to the parent protein, teleporting the puppet back to the protein. For agents, **the simulation exclusively owns the controller’s world transform**. Agent pose application **must skip `is_controller` entries** and apply only member local transforms relative to the copy’s controller, matched by member slot (not `object_name`). Convert `PuppetTransform.rotation_euler` to hemisphere-aligned quaternions for shortest-path slerp.
- **Trigger wait vs. transition duration:** Strictly separate. `wait_s` (exponential mean) or a proximity event controls *when* the logical state switches (preserving clean memoryless Markov rates); `blend_s` (e.g., 0.3 s, 0 = instant) controls the *visual* interpolation duration of member transforms and color.
- **Interruption:** If a new transition fires mid-blend (`0 < u < 1`), snapshot the agent’s **currently interpolated** member transforms and colors as the new blend origin and smoothly interpolate to the new target—no snap/pop.

*Rejected alternative:* Blocking transitions during visual blend (distorts Markov kinetics and drops proximity hits) or snapping on interruption (visible visual pop).

---

#### 5. Motion
- **Free Brownian walk:** Drop `utils/brownian.py`’s keyframe-anchored jitter; adopt `brains-demo/engine.py`’s overdamped Wiener diffusion (`dx ~ N(0, sqrt(2 D_t dt))`, incremental quaternion spin `dθ ~ N(0, sqrt(2 D_r dt))`) with adaptive substepping.
- **Per-agent speed attributes:** Expose `mobility` (scales diffusion; `0` = stationary/anchored) and `tumbling` (rotational scale, default `< 1` like `0.25` for readability), with a toggle between **Physical (Stokes-Einstein from radius/MW)** and **Direct (artist-friendly speed)**.
- **Container shapes & walls:** Abstract container geometry behind `sample_point(radius)` and `constrain(pos, radius)` in the bpy-free engine. Start with **Box** + **Reflect** walls (specular reflection keeps uniform equilibrium density without wall-clumping) and optional **Wrap**; add **Sphere**, **Cylinder**, and **Custom Mesh (BVH)** in Slice 4.

*Rejected alternative:* Reusing `utils/brownian.py` (requires user endpoint keyframes, no free walk/collisions) or Blender Rigid Bodies (unstable for overdamped diffusion, non-deterministic across builds).

---

#### 6. The Container
Make the Container a **real Blender Empty** (`CUBE` display for box, `SPHERE` for sphere) with `obj.pb_agent_container`, created via a **"Create Container"** button in the Simulation panel (auto-sized to a sensible multiple of active puppets). It owns a managed Blender sub-collection for generated instances.

Why a real object: animators can position, rotate, and scale the volume with normal `G/R/S` gizmos relative to membranes or organelles, and a scene can hold **multiple containers** (e.g., inside vs. outside a vesicle). The engine simulates in container-local coordinates and maps results into container world space.

The Container owns: `populations` (list of `agent_type_uid`, `count`, initial state shares), `seed`, `frame_start`/`frame_end`, `ns_per_frame`, `tumbling`, `boundary_mode`, and a `config_hash` to flag stale bakes.

*Rejected alternative:* Scene-wide singleton `box_nm` scalar (as in `brains-demo`) — cannot be placed with gizmos or duplicated for multi-compartment scenes.

---

#### 7. Execution
**Deterministic full-range simulation in NumPy, baked to Blender data:**
- **Slices 1–3 (Tier 1 clones):** Clicking **Simulate** runs `engine.simulate(spec, n_frames)` in milliseconds, then bulk-writes native Blender F-curves (`location`, `rotation_quaternion` on controllers & members; `color` on members) into container-owned Actions.
  - **Scrubbing:** Instant forward/backward, zero Python per frame.
  - **Rendering (EEVEE/Cycles/CLI):** 100% identical to viewport, native motion blur, zero handler race conditions.
  - **Save/load/undo:** Native `.blend`, zero external cache files.
  - **Re-running:** Overwrites only container-owned Actions/instances; prototype puppets untouched.
- **Slice 4 (Tier 2 GN crowd mode):** Same deterministic engine writes a compact trajectory cache indexed in O(1) by `frame - frame_start` (pure random-access `f(frame)`, never stateful forward stepping) to update GN instance attributes via `foreach_set`.

*Rejected alternatives:* Live forward-stepping `frame_change` handler (breaks scrubbing and viewport/render parity) and Blender Simulation Nodes (cannot cleanly express general Markov/binding/pose-lookup rules, untestable outside `bpy`, brittle across 5.0–5.2).

---

#### 8. Brain Authoring UI
**v1: Two dedicated Properties > Scene panels (States-first), no custom `NodeTree` yet.**
1. **Agents & Brains panel:**
   - Pick a Puppet → **Make Agent**.
   - **States first** (as PO noted): "+ Add State from Pose" (with pose dropdown/preview) or "+ Populate from Puppet Poses" (one click adds a state per pose of that puppet), plus color mode (`From Pose` / `Override` / `Tint`) and swatch.
   - **Transitions below:** Sentence list (`Closed → Open: after ~3 s, blend 0.3 s`) with inline editor and `rule_problem()` diagnostics (adapted from `brains-demo`).
2. **Simulation Container panel** (separate menu, as requested): Create/select Container, size/boundary, **Populations** (`Agent Type` + `Count` + start %), seed, frame range, and **Simulate** button + post-bake event summary.

**v2 (later slice):** Add an optional visual Node Graph view that reads/writes the exact same `PropertyGroup`s—never make `bpy.types.NodeTree` the storage format.

*Rejected alternative:* Custom `NodeTree` first as sole editor/store (forces workspace splits, breaks ProteinBlender’s Properties-sidebar workflow, high Blender 5.0–5.2 UI maintenance cost before validating puppets+poses).

---

#### 9. Reuse vs. Drop from `brains-demo`
- **Reuse:**
  - `engine.py`: Pure-NumPy bpy-free core, frozen specs, seeded RNG, Stokes-Einstein diffusion + adaptive substepping, quaternion helpers, `_relax()` overlap separation, competing-rates Markov event arbitration, `MEET`/`BOUND` + smooth `_swing()` docking, `_shares_to_counts`.
  - `agent_props.py` patterns: Stable int `uid`s, `_ENUM_CACHE` dynamic enums, `describe_rule()`, `rule_problem()`.
  - `agent_panel.py` UX idioms: Sentence rule list, validation warnings, preset examples structure.
- **Drop:**
  - `agent_preview.py` GPU sphere renderer as primary output and wall-clock `bpy.app.timers` stepping.
  - Global single-box `world.box_nm` and `count` on `PB_AgentType` (move to Container/Population).
  - Hardcoded `+Z` binding axis (later replace with puppet-attached site Empty/vector).

---

#### 10. Slices & Acceptance Test
- **Slice 1 (MVP):** Stable `pose_uid`/slot mapping; Make Agent from Puppet (evaluated-mesh clones + `obj.color` shader); States-first Brain panel (`TIMER` transitions + pose/color blend); Box Container + Populations + deterministic NumPy sim baked to F-curves.
- **Slice 2:** Multi-type populations, `MEET` proximity trigger (distance, partner state, chance, mutual state change), collision relaxation (`_relax`), post-bake stats/event log.
- **Slice 3:** Directional binding sites on puppets, `MEET` facing-cone + `bind` docking, `BOUND` release, coupled complex diffusion.
- **Slice 4:** Tier 2 GN Population renderer (200+ agents), Sphere/Cylinder/Mesh containers, synced visual Node Graph view, Morphset support.

**Slice 1 Acceptance Test (code-independent):**
- *Setup:* Import a 2-chain protein, create 1 Puppet, save **Pose A** (chains close, white) and **Pose B** (chain B rotated 90° and offset, green). Create an Agent Type from the puppet; add States A & B mapped to Poses A & B; add `TIMER` rules `A → B` and `B → A` (mean wait `1.0 s`, blend `0.25 s`). Create a Box Container (`20×20×20 BU`), add `N = 10` agents starting 100% in A, seed `42`, frames `1–120`, click **Simulate**.
- *Pass criteria:*
  1. All 10 controllers move and rotate continuously inside the box across frames 1–120 (none teleport back to the original protein or exit the box).
  2. By frame 120, agents occupy different states simultaneously: State-B copies show Pose B’s chain B offset/rotation and render green; State-A copies show Pose A and render white.
  3. Mid-transition frames show intermediate chain B transforms and intermediate white-to-green color (no snap).
  4. Scrubbing `120 → 1 → 60`, saving/reloading `.blend`, and rendering frames 1 & 60 in EEVEE/Cycles all match the viewport; re-simulating with seed `42` reproduces identical transforms.

---

#### 11. Top 3 Risks & Questions for the PO
**Top 3 Risks:**
1. **`Style Surface` & Color Pipeline Coupling:** Cloning live `DomainNodes` or using `visual_style.py`/`frame_change_handler.py` will freeze Blender at ~10–30 agents and break selection/renders. Evaluated-mesh sharing + `obj.color` shader override must land in Slice 1.
2. **Pose/Puppet Identity Fragility:** Without stable `pose_uid`s, slot-based member matching, and skipping `is_controller` entries, renaming poses or cloning puppets will silently misapply transforms or snap agents back to the prototype.
3. **Premature UI/Scope Expansion:** Building a custom `NodeTree` editor or supporting deforming Morphsets before Slice 1 works with real rigid puppets risks weeks of plumbing with zero user-visible proof.

**Questions Only the Product Owner Can Answer:**
1. **Target scale & style for first real scenes:** Do your first target animations need ~5–30 agents (hero shots where tweaking individual copies matters) or 100–500 agents (crowded cellular views), and do they rely heavily on `Style Surface`?
2. **Pose vs. color authoring workflow:** Will users usually capture colors inside each Pose in the Pose Library, or frequently want one structural pose reused across multiple color-only states (e.g., white vs. green)?
3. **Proximity vs. directional docking priority:** When you said *"define agent proximity and relative positions"*, is center-to-center distance enough right after timers, or do you immediately need directional binding pockets (ligand docking onto a specific face of a receptor)?

## Round 2: rebuttals

### codex

**D1. Keep live modifiers for the first puppet.** Fidelity decides this one. Compare each copy beside its template in the same shot. Test cartoon and ribbon material assignments, sphere styles that emit points or instances, surface geometry, by-element palettes, alpha, and illustration outlines. A converted mesh retaining a `Color` attribute proves only part of that. “Keep authored colors” must preserve the palette even when pose capture recorded one RGBA per member. A flat replacement should affect only the selected members.

I underestimated the cost of evaluating a modifier on every copy. For rigid members, I favor agy’s shared evaluated mesh once it passes those visual checks. Rebuild it when the template geometry, style, or materials change. Sharing amortizes geometry across copies, but realizing spheres or storing a dense surface can enlarge the file. Bake time, scrub rate, and file size at 10/50/200 remain unmeasured.

Solid viewport mode skips shader nodes. Its **Color → Object** setting can show the animated object display color, but judging a shader’s palette mix or transparency requires Material Preview or Rendered mode. [Blender viewport shading manual](https://docs.blender.org/manual/en/5.2/editors/3dview/display/shading.html)

**D2. One first, two immediately afterward.** One rotating puppet exposes a bad coordinate conversion. Two copies deliberately placed in opposite states expose shared animation or color leaking between siblings. Ten randomized copies make both failures harder to diagnose. Use ten for the first timing measurement.

**D3. Finish the blend in v1.** A six-frame opening should reach its authored endpoint. Start the destination’s clock on arrival and evaluate current proximity then. I concede agy’s kinetics objection. An encounter entirely inside the blend is missed, and blend time lengthens the interval between events. That behavior belongs in the rule description.

**D4. Offer both timers.** Default to “wait 12 frames” for choreography. Offer “random wait, mean 12 frames” for a population, sampled independently on each state entry. My fixed-only proposal would make identically initialized agents change color in lockstep. The author chooses the edge and its timing.

**D5. Use the scale gizmo.** My locked-scale proposal made sizing a box against a membrane unnecessarily awkward. Show the resulting three dimensions in nm, with numeric editing. Use those dimensions for the walls and apply only the box’s translation and rotation to agent trajectories. Stretching the box along X must leave protein width and diffusion step size intact.

**D6. Replace only for v1.** An animator should be able to turn one member green while its neighbor retains its elemental palette. Blend toward the replacement during the transition. Tint deserves a separate control once there is a shot that specifies how much underlying color should survive.

**D7. Preview on the template before a container exists.** Click a state to see its pose and color. Play a selected cycle on the same puppet, using the bake’s timing and interpolation. Stopping restores the artist’s pose, colors, and frame. I missed this authoring step. Full-bake edit latency is unmeasured, and a fast bake would still require setting up a population to answer “does this opening look right?”

**D8. Keep the list for now.** The strongest case for nodes is that an animator can trace a fork, a return loop, and an unreachable state in one view. Sentence rows make the artist reconstruct that picture mentally. Try a branched example with the owner. If they cannot predict the next state or identify a missing connection, move the graph editor ahead of additional trigger types.

**D9. Proximity observes.** Docking steers a partner toward a target and belongs behind an explicit binding rule. Overlap correction is compatible as an excluded-volume constraint, though it changes trajectories. First measure the gap between root-centered bounding spheres within one container. On an eligible step, only the observing agent takes its edge. Read both states before applying changes. Resolve competing edges by displayed priority, then partners by smallest gap and stable instance ID.

**D10. Resolve dependencies beyond membership.** A multi-protein puppet can have a linker whose endpoints must follow two *copied* members. Test that while another puppet in the same saved pose stays untouched. Flag unsupported flexible DNA explicitly. Treat overlapping containers as independent, measure peak undo memory on rebake, and provide a way to detach a baked copy before hand-editing it.

**Ordered slices**

1. Preview two states on the template and bake one tumbling puppet. Reopen directly at the blend midpoint and check pose, color, and render.
2. Prove two-copy independence, then compare live and cached styles at 10/50/200, including restyling, file size, and undo.
3. Add proximity and test simultaneous encounters with a branched brain.
4. Use the branching trial to prioritize graph editing, then extend to directional sites and deforming members.

**Biggest remaining worry:** A copy can have the correct silhouette and timing while silently losing the palette that tells a biologist which atoms or domains they are looking at.

### agy

#### Round 2 Positions

**D1 (Copies & Color): Hybrid — concede static-mesh flaws, decide via a 1-hour benchmark.**
I concede to codex that naive `to_mesh()` breaks `Style Spheres` (MolecularNodes point clouds/instances drop or explode polycount), goes stale when the template is restyled, and shader `Object Info` does **not** render in Workbench Solid mode (unless set to `Object` color, hiding multi-color palettes). Conversely, `illustration.py` *does* forward linked `Principled BSDF` `Base Color` and `Alpha` automatically, so an `Object Info` shader works cleanly with Illustration/Outlines, alpha, and `Attribute("Color")` palettes. **Unmeasured:** whether Blender 5.0–5.2 re-evaluates upstream `Style Surface` Marching Cubes every frame when only a downstream `Set Color` GN input is keyframed. **Decision:** Benchmark that first. If upstream surface geometry stays cached across color keyframes, take codex's live GN copies (zero staleness, full style fidelity, Solid `Attribute` visibility). If it re-evaluates `Style Surface`, use shared evaluated datablocks (Mesh *or* PointCloud, auto-refreshed on Bake) + one shared `Object Info` shader.

**D2 (Slice 1 size): Concede to codex & Claude (N=1 first).**
One agent isolates controller-free pose application, parent-inverse math under rotation, and color blending without confounding instancing or multi-copy ownership bugs. Scaling to N=10 follows immediately in Slice 2.

**D3 (Interruption): Concede to codex & Claude for Slice 1 (ignore during blend); upgrade to retargeting in Slice 2.**
Ignoring triggers mid-blend is predictable for timed choreography. Once `MEET` lands, ignoring a collision mid-blend silently drops reaction events and distorts kinetics; snapshotting the interpolated pose/color as the new blend origin in the NumPy baker fixes it cleanly.

**D4 (Timer): Both (`Fixed frames` + `Mean dwell`), defaulting to `Fixed frames` in Slice 1.**
Animators choreographing *"white to green"* want exact frames; biologists simulating populations want exponential waits so copies desynchronize naturally. One `TIMER` trigger with a `Fixed / Random (mean)` toggle serves both cleanly.

**D5 (Container size): Hold with agy & Claude (normal gizmo scaling), neutralizing codex's distortion risk.**
Animators expect `S` (including non-uniform `S X/Y/Z` for flat membranes) to size a volume. Derive box `(Lx, Ly, Lz)` in nm from `abs(scale) * display_size * 2` with a live nm panel readout, and **do not parent instances under the scaled Empty** (bake in container-world space under an unscaled collection root) so scale never distorts agents or diffusion.

**D6 (Color override): Concede to codex (`From Pose` + `Replace` only in v1).**
Multiplying green over a red member produces muddy/black results. `From Pose` (default) plus flat `Replace` covers the real need; tint/mix can come later if requested.

**D7 (Bake vs. template preview): Add lightweight state preview on the template puppet.**
Re-baking a box just to check a state's pose and color makes brain authoring sluggish. Clicking a state in the Brain panel should preview its pose and color on the template puppet (with one-click restore, and optionally preview one transition) before any container exists. Keep full-container runs strictly offline-baked.

**D8 (Deferring the Node Editor): Keep list-first, store graph-native records.**
*Strongest case we're wrong:* The PO explicitly asked for a node mental model (*"connect them in the order you think"*). Branching 4-state cycles are readable as graphs and opaque as flat lists, and deferring risks never shipping the node view.
*Decision:* Still defer custom `NodeTree` UI until after proximity (Slice 4). Custom Blender node editors carry heavy 5.0–5.2 UI maintenance and workspace friction before puppet/pose fidelity is proved. Store `ui_pos` on `State` records now so the later node view edits the exact same `PropertyGroup`s.

**D9 ("No forces" vs. `_relax`/`_swing`, and proximity v1):**
Hard-sphere `_relax` is steric exclusion, not an attractive force—proteins shouldn't overlap, so it is compatible and necessary. `_swing` *does* act like a snapping constraint, so keep it strictly opt-in for explicit binding (Slice 3), never active during plain proximity.
*Proximity v1:* Measure surface-to-surface gap (`dist - R_a - R_b`) between root-centered bounding spheres; each rule sets self `to_state` plus optional `partner_to_state` (`Keep` by default, supporting one- or two-agent change); break ties with `brains-demo`'s seeded per-substep random arbitration (max one event per agent per substep).

**D10 (Missed by all three):**
1. **Undo bloat & hand-edit protection:** Rebaking tens of thousands of F-curve keys swells Blender's global undo stack; wrap rebake in one operator reusing container-owned Actions, and warn before overwriting hand-edited copies.
2. **Multi-protein puppets, linkers & non-rigid payloads:** Puppets can span proteins with distinct parent transforms, and `ScenePose` can span multiple puppets or carry filament JSON/morphsets. Filter poses strictly by puppet member slots, account for linkers if they aren't members, and explicitly warn on unsupported filament/morphset payloads instead of silently dropping them.
3. **Overlapping containers:** Independent containers won't collide across boundaries—document this upfront.

---

#### Final Ordered Slice List
1. **D1 Benchmark + Slice 1 (N=1):** Measure GN color-keyframe caching; ship stable `pose_uid`/slots, template state preview, and 1 mobile puppet in a resizable Box with `Fixed/Mean` `TIMER` pose+color blends baked to F-curves.
2. **Slice 2 (Crowds + Proximity):** N copies (benchmark 10/50/200), multi-type populations, `_relax` exclusion, surface-gap `MEET` with retarget-on-interrupt and optional partner state change.
3. **Slice 3 (Directional Binding):** Puppet-local binding sites, facing cones, opt-in `_swing` docking, `BOUND` release, coupled complex diffusion.
4. **Slice 4 (Scale & Graph UX):** Geometry-Nodes instancer for 200+ agents, Sphere/Cylinder/Mesh containers, synced Node Graph editor over the same `PropertyGroup`s, Morphset/filament support.

**Single biggest remaining worry:** Whether Blender 5.0–5.2's GN cache lets live modifiers animate per-copy color without re-evaluating `Style Surface`—if not, preserving every MolecularNodes style (especially `Style Spheres` point clouds) across static evaluated copies is our hardest technical seam.

## Round 3: red team

### codex

(a) Structural biologist following the instructions literally

Step 2 loses me first. “Split at 204” leaves me guessing which piece gets residue 204. Then I see “8–204” instead of my name and “205–745” for a 393-residue protein. Show “Split after 204,” preview both protein ranges, retain both names, and separate waters and ligands before splitting. Step 3 should offer “Create puppet from these two parts” directly from that result.

Steps 4–5 make selection history part of the protocol. Create the initial pose with each puppet, let me name it Off or Free there, and retire the separate pose-saving clicks. Identify every chain by PDB ID, chain letter and molecule name. Imports used as references should disappear from both viewport and render automatically once setup is complete.

Steps 6–7 are the hard stop. Give me “Fit pose from structure” with a chain picker, an overlay, and matched/available residue counts per member. The small core RMSD hides the clashing 44–53 loop. Show that loop against EF-Ts before I accept. Step 9 should reuse the same 1EFU placement to save the partner relationship, including a reference frame for a domains-only puppet. Making me reconstruct that placement discards the best information the import supplied.

Steps 8–11 need two menus. Agent owns states, colors and transitions. Simulation owns counts, box, duration and bake. Let Busy reuse Free’s geometry. Show the coupled release as one rule naming both partners. Ship a worked example plus a short checklist whose failed rows open the relevant controls. Skip a separate wizard. The real test is whether I can rebuild the example from an empty scene.

(b) Skeptical biophysicist

M3 has a destination and a deadline. Its expected next displacement points toward the target and grows more urgent as time expires. “Endpoint-conditioned docking animation” is an honest label. For the owner’s version, continue unbiased translation and tumbling through encounters. Bind only at close, correctly oriented, clash-free contact, lock the relative placement actually reached, then diffuse the pair as one body. Use collision substeps finer than a movie frame. Test the bound geometry on entry and the released geometry on exit. A timer cannot make an interpenetrating pose accessible.

I would use 30 Å/90° to flag an encounter only. At that tolerance the proteins can be nearly a docked center-spacing off target and a quarter-turn sideways. Lock there and the viewer may see two separated proteins tumbling together. Correct it afterward and they see a noisy glide.

M4 selects legitimate trajectories but biases the displayed waiting time. Default to one ordinary run, including misses. Offer “Find an encounter by frame X” separately, with a trial cap, seed, attempts and selection criterion. Estimate the fraction hitting by X from independent trials under the actual settings, with uncertainty. The supplied 7,900 ns mean alone cannot give that fraction for a 2,500 ns shot.

Start with barnase–barstar, one biological dimer from 1BRS. Separate its two bound chains into rigid puppets and recover their interface. That tests authorship and docking with one import. Keep EF-Tu/EF-Ts as the second test for domain motion, clashes and release. Label 1OB2 “On proxy” because its GTP analogue, tRNA and kirromycin define the observed context. [1BRS structure](https://www.rcsb.org/structure/1BRS) · [1OB2 structure](https://www.rcsb.org/structure/1OB2)

Show docking orientation with translucent target partners and matching colored site markers. Without a complex, let me pick three non-collinear surface landmarks per partner to define contact center, facing and twist. Preview the opposed faces, provide a twist dial and gap control, and show distance, angular error and clashes on the overlay. Save the placement in partner-local coordinates so rotating the scene changes nothing.

(c) QA engineer

Use real member objects sharing static geometry, with independent transform actions. Key each visible member’s object color with constant interpolation. Set Solid shading to Object color in the ProteinBlender workspace. For Material Preview and renders, every simulation style’s material must read Object Info Color, including materials on instanced geometry. Verify which object supplies that color for each style. The 0.55 s surface result rules out animating the shared geometry-node input. The 1 ms transform result establishes no viewport frame rate. [Blender viewport display](https://docs.blender.org/manual/en/5.2/render/workbench/display_settings.html)

Edit a pose, puppet or chain — mark dependent setups stale and retain the last bake until replaced.  
Delete one — identify the missing dependency and offer relinking before rebake.  
Rename — stable references survive and labels update.  
Undo — restore the complete operation, including generated copies and partner links.  
Save/reload — restore rules, seed, timers and identical baked playback.  
Re-simulate — replace only this run’s output after the new bake succeeds.  
Existing puppet keyframes — preserve source actions and bake into fresh copy actions.  
Two brains on one puppet — allow alternate agent definitions, with one active brain per copy.  
Pause or scrub — the same frame always shows the same state.  
Change FPS — change playback speed only. Changing ns/frame invalidates the bake.

Build in this order: chain-to-puppet and initial pose, reference-derived docking preview, Agent rules, Simulation counts and collision-checked diffusion, then bake and replay. Ship one disclosed encounter seed for the tutorial. Defer seed search and multi-domain fitting until the rigid-pair workflow passes.

Acceptance requires a novice rebuilding it unaided, an independent 1BRS overlay matching interface landmarks within the displayed tolerances, and free trajectories following mean-square displacement 6Dt before boundary effects. Scrub across capture and compare two differently colored copies in actual viewport and rendered frames for every style on 5.0, 5.1 and 5.2. Measure interactive playback there.

The likeliest owner veto is visual: “They meet sideways, then something pulls them into place.” Show the last free frame and first bound frame side by side. If docking needs a visible correction to sell the contact, the capture rule failed.

### agy

Q1. WHERE THE NOVICE FAILS (HOSTILE BIOLOGIST)

Exact failure points in the 12 steps:
- Step 2 (Split Chain A at 204): Residue range reads 8-745 because GDP/waters are still inside the chain, and the first domain row reverts to "Chain A: 8-204" instead of the typed name. A biologist assumes the import or split failed. Cheapest fix: merge fix/subunits-eye-and-morph-linker and fix the domain display name bug first.
- Step 3 (Tick both domains -> Create Puppet): Easy to tick Chain A instead of expanding it, and get_puppet_protein_object in pose_library_panel.py fails for domain-based puppets because a domain's parent_id is the chain, not the molecule. Cheapest fix: resolve domain -> chain -> molecule in get_puppet_protein_object.
- Step 5 (Download 1EFU; Create Pose "Free" with only EF-Ts ticked): Two traps. First, 1EFC, 1EFU (4 chains), and 1OB2 all stack at the origin into an unreadable 7-chain hairball while "hide unused chains" is buried at Step 12. Second, PROTEINBLENDER_OT_create_pose ticks every puppet by default, so novices silently save EF-Tu inside EF-Ts's "Free" pose. Cheapest fix: default Create Pose to the active/selected puppet only, and auto-hide reference structures imported for poses/dockings.
- Step 6-7 (Pose from Structure): Novices do not know 1EFU has two heterodimers (A+B, C+D) or which chain of 1OB2 is EF-Tu. Cheapest fix: show chain sequence/match preview in the picker and hide the reference PDB automatically.
- Step 8 (EF-Ts Free + Busy using identical pose; colors set here): Requiring a fake Busy state just to prevent double-binding is pure programmer leakage, and Pose already stores color, creating a color conflict. Cheapest fix: make binding occupancy automatic (one partner per site while bound) and make the Agent state color authoritative.
- Step 9-11 (Three new panels stacked onto six existing Scene panels in a 30%-width column; "after 60 frames" vs "ns/frame"; separate "Find a Run" and "Simulate"): Nine scrolling panels lose the user; skipping "Find a Run" yields a dead 250-frame movie; template puppets sit unhidden in the box.

Steps that should disappear: Step 12 manual hiding (auto-hide references and templates on Simulate), manual EF-Ts Busy state, manual unticking in Create Pose, and a separate "Find a Run" button.

Guidance UI: Skip a rigid wizard (breaks on edits). Ship two things: a compact inline Readiness Checklist above Simulate with one-click fixes (hidden/visible clashes, missing poses, wait-time warning) and a one-click Load Example Scene.


Q2. PHYSICS AUDIT OF M3 AND M4 (SKEPTICAL BIOPHYSICIST)

M3 is NOT "nothing driving it." By Doob's h-transform, a Brownian bridge conditioned to hit target x* at frame N is mathematically identical to unbiased diffusion plus a diverging harmonic drift force -(x - x*)/(N - t). Worse, over N frames from 30 A / 90 deg on an interlocked interface where loop 44-53 clashes, bead-overlap rejection will stall the bridge and force either interpenetration or a final-frame teleport.

Capture at 30 A / 90 deg will look fake on screen: 30 A is nearly the entire 33 A docked center-to-center distance, and 90 deg is sideways. Viewers will see two distant, misaligned proteins suddenly lasso together and swing into a lock—an unmistakable invisible tractor beam.

M4 (seed cherry-picking) is extreme-tail selection: finding a <2,500 ns hit when mean wait is 8,000-2,000,000 ns selects rare paths that happen to drift straight at each other, and searching thousands of seeds will freeze Blender or force huge tolerances.

Better and honest alternative:
1) Raise concentration: 10 EF-Tu + 10 EF-Ts in a 20 nm box raises encounter rate ~100x with zero steering.
2) Use a tight, physically defensible capture window (surface-to-surface gap <6-8 A, angle <35-45 deg) and a short, honestly labeled "Snap-in / Encounter lock-in" (never call it unguided Brownian).
3) For 1-vs-1 shots, use an honest "Pre-roll to first encounter": run unbiased diffusion in fast-forward until near-contact, then start the 250-frame recording 30-40 frames before capture. Label it explicitly as "Skip idle wait."


Q3. SHOULD EF-TU + EF-TS BE THE FIRST TEST?

No. Keep EF-Tu + EF-Ts as the second milestone, not the first test. It combines every hard edge case at once: two-domain splitting, GDP/water residue clutter, 4-chain asymmetric units (1EFU), tRNA/kirromycin crystal caveats (1OB2), a deep interlocked EF-Ts hairpin, and a rigid-body clash in Off-state loop 44-53.

Better first test: Barnase + Barstar (1BRS, or unbound 1A2P + 1A19 docked via 1BRS). Both are tiny, single-domain, rigid globular proteins with a clean, flat, non-interlocking interface, fast surface meshes, and textbook diffusion-controlled association. Once Barnase-Barstar runs cleanly end-to-end, add multi-domain Pose-from-Structure for EF-Tu + EF-Ts.


Q4. DEFINING AND SHOWING DOCKING ORIENTATION

Internally, a docking is the 6-DOF relative rigid transform between Partner A and Partner B puppet frames plus capture distance/angle tolerances.

With a complex structure: user picks PDB complex and maps chains to agents; match_structures computes the exact transform and flags steric clashes.
Without a complex structure: never expose Euler angles or matrices. Provide a "Place Docked Pair" mode that spawns Partner B's ghost next to Partner A so the user drags/rotates it with normal viewport gizmos (optionally snapping two clicked domains/residues to face each other first) and clicks "Save Placement."

Display: while editing a docking rule, draw a translucent ghost of the docked partner, a colored patch disc/arrow on each binding face, and a faint capture shell/cone showing exact distance and angle tolerance.


Q5. COPIES AND COLOR ON BLENDER 5.0-5.2

Do not animate Geometry Nodes color inputs or use frame_change_handler's pb_color path—mutating GN dirties the shared tree and re-runs Style Surface marching cubes across all 30 copies (0.55 s/frame).

Simplest fast implementation: share the mesh and a static GN modifier tree per template part (zero per-frame GN rebuilds), and assign one shared material per agent whose Principled BSDF Base Color reads ShaderNodeObjectInfo -> Color (instead of, or tinting, the Color attribute). Keyframe each copy's native obj.color (RGBA) directly via Blender 5.0+ slotted actions (utils/animation.py) with CONSTANT interpolation. This requires zero per-object materials, zero frame-change handlers, works natively in Cycles, EEVEE, and Illustration mode (core/illustration.py automatically forwards Base Color links), and works in Solid view with Object color mode. Verify all six MN styles (especially instanced Style Spheres) inherit obj.color on Blender 5.0-5.2.


Q6. QA FAILURE MODES (REQUIRED BEHAVIOR)

- Edit pose/puppet/chain: Reference by immutable UUID; mark simulation stale, re-validate member match on next bake, flag mismatched poses inline.
- Delete pose/puppet/chain: Never crash; mark affected state/agent broken with inline fix, block Simulate, leave existing baked copies intact until re-baked.
- Rename anything: Store UUIDs only; resolve display names dynamically everywhere so renames never sever references.
- Undo: Register all setup/bake operators with UNDO and keep all config in Scene PropertyGroups (no Python module singletons).
- Save/reload: Persist all agent/docking/sim data in Scene PropertyGroups and tag baked copies with custom properties; no temp-path dependencies.
- Re-simulate: Delete only tagged objects in a dedicated PB_Simulation collection and their orphaned actions; never touch templates, cameras, or user keys.
- Keyframes already on puppet: Never bake onto templates; strip/ignore template F-curves on copies and warn if templates carry animation or Brownian jitter.
- Two agents on one puppet: Enforce 1-to-1 exclusivity like puppet_core.validate_members; disable Make Agent and name the existing agent.
- Pausing/scrubbing: Pure native keyframes (location, rotation_quaternion, obj.color) guarantee stateless pause, reverse scrub, and render parity.
- Frame rate change: Keep physical units distinct from frame count; mark bake stale on FPS change without silently mutating existing keyframes.


Q7. SMALLEST FIRST BUILD AND INDEPENDENT ACCEPTANCE TESTS

Build order:
1) Prerequisites: merge fix/subunits-eye-and-morph-linker; fix domain-puppet controller pose capture, Create Pose default ticking, and split-domain row naming.
2) Fast color pipeline: shared-material Object Info -> Color + slotted-action obj.color keyframing across all six styles.
3) Two clean menus (matching owner's split): Agents menu (puppet, states/colors, Docking-from-Structure, release timer, built-in occupancy) and Simulation menu (box, copy counts, frames, ns/frame, pre-roll option, Readiness Checklist, Simulate with auto-hide of templates/references).
4) Single-domain docking end-to-end (Barnase + Barstar 1BRS) with multi-bead exclusion and tight capture.
5) Phase 2: per-domain Pose-from-Structure for EF-Tu + EF-Ts.

Independent acceptance tests:
- Diffusion check: fit MSD = 6*D_t*t and rotational autocorrelation exp(-2*D_r*t) on 20 free copies against analytical Stokes-Einstein (<15% error) and zero mean drift.
- Steric check: measure minimum inter-bead distance from evaluated meshes across all frames (zero interpenetration past tolerance).
- Structural accuracy: compute external biotite Kabsch RMSD of bound copies against reference PDB (<1.5 A).
- Render pixel test: headless EEVEE + Cycles renders across all six styles on Blender 5.0-5.2; verify state RGB reaches pixels and 30-copy surface playback step stays <50 ms.
- Novice blind run: hand written steps to a non-Blender biologist; pass only if completed without verbal rescue.


Q8. WHAT MAKES THE OWNER SAY "THIS ISN'T WHAT I MEANT"

Watching two proteins a full protein-width apart and facing sideways suddenly get lassoed together by a 30 A / 90 deg Brownian bridge—after spending 12 steps across nine panels manually splitting domains, hiding six chains, unticking checkboxes, and clicking "Find a Run." That simultaneously violates both core requirements: pure Brownian motion with nothing driving it, and a simple UI anyone can follow.
