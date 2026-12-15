# Test coverage map

What the suite exercises, per subsystem, and the known gaps. Regenerate the
numbers by running `python tests/run_tests.py -q`.

### Agent-Based Protein Simulation (`feat/agent`, 2026-12-03)

`tests/unit/test_agent_sim_engine.py` (42 pure-Python/NumPy unit tests) covers
3D Brownian translation (`MSD = 6Dt`), rotational autocorrelation, non-uniform
boxes (`BOUNCE` & `WRAP`), adaptive substepping, Gillespie competing waits,
substep-invariant `CheckChance` contact hazards, automatic occupancy & nested-bind
guards, rigid-member quaternion-slerp arc sweeps, `AUTO`/`FRAMES`/`HOLD` settle
speed caps & worst-case RMSD, per-pair complex baselines, 2-fold dyad flips,
`React (Split)` live-transform continuity & `Swap` stoichiometry, and `Skip Idle
Wait` / `Estimate Wait`.

`tests/integration/test_agent_pose_prereqs.py` (32 tests) covers anchor-relative
multi-puppet pose capture/apply, stable `slot_id` resolution, dock tolerances,
nucleic/ligand `fit_partner_from_complex`, free nucleotides, and `undo_pre`
molecular signature resync.

`tests/integration/test_agent_sim.py` (7 comprehensive real-structure gates)
exercises:
- **M1 (ADK `4AKE`/`1AKE`)**: LID Cα RMSD `< 0.1 nm` against `1ake.pdb`, member
  articulation & mid-blend slerp, deterministic & handler-free playback parity,
  and oriented rectangular box containment.
- **M2 (EF-Tu/EF-Ts `1EFU`/`1EFC`)**: near-dock and `0.95×` worst-case settle
  with anchor-superposed partner Cα RMSD `< 0.1 nm`, rigid bound diffusion
  (`< 1e-3 nm` drift), near-miss/obstruction/occupancy guards, Cycles silhouette
  IoU `>= 0.95` across `cartoon`/`surface`/`spheres` (`POINTCLOUD`)/`ball_and_stick`
  + `Illustration`, fresh-Blender `.blend` reopen survival of `OBJECT`-linked
  material overrides, and exclusion of user-hidden ligands.
- **M3 (EcoRV + Duplex DNA `1RVA`/`1RVC`)**: 2-chain dimer + 4-fragment split
  duplex, complementary `DNA_P1`/`DNA_P2` partition, zero `SETTLE_BLOCKED` on
  `TS`, `< 0.05 nm` cleavage discontinuity across normal/flipped 2-fold/`HOLD`
  binds, bidirectional scrub visibility, and independent `P1`/`P2` diffusion.
- **Transactional Dock Edit, DP1 & DP2**: `Enter`/`Save`/`Cancel`/`New Pose`
  full state + pose/node rollback, `Preview Worst Case`, `Face to Face` (0
  clashes, `gap=0`, reversible twist), `Fit from Complex`, `Move: Whole Protein`
  selection redirect & EcoRV dimer lock, atomic rebake rollback, ownership-safe
  `Clear`, per-cast DP1 Outliner child collections & visibility toggles, and
  stale-signature invalidation.

`tests/roundtrip/` adds `agent_sim` and `ecorv_cleavage` builders plus full
`POINTCLOUD` / `pb_agent_sim` / `pb_dock_edit` persistence checks.
`tests/ui/run_agent_sim_scenarios.py` (`--scenario agent-sim`, 4 scenarios / 52
foreground steps) verifies empty/populated panel draw, canonical 4-editor
`Agent Brains` workspace, `Shift+A` Brain Add menu & backward-wire `Back To`
conversion, Dock Edit banner + `VIEW3D_HT_header` + GPU overlay + DP2 Whole
Protein steering, DP1 Outliner root counts & visibility eye, `Follow Agent`,
and `Next/Prev Event`.

Measured verification on `feat/agent`:
- **Blender 5.2.0 LTS**: **121 passed** (42 engine unit + 13 repo contracts +
  32 pose prereqs + 7 `test_agent_sim` + 9 `test_outliner` + 9 persistence
  contracts + 9 `test_saveload` incl. `agent_sim` & `ecorv_cleavage`) plus
  **52/52 foreground UI steps passed** (`--scenario agent-sim`).
- **Blender 5.1.0**: **112 passed** (exit 0 across contracts, engine, prereqs,
  `test_agent_sim`, persistence, and `agent_sim`/`ecorv_cleavage` roundtrips).
- **Blender 5.0.0**: **112 passed** (exit 0 across the same 112-test gate).

### Deposited assemblies and conformation timing (2026-09-25)

`test_feedback_regressions.py` covers all six deposited 1STM assemblies, their
chain membership, full/partial realization with per-chain pivots, maximum copy
delay, metadata save/reopen, and unsplit protein geometry. Morphset cases cover
moved/scaled/duplicated/deleted keys, repeated states with distinct visibility,
legacy timing recovery, save/reopen, unrelated transform keys, and sequential
or seeded random cycling with existing-key handling.

The final Blender 5.2 combined assembly/Morphset run passed **160 tests**;
the related symmetry dialog/builder/realization/cutaway/bend run passed **84**.
The focused Blender 5.1 regressions passed as well.

The foreground `--scenario assembly-conformations` passed **48 UI steps on each
of Blender 5.1 and 5.2**, including real menu selection, Apply/confirm/reopen,
Cancel restoration, assembly sliders, cycling, and undo/redo. The Blender 5.0
dependency preflight is currently blocked by existing DLL import failures.
After updating the installed 5.2 copies, the same **48 steps passed in a fresh
normal 5.2 profile**, with the installed module path verified and preferences
unchanged.
See the [change notes](../docs/change-notes/assembly-and-conformation-timing.md).

`test_assembly_switch.py` adds eight cases for generated-to-deposited switching
with visible cartoon/surface/ball-and-stick geometry and two similarly named
imports. It checks that switching, clearing, and updating one assembly leave
the other's geometry intact, including older builds without owner properties.
The related Blender 5.2 regression run passed **102 tests**.
The expanded **51-step UI scenario passed against both the source and the normal
installed Blender 5.2 add-on**.

### B-factor ribbon stability and intensity (2026-09-23)

`test_thermal_motion.py` covers cartoon geometry across 48 frames, all four
4HHB chains at 0.2x/5x, preservation of a real backbone gap, measured atom
displacements at 0x/0.25x/1x/2x, toggles/style changes/domain splits, Morphset
output updates without replacing animation, and migration of already-enabled
motion. The original 1UBQ regression failed before the fix: its cartoon varied
from 3,140 to 3,396 faces as it jiggled. The thermal Morphset roundtrip uses a
non-default intensity. `--scenario thermal-motion` exercises a real checkbox
click and typed slider values, playback, style switches, dialog reopening,
the lighting label and saving the scene. Nucleic-only imports also keep working
when there is no peptide backbone to stabilize.

Final validation: **803 passed, 7 existing skips, 1 existing xfail** in the full
Windows Blender 5.2 suite; **8 thermal cases passed** on 5.0, 5.1 and 5.2;
**28 installed UI steps passed** on both 5.1 and 5.2, plus four fresh-process
checks of current and previous-release saved scenes. See the
[thermal-motion change notes](../docs/change-notes/thermal-motion.md) for
environment details.

Latest illustration validation: **777 passed, 7 skipped, 2 network tests
deselected, 1 existing xfailed** in the full offline Blender 5.2 suite, exit 0,
with no native crash diagnostics. Blender 5.1 passed **39** focused lighting,
silhouette, and save/reopen cases. Blender 5.0 passed all **29** initial lighting
cases and the final expanded **19-case** silhouette matrix. Normal installed
Blender 5.1 and 5.2 profiles each passed **102 UI scenarios** plus **8** focused
settled-surface lighting steps. See the [illustration change notes](../docs/change-notes/chimerax-illustration.md).

The single xfail is the existing modal pose dialog that cannot be driven
headless (see below).

## Lanes

| lane | dir | what it proves |
|------|-----|----------------|
| unit | `tests/unit/` | pure logic (chain maths, DNA sequence, base geometry, catenary physics) with no scene |
| integration | `tests/integration/` | every registered subsystem operator, driven headless against a real scene |
| roundtrip | `tests/roundtrip/` | save → reopen (fresh Blender) → **whole scene** identical, plus contracts that keep it exhaustive |
| smoke | `tests/test_harness_smoke.py` | the harness itself (register, reset isolation, import) |
| live | `tests/live/` | a real, open, windowed Blender observed through its 3D viewport, over the BlenderMCP socket |

## Save/load lane (`tests/roundtrip/`)

Save/load is the hardest thing to get useful bug reports about - a tester who
reopens a file and finds their work subtly wrong usually cannot say what
changed. The lane is therefore built to answer three questions on its own:
*did anything change*, *exactly which field*, and *is the check still complete*.

### How it works

| file | role |
|------|------|
| `_snapshot.py` | whole-scene serializer, driven by walking RNA rather than by a list of fields |
| `_diff.py` | path-precise structural diff (`scene.molecule_list_items[4hhb].chain_custom_names: '…' -> ''`) |
| `_builders.py` | one builder per subsystem, each asserting it really created the state |
| `_verify.py` | subprocess that reopens the .blend and runs the **real** file-load lifecycle |
| `test_saveload.py` | the cases: 20 builders x round trip, 3 x second generation, 2 x render |
| `test_persistence_contract.py` | the contracts that keep all of the above exhaustive |

**The comparison is whole-scene and generic.** Every property of every
PropertyGroup, every object transform, custom property, modifier input,
geometry-node link, F-curve keyframe *value*, material node value, mesh/curve/
lattice digest and the runtime molecule registry. Because the serializer walks
`bl_rna.properties` instead of naming fields, a property added to the add-on
next year is covered the day it is added.

**It runs the load path, not the undo path.** The .blend must be opened before
the add-on registers (`wm.open_mainfile` after registration raises
EXCEPTION_STACK_OVERFLOW on 5.0/5.1 and hangs indefinitely on 5.2 - measured,
killed after 9 minutes), so `load_post` never fires on its own. `_verify.py`
runs the whole handler chain by hand and then pumps the deferred bodies those
handlers schedule (`registry_reconstruct`, `linker_rebuild`,
`force_field_reapply`), because `bpy.app.timers` never ticks in `--background`.
The previous implementation instead called `sync_molecule_list_after_undo`,
which is registered on `undo_post`/`redo_post` and *only* there - so the lane
reported on file loading while exercising undo. `create_workspace_on_load` is
the one handler still skipped; it builds UI, terminates only under a real event
loop, and is covered by the foreground-ui lane.

**Nothing is waived silently.** Reviewed tolerances live in
`test_saveload.IGNORED`, snapshot exclusions in `_snapshot.EXCLUSIONS`, skipped
handlers in `_verify.SKIPPED_HANDLERS` - each keyed to a written reason, each
capped in size, all asserted by the contract tests.

### What keeps it exhaustive

`test_persistence_contract.py` fails the build when the lane stops being
complete, rather than when save/load breaks:

- every `bpy.types.Scene` / `bpy.types.Object` property the add-on registers is
  snapshotted or excluded with a reason (parsed from the add-on's own source);
- no covered name refers to a property that no longer exists;
- the RNA walk demonstrably reaches every field of every live PropertyGroup;
- every `bpy.app.timers` body is pumped by the verifier or declared
  not-load-related;
- every package that persists state has a builder that creates some;
- the verifier does not regress to driving the undo path, and importing it does
  not run it.

### Falsifiability

Two checks stop the lane from being decorative:

- `test_the_comparison_detects_a_planted_change` plants six changes (a reset
  scalar, a dropped collection, a moved object, an emptied registry, a rewired
  geometry-node link, a renamed collection member) and requires each to be
  reported, with its path in the message.
- Verified by sabotage: reintroducing the historical
  `_mirror_domains_to_property_group` bug (domains never reaching the .blend)
  turns 5 of the 7 selected cases red, including both second-generation cases.
  Builders assert their own state before the save, so a builder that silently
  fails cannot round-trip an empty scene and report a pass.

### Cases

18 builders: `empty`, `single_protein`, `multi_chain`, `domains`,
`chain_rename`, `chain_copy`, `pivots`, `keyframes`, `poses`, `pose_library`,
`puppets`, `linkers`, `dna`, `membrane`, `force_fields`, `brownian`,
`visual_style`, `kitchen_sink`. Three of them also run a **second generation**
(save → reopen → save → reopen, compared against the original expectation),
which is the only shape that catches the original data-loss bug's real
mechanism: the reload degraded state and the *next save* persisted it. Two run
a **Cycles render after reload**, because state assertions cannot see a node
tree that reloaded subtly rewired.

Whole lane: 34 tests, ~2m30s on Blender 5.2.

### Known gaps

- No corpus of `.blend` files written by *previous releases*, so the migration
  paths (`GN_TREE_VERSION` membrane rebuild, the bend-curve `hide_render`
  backfill) are exercised only against files this version wrote.
- No cross-version round trip (save on 5.0, open on 5.2).
- The deferred load passes are invoked directly rather than by a real timer
  tick; only the live lane can observe them firing on their own.

## Live lane (`tests/live/`)

The only lane that runs *outside* Blender: system Python attaches to a Blender
the developer already has open and drives it over the BlenderMCP socket. Run it
with `python tests/run_live_tests.py`; it skips when nothing is listening, and
`PB_LIVE_REQUIRED=1` turns that skip into a failure. Full guide in
[live/README.md](live/README.md).

It exists for the three things `--background` structurally cannot do:

- **See the viewport.** Captures are OpenGL renders of the actual 3D view in the
  user's shading mode, not a Cycles render through a camera the test invented.
- **See color.** Every pixel assertion elsewhere in the suite reduces a render
  to an alpha mask (`px[:, 3] > 0.01`) and discards RGB, so a domain drawn in the
  wrong color, or every domain drawn identically, is invisible to it.
- **Exercise the deployed add-on** in a normal Blender profile, which is the
  configuration CLAUDE.md requires a change to be proven in.

| module | what it observes |
|--------|------------------|
| `test_live_harness.py` | the lane itself: connection, remote tracebacks, scene isolation, and the calibration that an *empty* scene captures zero covered pixels |
| `test_live_proteins.py` | import across all four fixtures, one domain per chain (ground truth parsed from the PDB text), duplicate, hide/restore, centre, delete chain, delete, all six styles distinct and reversible |
| `test_live_domains.py` | split / merge / copy / rename / restyle / reparent / reset-transform / delete, each checked against the render as well as the state |
| `test_live_pivots.py` | the invariant with real bug history: setting a pivot must not change what is rendered, while rotation about it must |
| `test_live_visual_color.py` | the color lane: `visual_setup_color` reaching the render, selection scoping, several colors coexisting, per-style distinctness |
| `test_live_assembly_ui.py` | native layouts expose one Create New Assembly workflow and child pencil for deposited, cyclic, and helical assemblies; Apply/Cancel/OK, evaluated copy counts, shared child controls with helical-only bend options, and deletion undo/redo in normal installed profiles |
| `test_live_lighting.py` | Set Up Lighting beside the keyframe tools, actual preset popup, cancellation, OK, viewport scene-light preview, repeated application and undo/redo in installed Blender profiles |
| `test_live_outliner_palette.py` | actual PB Outliner screenshot pixels show RGBY bands on both protein and chain rows and compare their width and height with the solid domain swatches; real mouse clicks on either half open the shared-color wheel and recolor every domain, with undo/redo restoring mixed/solid indicators |
| `test_live_dna.py` | DNA/RNA build, both windings, all five styles, sequence ops, per-base colors, bend rig |
| `test_live_membrane.py` | all shapes and render styles, resize, density/thickness, holes, deform reset, delete, colors, force fields |
| `test_live_puppets_poses.py` | puppet structure and membership, pose round trips that must re-converge on screen |
| `test_live_animation.py` | keyframes and real F-curves, frame scrubbing that must visibly change the viewport, Brownian bake/reproducibility |
| `test_live_linkers.py` | linker geometry, styles, behaviours, visibility, cascade deletes, and that a linker renders at all |
| `test_live_outliner_ui.py` | outliner hierarchy and selection, visibility reaching the renderer, and all nine panels registered with `poll()` accepting a real window |

Caveat: DNA, membranes, linkers and puppet controllers are never rendered
anywhere in the headless suite, so their appearance was entirely unasserted
before this lane.

### What the lane found on its first run

119 passed, 34 failed. The failures were not 34 independent defects; they
clustered into a few causes. Fixed since, each guarded by the test that caught
it:

- **Membranes rendered nothing, then rendered wrongly (20 failures).** Three
  separate Blender-5.2 defects, written up below.
- **`molecule.toggle_domain_expanded` hard-crashed Blender** with
  `EXCEPTION_STACK_OVERFLOW`. A clamp callback wrote a value the property's own
  `min=1` forbade, so it re-fired forever. Expanding a domain row in the
  outliner took the whole application down.

Still open, with red tests in the tree:

- **Domain visual updates do not reach the render.**
  `molecule.update_domain_color` and `molecule.update_domain_style` both leave
  the image byte-identical while updating their model state. The molecule-level
  equivalents (`scene.visual_setup_color`, `scene.molecule_style`) work, which
  is what makes the domain-level pair look like one shared defect.
- **Membrane holes and force fields** (`test_a_hole_removes_covered_geometry`,
  `test_a_bigger_hole_removes_more_lipids`,
  `test_a_protein_force_field_parts_the_lipids_around_it`). These paths write GN
  inputs that never once succeeded on 5.2 before the `gn_compat` fix, so they
  have effectively never run on this Blender version. Untriaged.
- **Brownian bake and frame scrubbing, two pivot snap operators, puppet and pose
  round trips, the "Multiple" style sentinel, delete-domain coverage.**
  Untriaged; several assert the same "a change must reach the render" shape as
  the confirmed defects above and may share a cause.

#### Membrane: three separate defects, all fixed

Membranes rendered nothing on Blender 5.2 while working on 5.1, and once they
rendered they were not bilayers. Three distinct causes, all found by looking at
the viewport rather than at state.

**1. No lipids at all.** Blender 5.2 removed IDProperty support from
`NodesModifier`, so `mod["Socket_2"] = value` raises `TypeError`. Both membrane
call sites wrapped that write in a bare `except: pass`, so every modifier input
write failed silently: `Lipid Collection` never bound, Collection Info fed
Instance on Points an empty collection, and the build reported success while
producing no bilayer. 5.1 and earlier still accept the IDProperty form, which is
exactly why the bug was version-specific. Fixed by `utils/gn_compat.py`
(originally under `membrane_builder/`; promoted to `utils/` so `core` can share
it - see the pivot regression below),
which writes through `mod.properties.inputs[id]["value"]` on 5.2, falls back to
`mod[id]` for 4.2-5.1, and **raises rather than swallowing** - silent failure is
what let this ship.

#### Pivots: the same version split, the other way round (fixed)

Every pivot / domain-geometry / protein-centering / rendering test that touched
a pivot failed on Blender 5.0 and 5.1 (16 tests) while passing on 5.2 - the
mirror of the membrane bug. `core/domain_space.py` read and wrote the `Pivot`
modifier input through `mod.properties.inputs[...]` **only** (the 5.2 API), which
does not exist on 5.0/5.1, so `set_pivot_local` returned False, the snap-pivot
operators cancelled, and pivots stayed at the origin. Fixed by routing both the
read and the write through the shared `gn_compat` helpers (relocated
`membrane_builder/gn_compat.py` -> `utils/gn_compat.py`, since `core` must not
depend on a feature package). Verified: the 16 failures go green on 5.0 and 5.1
and 5.2 stays green. These tests are the regression guard - they were red on
5.0/5.1 before the fix.

Note the trap inside the trap: `mod.properties.inputs[id]` is an
`IDPropertyGroup` for *every* socket type, datablock sockets included. Assigning
a Collection onto the mapping instead of into `["value"]` reads back convincingly
as the collection and then hangs the process on the next depsgraph evaluation.

**2. Every lipid mis-oriented.** `Capture Attribute` gained a `Selection` socket
at index 1 in 5.2, and the normal capture was addressed positionally. The surface
Normal was therefore written into `Selection` and `Selection` was read back as
the normal - a boolean, which Blender broadcasts into a vector as `(1, 1, 1)`.
Every lipid aligned to that diagonal at exactly `arccos(1/sqrt(3))` = 54.7356
degrees with zero variance, and the half-thickness offset scaled along the same
diagonal, shearing the leaflets sideways and opening a void. Fixed by addressing
the socket by the name the code itself assigns (`captured_normal`);
`GN_TREE_VERSION` bumped to 32 so saved membranes rebuild.

This is the third positional-socket-index bug in this file (Random Value, the
modifier interface, now Capture Attribute). **Address geometry-node sockets by
name or identity, never by index.**

**3. A visible seam down the midplane.** The thickness slider was redefined from
origin-to-origin to outer-to-outer and defaulted to 5.0 nm, but the SURFACE lipid
mesh runs ~0.80 nm above its origin and only 1.25-1.65 nm below, so two leaflets
cannot span 5.0 nm with their tails still touching. Measured across the range:
4.8 nm leaves a 0.08 nm gap (solid hydrophobic core), 5.0 nm opens it to 0.28 nm
and reads as a seam. Default changed to 4.8, which also reproduces the 1.6 nm
half-offset the builder used before the redefinition.

Guarded by `test_live_membrane.py`: lipids perpendicular to the plane (naming the
54.7 degree signature), leaflets opposing each other, leaflets stacked rather than
laterally sheared, thickness matching the slider with the midplane closed, and
color reaching rendered pixels. Gap assertions use the **median** tail tip, not
the extreme - the variants differ in length, so a global min/max reported 0.06 nm
on a membrane whose typical gap was 0.28 nm.

- **Remaining failures are untriaged** (Brownian bake and frame scrubbing,
  two pivot snap operators, puppet controller and pose round trips, the
  "Multiple" style sentinel, delete-domain coverage). Several assert the same
  "a change must reach the render" shape as the confirmed bugs above, so they
  may share a cause; others may be first-run calibration. Only the protein and
  domain modules have been calibrated against a real run.

## Unit lane

| module | targets |
|--------|---------|
| `test_chain_utils.py` | `get_chain_mapping_from_string`, `chain_mapping_to_string`, serialize/deserialize chain mappings + residue ranges — incl. the gapped-chain (A,B,D) index-vs-letter gotcha |
| `test_dna_sequence.py` | `get_complement` (DNA/RNA), `validate_sequence`, `calculate_helix_info`, `make_wound_mask`, `_cumulative_twist`, `build_nucleic_acid` |
| `test_canonical_geometry.py` | `build_canonical_template`, `get_canonical_templates`, purine/pyrimidine ring builders (atom counts, finite coords) |
| `test_linker_geometry.py` | `compute_catenary_points`, `compute_zero_g_points`, `_arc_length`, `compute_random_coil_points`, `_solve_catenary_parameter`, `apply_rigid_binding_zones` |
| `test_bend_rig.py` | the shared bend rig's geometry (`core/bend_rig.py`, behind both the DNA strand bender and the helical filament bend): sampling a path by *arc length* rather than by chord (checked on a right angle whose legs are summed in the test), carrying straight on past the end of a curve, a frame whose normal stays square to the tangent and - the load-bearing one - does not flip at an inflection the way a Frenet normal does; the straight path a rig starts as, at the origin it is given; and arc-length resampling keeping the ends, the length, even handle spacing and - on a curve shaped the way production shapes one, straight then hook-dragged - *the path* (every sample within 0.5% of the length) *and its opening tangent* (within 0.01 degrees), plus no-opping at the same count and clamping to a usable number; a curved path read as leaving exactly along its first handle and arriving along its last (a chord of the flattened copy is 0.8 degrees off, which turns a whole filament about its start) |

## Integration lane (subsystem → operators covered)

| module | operators / behaviour |
|--------|-----------------------|
| `test_proteins.py` | `molecule.import_protein` (network) / offline import, `change_style` across all styles, duplicate, toggle_visibility, center_protein, delete, delete_chain, auto-domain count, critical-attribute import abort + non-critical degrade |
| `test_domains.py` | `create_domain`, `update_domain_name`, `rename_domain`, `update_domain_color/style`, `copy_domain`, `split_domain` (both idnames), `merge_domains`, set/update parent, `reset_domain_transform`, `snap_pivot_to_residue`, `toggle_domain_expanded` |
| `test_poses.py` | `molecule.create_pose/apply_pose/update_pose/rename_pose/delete_pose/apply_pose_and_keyframe`; pose-library `apply_pose/delete_pose` |
| `test_pose_colors.py` | Named per-member colors, Key Color and Create/Edit Keyframe, timed interruptions, Brain references, independent copies, original shading and Cycles pixels for meshes, point clouds and ligands. The agent simulation, foreground UI and fresh-process save/load suites also exercise this workflow. |
| `test_pose_thumbnails.py` | pose-library `create_pose/capture_pose/delete_pose` thumbnails and `core.pose_thumbnail.render_pose_thumbnail_rgba`: isolation, framing, member visibility, viewport-visibility rules, ligands and linkers, zero scene side effects, copy-on-write images |
| `test_keyframes.py` | `molecule.keyframe_protein/select_keyframe/edit_keyframe/delete_keyframe`, `jump_to_keyframe` — asserts real F-curves (4.x/5.x shim) |
| `test_animation.py` | keyframe-selection filter (`get_keyframe_targets`/`get_filtered_keyframe_targets`), `keyframe_select_all/none_puppets` |
| `test_puppets.py` | `create_puppet`, `edit_puppet` (RENAME + EDIT membership change), `delete_puppet`, controller parenting + move, exclusive membership, un-parent on delete |
| `test_linkers.py` | `add_linker`, `update_linker`, `toggle_linker_visibility`, `edit_linker`, `remove_linker`, cascade-delete on puppet/chain/protein removal |
| `test_dna.py` | `build_dna` (ds/ss/RNA, all styles), `randomize_sequence`, `swap_to_complement`, `update_dna_colors/style`, bend `add/set_resolution/toggle/remove` |
| `test_pivot.py` | `set_pivot_first/last/center` (distinct, sensible origins); a full-chain domain's default pivot is its centre of mass; First/Center/Last move the origin and land on the selected chain's N-term/centroid/C-term |
| `test_rendering.py` | that an imported molecule actually draws: the geometry path from Group Input to Group Output survives import, pivot changes and style swaps (style-independent), plus a real Cycles render asserting non-zero pixel coverage |
| `test_lighting.py` | evaluated 5IM3 assembly/point-cloud bounds, DNA and membrane fitting, scale-correct light power, hidden geometry, camera alignment, preservation/restoration of existing lighting, and rendered RGB/shape checks for all three presets; the lighting roundtrip also preserves light settings, world nodes and original-light references |
| `test_conformations.py` | sequence-guided chain matching, independent 1AKE/4AKE superposition, rigid-transform/pivot invariance, insertion codes, gaps and substitutions, minimum stable-core size, animated geometry and rendered cartoon/surface endpoints/midpoint and recoloring, timing/style controls, visibility ownership and deletion; cartoon/surface conformational roundtrips preserve representation, atom identity, shape coordinates and their F-curves |
| `test_domain_geometry_invariants.py` | invariants spanning the domain mesh-sharing refactor: setting a pivot never moves what is rendered (pixel render) and never writes to mesh data, First/Center/Last land on PDB-derived residues (biotite ground truth), the pivot input matches the raw first-residue coordinate, domains rotate about a fixed origin, rendered coverage stays in-band, and the mesh-sharing assertion. Ground truth is kept independent of the pivot code under test |
| `test_brownian.py` | `brownian_settings/rebuild/disable/clear_all` (metadata + jitter F-curve keys) |
| `test_membrane.py` | `build_membrane` (all shapes, a second build beside a first, a cancelled draft, width edited through the dialog), `resize_membrane`, hole `add/select/remove`, `reset_deform`, `delete_membrane`, per-protein force field (through the protein's edit dialog) |
| `test_membrane_holes.py` | where a hole opens and how big it is on flat, sphere and hemisphere, lipids kept in the bilayer, Stick to Membrane (drag, deform, keyframes, scrubbing, new shape), the hole's outliner row, `edit_membrane_hole`, holes deleted or duplicated in the viewport, Create Keyframe |
| `test_membrane_many_holes.py` | several holes in one membrane, measured against the sphere each stands for: every patch bare whatever the others are (apart, touching, merged, nested, eight in a grid, crowded on a vesicle), a hole that reaches nothing, lies inside another or is a copy of one changing nothing, the same for a protein's force field beside a hole, no order dependence, a hole in one leaflet or far off leaving the rest alone, lipids spread out instead of heaped on the rim or wrung into a thread, no hole bigger than its controller, no lipid in sight thrown as holes grow, merge, slide, pass or circle each other, come over an edge or close in on an island (and none of them standing in a hole meanwhile), how few may be out of sight, the open edge of a sheet and a bowl, sloping, turned and folded sheets |
| `test_outliner.py` | `outliner_select` (including that it reaches the viewport when there is no UI area to redraw), `toggle_expand`, `toggle_visibility`, `outliner_item_info`, the protein row's force-field toggle, and chain rows listing their domains in residue order rather than creation order |
| `test_visual_edit_dialogs.py` | the per-item Visual Set-up dialogs and Edit Pivot mode: color and style reaching every object a protein owns, a call that sets one field leaving the others alone, rename+recolor in one pass, a protein's pivot being one shared point that lands on PDB-derived termini, `item_id` not leaking into the selection, and the Edit Pivot session: the helper starting on the current pivot, the second click applying where it was left without moving the atoms, a protein sharing one hand-placed pivot, a preset abandoning an open session, a second row committing the first, a deleted helper ending the session, and the mode owning the viewport while it is open - the helper the only selectable object, a user's own selection lock left alone, and nothing selected in the viewport or ticked in the outliner once it closes; and what a dialog opens *showing*: the seed read across every object that draws the item (never the molecule object, whose untouched carbon grey is on no screen), grey plus a flag when the parts disagree on color, "Multiple" when they disagree on style, and the real value once they agree |
| `test_panels.py` | all 8 Panels + 2 UILists registered; `poll()` safety |
| `test_delete_last_chain_deletes_protein.py` | deleting the last chain/domain of a protein deletes the protein itself, cascading to its puppets, poses and linkers; it does not fire while any chain or sibling domain survives |
| `test_biological_assembly.py` | BIOMT/mmCIF assembly parsing: both parsers returning the one documented dict contract, PDB transforms matching the fixture's own `REMARK 350` text, a non-identity rotation surviving with its orientation intact, building the assembly end to end from either format, and mmCIF being the download default |
| `test_symmetry_realize_cutaway.py` | realizing copies into real objects (one per extra copy per source, independently selectable, sharing their atom data, landing exactly where their instances were, and the instanced assembly cleared so nothing is drawn twice) with any number realized - fourteen copies through the operator exactly as the dialog's button calls it - and a warning above ChimeraX's twelve (`realize_warning` at 12 and 13, and `assembly.copy_count`, which the dialog's red note reads, against the drawn copies); and the cutaway (copies in front of the plane removed, the offset moving the plane, the original cut like any other copy, a degenerate normal keeping everything) |
| `test_symmetry_axes.py` | recovering an assembly's symmetry axes from its operators and drawing them: a Cn having one axis whose fold comes from the *smallest* rotation, a Dn having one n-fold plus n perpendicular two-folds (group theory, computed in the test), a tilted axis recovered as asked for, a deposited assembly's three-fold, axis objects being renderable meshes rather than empties and pointing the right way (checked by transforming their own local Z, not by reading back the quaternion set), rebuilds replacing rather than accumulating, and deletion of the protein taking its axes with it |
| `test_symmetry_bend.py` | bending a generated helical filament by re-placing its subunits (`core/symmetry_bend.py`): a straight bend reproducing the analytic helix written out in the test, subunits landing at *arc length* along the path (with a count chosen so an even-fractions implementation parts company from an arc-length one), a filament longer than its curve carrying straight on rather than piling up, each subunit standing up on the local tangent, the twist still accumulating, and every operator being a rigid motion (`R R^T = I`, `det = +1`) - the invariant that separates moving a subunit from deforming one. Then the rig through its operators: the curve spanning the filament, adding a bend moving nothing until a node is dragged, a drag re-placing the copies live *with no build call in between* (measured on the depsgraph), the middle of the filament following the middle handle while the anchored original stays put, removal restoring the straight filament exactly and taking its objects with it, the node count changing without losing the bend (departure within 2%), and Realize landing each copy on the instance it replaced |
| `test_symmetry_dialog.py` | shared assembly dialog: generated symmetry and deposited BMT create children of their protein/chain/domain source; evaluated copy counts; every setting shown live as it is written (count, length, strands, kind, order, source and deposited assembly), nothing built on opening, on rewriting a value it already has, with no dialog open or after OK/Cancel, a change re-placing the copies in place (the same objects, a keyed assemble factor kept), OK keeping what is shown without building it again, Cancel restoring the previous state, including previews on multiple proteins; edit settings persist with the build; no trimming (no Range/Contact controls, nothing recorded, and a record from before rebuilding whole); deposited picker excludes identity-only assemblies |
| `test_symmetry_builder.py` | generative symmetry (Cn, Dn, helical): the operators themselves against trigonometry done in the test, an off-origin centre staying fixed, a tilted axis staying invariant, copies placed on a real ring at `2r sin(pi/n)`, a filament climbing by exactly its rise along whichever axis was asked for, generated copies inheriting the assemble/disassemble factor, either kind of build replacing the other, and the cubic groups being refused rather than guessed |
| `test_symmetry_lattice.py` | a filament of more than one strand (`symmetry_builder.lattice_sites`, the lattice a microtubule needs and a single rise/twist cannot give): every subunit of a 13-strand tube against trigonometry done in the test, the strands closing into a regular 13-gon, the stagger leaving a seam a dimer and a half high, actin described as two strands landing exactly where actin described as one helix does, one strand still being the plain helix, and every operator being a rigid motion. Then the lattice on a bent path: the path sized to the staggered strands as well as the rise, a straight path reproducing the straight lattice, each strand turning a right-angle corner at its *own* distance along the polyline (read off by hand), the first subunit staying the identity, and a stagger that runs against the rise not piling its strands on the start of the curve |
| `test_filament_presets.py` | the named filaments (`core/filament_presets.py`: actin, microtubule), each a shipped subunit plus its lattice, checked against the deposit the subunit was cut from: the preset is built in Blender, the drawn C-alpha atoms are read back from the evaluated scene by `res_id`, and some pair of copies must stand to one another as the subunit stands to each *neighbouring* chain in PDB 8A2T / 7SJ7 (sixty-four inter-atom distances per neighbour, from `tests/data/filaments`, so position and orientation are both pinned and no scene frame is assumed). Confirmed to fail by 9-12 A with a wrong twist or a right-handed tube. Also the numbers against the literature rather than themselves (actin 27.5 A / -166.7 degrees; thirteen strands closing left-handed and climbing a dimer and a half per turn), the tube being round and about 11 nm in radius measured on the copies, and length counted along one strand |
| `test_filament_builder.py` | the road from a button to a filament: the Assembly dialog's Strands / Stagger / Strand Twist building a microtubule that stands as PDB 7SJ7 does (numbers typed from the literature, not read from the preset), the outliner naming a tube as one, a build recorded before strands existed reopening and bending as *one* strand whatever the scene's controls now say, Length (nm) and Subunits being one number (a micron at 81.5 A is 123), a bend keeping all 39 dimers of a tube exactly where they were, the bend path being as long as the staggered tube and running down its *middle* (found from the drawn 13-gon, not in the wall where the pivot is), the Cytoskeleton builder (`molecule.build_filament`) making actin and a microtubule of the length asked for, twice over, as an assembly the Edit dialog reopens and lengthens, starting straight (its drawn path a straight line), drawn with the Surface style on every object, and offering no starting shapes; a filament bent by dragging a node lying *along its drawn path* (each subunit's centre the 15.6 A from Blender's own evaluation of the hooked curve that the PDB text puts it from the axis), bent, unstrained, and - when its length is later changed - on a path scaled with it, unless the path is keyframed; and Edit Assembly's Nodes field giving the path of a dragged actin filament and of a dragged microtubule that many hooked control nodes the moment it changes (subunits within 5 A of where they were), clamped to what a path can have, refused on a keyframed path, and remembered for the next bend added |
| `test_filament_animation.py` | keyframing a helical filament (`core/filament_animation.py`) through Create Keyframe's row for it, named as the PB Outliner names its protein and absent for a ring: a keyed length playing back as growth (10 subunits at frame 1, 40 at 41, 25 counted on the depsgraph at 21, with Edit Assembly's record following), a keyed twist measured between neighbouring drawn subunits round the straight path (-166.7, -150, and their mean half way), a microtubule keeping its 13 strands and its deposited neighbour geometry while it grows, keying a frame other than the one on screen, Delete Keyframe taking the numbers' keys, the Keyframes list showing the frames, a keyed bend half way out half way through, a keyed position moving every subunit, keys on the filament alone leaving the Nodes field free; and two animation renders (Cycles, the viewport left at frame 1) drawing two subunits then twenty, and a straight then bent filament - each red with the frame handler disabled or reading the bend outside the render's depsgraph |
| `test_filament_subunits.py` | what a filament's subunits are called: a microtubule's chains named Alpha Tubulin and Beta Tubulin by which chain is which in the shipped PDB text (read off the start of each sequence, MRECISIHVGQA against MREIVHIQAGQC), not by the preset that names them; an actin filament's chain named Actin; realized copies named `actin_n` and `tubulin_dimer_n`, numbered 1 up, still counting on a second filament, and keeping their chain names |
| `test_filament_ends.py` | shrinking a filament by whole subunits from its plus end, its minus end or both (`symmetry_builder.kept_sites`): which end is which judged from the structure (actin's D-loop points to the pointed end; beta tubulin sits on the plus side of alpha), the subunits left standing exactly where they stood (matched copy by copy on the depsgraph), both ends meeting in the middle, none left, the dialog's end names, a shrink surviving a bend drag and a rebuild, keyed shrink playing back, and Realize making only what is left |
| `test_filament_colors.py` | coloring single subunits (`core/subunit_colors.py`), read off what the evaluated scene draws: the fourth actin from the pointed end (found from the D-loop, not from the lattice numbering) painted alone, one monomer of a tubulin dimer, strength mixing the subunit's own color, clearing, the color staying on its subunit while the filament shrinks, grows or loses and regains it, an old build gaining the tint stage, keyed color and strength playing back, clearing taking its keys and renumbering the keys of the rest, an animation render and a still render (green under a sun) drawing the color, the list's labels and Select All, a ray from outside picking the subunit it is aimed at, the picker's highlight drawn over the list's and leaving it when the picker finishes, a highlight not passing to a new filament built under a deleted one's name, a file saved with a row pointed at keeping that subunit's own color (checked in a `save_pre` handler that runs after the add-on's; red with the add-on's save handlers removed), and Realize Copies leaving the protein that stands where the painted subunit stood drawn in its color (red with the realize step not painting) |
| `test_assembly_build.py` | building *and animating* a deposited assembly inside ProteinBlender: which assemblies a structure offers, identity-only ones being withheld, assembly controls opening only through a clicked child, for both assembly sources, and targeting that child even after another protein is imported, one instance placed per `REMARK 350` operator *on the domain objects* (measured from the depsgraph and from rendered pixels, not the node graph), clear restoring the asymmetric unit exactly, rebuilds not stacking, the build/clear/keyframe operators, and the assemble/disassemble animation: factor 0 returning every copy exactly onto the asymmetric unit, factor 1 reproducing the deposited placement, intermediate factors matching the file's own operator rotated part-way about its own axis, per-copy monotonic travel, stagger putting copies at different stages mid-animation, the factor surviving as keyframes, coexistence with Brownian jitter on a puppet over the same protein, and deleting the protein taking its assembly datablocks with it. Also the asymmetric unit as a first-class picker entry: leading the list without displacing any real assembly, being what an untouched picker opens on, taking a deposited assembly *or* a generated symmetry back off (measured on the depsgraph, not the tag), being harmless when asked for twice, and the picker following what is actually built |
| `test_split_domain_regression.py` | crash regression: split a domain after duplicate+delete (see below) |
| `test_domain_splitter.py` | the Domain Splitter dialog and the `core.domain_layout` reconcile engine: even-split arithmetic, layout validation/coverage gaps, boundary re-tiling, the grid's line numbering (edge lines counted like any other line, and the header's count agreeing with them), the ghost-everything preview's ghost/solid/restore cycle, per-domain colors (live preview and commit, via the dialog rows or `layout_json`'s `color` field), and the identity-preservation invariants a layout edit must hold (see below) |
| `test_copy_chain.py` | `molecule.copy_chain` from the outliner's chain row: a split chain copying every one of its domains (residue coverage against the PDB text, and a Cycles render proving the copy puts as much protein on screen as the chain it copied), the copy appearing as one expandable chain row rather than leaking into its source chain, an unsplit chain still copying as a single domain, copying a copy, and the copy's Delete removing all of it and nothing else |
| `test_numeric_chain_ids.py` | a structure whose author chain ids are digits (1CD3: chains 1, 2, 3, 4, B, F, G), where a chain's index and another chain's id share a namespace: chains importing unsplit, each outliner row resolving to exactly its own chain's single domain and object, and a chain-level delete taking one chain (see below) |
| `test_outliner_colors.py` | the PB Outliner's row color swatches: seeding from what each item renders with (node graph as ground truth), actual-color palettes for mixed proteins/chains with up to four visible bands, domain-count/overflow tooltips, rebuilding and returning to a solid swatch (including true grey), preview cleanup, and a pick on a protein/chain/domain row recoloring exactly what that row covers |

## Behaviour regressions (guard against reintroduction)

- **Docking reload** removes only its own callbacks. The membrane force fields' file-load callback survives even though it has the same name.
- **Random waits** sample every whole-frame delay between the limits uniformly per copy and visit. Engine, Brain and reopen tests cover both endpoints, repeatable seeds, range edits, racing timers with ties, and legacy Fixed and Exponential values.
- **Wait timing** stays on frame boundaries through hundreds of loops on a fractional clock. Narrow legacy nodes show the median, time and rate separately.
- **Fixed waits** keep the baked shape and Follow Agent highlight in sync on a 12-frame and 8-frame loop, including backward scrubbing in `test_agent_sim.py`.
- **Create Pose** stays visible and disabled until the first puppet exists, works with no selection and disables again when the last puppet is removed. The Puppets heading alone does not count.
- **Back To** keeps the selected pose and color readable across the enum getter in Blender's draw pass. `test_pose_colors.py` checks that the referenced strings stay alive until a label changes.
- **Split domain swatches** still update the visible color after a pose fade and after undo. `test_outliner_colors.py` captures the new pick in a second pose color and checks that its neighbor stays unchanged.
- **Re-editing a keyed color** after changing its label's swatches keeps the original target even when confirming a new location in the live keyframe dialog. The target can still be retimed after label deletion. The node dot uses the same display RGB as the picker.
- **Pose color changes** preserve selection, hand-keyed colors and individual atom colors before the first fade. A switch at the exact end of a fade preserves its incoming ramp. Ligands with blank material slots still bake and keep their other element colors. Stopping a preview also restores partners outside the cast.
- **Deleting a transform on a ligand's fade endpoint** leaves the color change intact even when the ligand is listed separately and as part of a puppet.
- **Test on Puppet** restores the original material opacity when an element-colored domain has its own material.
- **Opacity-only color keys** are identified by their actual socket paths. `test_blender6_deprecations.py` checks that a roughness key stays separate and that the color indicator clears after deletion.

- **Lighting fits evaluated molecular geometry:** GN iteration reuses temporary object pointers and point-cloud object boxes can be stale. Lighting caches by evaluated data identity and reads atom positions/radii. The assembly fit and real render tests caught the original undersized/empty fit before correction; native popup tests cover cancellation and undo/redo, and the save/load lane verifies the persistent rig and original-light references. Workbench switching has a red/green regression for Blender 5's Eevee identifier; lit-versus-unlit renders verify actual light contribution in both Eevee and Cycles.

- **Mixed swatches were much smaller than solid swatches.** The live screenshot regression measured 14px versus 35px before the fix. Two adjoining preview tiles fill the normal swatch width while retaining the shared picker and tooltip; the test compares visible pixels rather than layout allocation. Integration coverage checks both tile buffers and their cleanup.

- **Mixed-color outliner indicators:** `test_outliner_colors.py` replaces the old mixed-grey expectation with actual domain palettes and verifies the four-band icon buffer and shared-picker targeting. The foreground UI lane checks opening/dismissing the picker preserves colors; `test_live_outliner_palette.py` observes the visible bands and clicks the color wheel to recolor the whole protein, then verifies undo and redo. A plain scene-bound `invoke_popup` wheel omitted an undo step; the regression failed before switching to Blender's automatic operator popup.

- **Membrane-owned force fields:** `test_membrane_targets.py` checks independent membranes, chain/domain targeting, repartitioning, and rename persistence; the force-fields roundtrip builder saves two membranes with different targets and spacing. `test_live_membrane_targets.py` verifies the resulting lipid clearance in normal Blender sessions.
- **One assembly workflow:** deposited assemblies now use Create New Assembly and the child edit pencil, sharing Apply/OK/Cancel with generated symmetry. `test_assembly_build.py` reproduced the duplicate panel and wrong-protein animation target before the fix; it now checks child access and slider isolation. A Blender 5.1 regression also verifies building the second loaded protein: a hidden string ID now separates public operator arguments from the dynamic UI enum. Assembly deletion removes its child immediately and rebuilding preserves the clicked row. The old bend test only asserted a scene enum and was removed; foreground coverage observes actual draw calls for helical versus cyclic controls. `test_live_assembly_ui.py` inspects actual native layouts for Create New Assembly and the child pencil, exercises Apply/Cancel/OK, checks helical-only bend controls, and verifies child deletion through undo/redo in normal Blender profiles.
- **Symmetry beneath its source:** `test_symmetry_dialog.py` checks protein/chain/domain parents and evaluated copy counts; `scoped_symmetry` exercises save/load.
- **5IM3 biological matrices:** `test_biological_assembly.py` builds assembly 1 through the BMT dialog from PDB and mmCIF, then checks copy separation against independent ATOM coordinates and BIOMT matrices.
- **Composite assembly operators (`(1-60)(61-88)`):** the mmCIF parser expanded the operator product to the right number of tuples but kept only `operation[0]` of each, so 1M4X assembly 1 drew 1680 copies stacked on 28 distinct positions, and a mixed group like `(61,62,69-88)` was expanded as separate product factors (60 placements for a 66-operator assembly). `test_biological_assembly.py` compares every parsed matrix with `left @ right` built from the raw operator list (biotite's CIF reader plus numpy), checks composition direction against biotite's `get_assembly` on real coordinates, and pins the expression grammar with hand-written tuples; `test_assembly_build.py::test_composite_operators_place_every_product_copy` imports 1M4X as a user would and checks the depsgraph places one distinct copy per composed operator. 11 of these failed before the fix (`Counter` of 60 duplicates vs 1; `60 == 66`; `28 == 1680` distinct copies).
- **mmCIF import on biotite 1.7:** biotite 1.7 moved `connect_via_residue_names` out of `biotite.structure.bonds`, so the mmCIF reader's `struc.bonds.connect_via_residue_names` raised `AttributeError` and every mmCIF import failed (the PDB reader, which imports the top-level name, kept working). The readers now call `struc.connect_via_residue_names`, which exists on 1.6 and 1.7.1. `test_proteins.py::test_mmcif_import_survives_biotite_moving_the_bond_helper` removes the name from `biotite.structure.bonds` to put the 1.7 layout in front of the reader, because the shipped wheels still carry 1.6; it was red before the fix (`Failed to import ...4ins.cif`, `module 'biotite.structure' has no attribute 'connect_via_residue_names'`) and checks the bond count against biotite's own top-level helper. The full suite also passed on an isolated biotite 1.7.1 environment (885 passed, 7 skipped, 1 xfailed on Blender 5.2); the `<1.7` cap stays as a precaution.
- **Import settings leaked between tests:** `H.import_pdb` sets `scene.protein_props` (`pdb_id`, `remote_format`, ...) and `reset_scene()` never restored it, so `test_remote_format_defaults_to_mmcif` failed whenever it ran after `test_proteins.py` (`assert 'pdb' == 'cif'`) and the suite was green only because of alphabetical file order. `reset_scene()` now unsets the import settings, `harness_contract.assert_clean_scene()` asserts they are at their defaults after every test, and `test_harness_smoke.py` covers both the reset and the contract; red before the fix.
- **Blender 6.0 API removals (`use_nodes`):** Blender 5.0 deprecated `Material.use_nodes`, `World.use_nodes` and `Scene.use_nodes` (`Light.use_nodes` from 5.1), each warning "is expected to be removed in Blender 6.0", and nodes are always on: a new material or world already carries its tree, writing `True` changes nothing and writing `False` is ignored (probed on 5.0, 5.1 and 5.2). Twelve production lines still wrote or read it. The autouse `_fail_on_api_blender_is_removing` fixture in `conftest.py` records that warning and fails any test that triggers it, naming file and line; a `pytest` `error` filter was tried first and rejected because the warning is raised from C, which left Blender with a half-handled exception (`SystemError ... returned a result with an exception set`) and let the linker builder's `try/except` swallow it. `test_blender6_deprecations.py` drives the sites the rest of the suite never reached (`get_or_create_transparent_material`, the color-keyframe helpers) and checks Blender still emits the warning. Red before the fix (13 call sites named, 80 teardown errors across the lighting, illustration, membrane, linker and animation files); green after on 5.0, 5.1 and 5.2.
- **Selected split-domain opacity:** the foreground UI suite selects a row without dragging a boundary, checks its opaque material and residue range, then splits it and checks the preview follows immediately. Cancellation restores the original materials. `test_live_domain_focus.py` also measures actual viewport opacity on deployed Blender profiles.


- **Create New Symmetry refused to open on an empty scene.**
  The dialog cancelled with "Import a protein first" when no protein was
  loaded, which is backwards: the form carries its own Download / Import Local
  File controls, so an empty scene is what it *fixes*, and refusing shut the
  one screen that could have helped. `invoke` now never cancels. Failure is
  left to OK, which genuinely cannot build a symmetry out of nothing.
  Guarded by `run_ui_scenarios.py::symmetry_dialog_opens_with_no_protein_at_all`,
  which empties the molecule registry (what the dialog reads) rather than the
  scene, so the steps after it keep their fixture. It reproduced the reported
  refusal red before the fix. Verified end to end in a windowed Blender too:
  a real click on Download inside the dialog imported 1ubq, left the dialog
  open, and the Build from picker gained the protein.

- **Create New Symmetry refused a scene that had a protein in it.**
  The dialog resolved its target through `resolve_active_molecule_id` alone and
  cancelled with "No protein selected" when that returned nothing. But the
  Builders button is always enabled, like the other two, so it gets clicked
  when nothing in particular is selected - after deleting a protein, after an
  undo, or on a scene the user has not clicked into yet - and refusing then was
  wrong twice over: the dialog has a picker, and there was something to pick.
  `resolve_target` now falls back to the first loaded molecule, which is what
  the picker would have opened on anyway, and reserves failure for the one case
  it cannot proceed from. That case now says what to do ("Import a protein
  first - a symmetry repeats one") rather than naming a selection that would
  not have helped.
  Guarded headlessly by `test_symmetry_dialog.py`'s resolution tests (nothing
  active, an explicit request winning, a stale request falling back, and the
  empty-scene message), and end to end by
  `run_ui_scenarios.py::symmetry_dialog_opens_with_no_active_protein`, which
  reproduced the original `RuntimeError: Error: No protein selected` red -
  `invoke` is unreachable headless, so only that lane exercises the refusal.

- **The PB Outliner listed a chain's domains in creation order.**
  `build_outliner_hierarchy` walked `molecule.domains` (a dict, so insertion
  ordered) and emitted the rows as it found them, so a chain carved up
  back-to-front listed its last domain first and stayed that way. The rows are
  now sorted by start residue, which is the order the chain itself has.
  Guarded by `test_outliner.py::test_chain_domain_rows_are_ordered_by_residue`,
  which submits a deliberately out-of-order layout through the Domain Maker and
  expects the residue numbers written in the test.

- **Copying a split chain copied only its first domain.**
  The outliner's chain row wired Copy to `molecule.copy_domain` with the
  chain's *primary* domain id, so a chain split into 1-99 / 100-198 copied as
  1-99 alone - and, no longer spanning the whole chain, the half-copy was
  auto-parented to the original and listed as an extra domain row *inside* the
  chain it came from. A chain copy is now a group: `molecule.copy_chain`
  duplicates every domain of the chain, each keeping its own range, color and
  style, tied together by a `copy_group_id` that the outliner reads to show
  them under one expandable chain row (`chain_utils.chain_copy_groups`). The
  same grouping carries Delete, the color swatch, selection sync and rename,
  and the copy identity is persisted on the `Domain` PropertyGroup - the only
  part of a domain that reaches the .blend - so a reloaded copy stays a copy
  instead of folding back into its source chain.
  Guarded by `test_copy_chain.py` (7 tests) and the `chain_copy` save/load
  builder. Ground truth for "the entire chain" is parsed from `4hhb.pdb`
  directly (chain A spans author residues 1-198), never from
  `chain_residue_ranges`, and the pixel test renders the copy against the
  chain it copied.

- **Edit dialogs opened showing the wrong color and style.**
  The Visual Set-up block seeded its fields from `objects[0]`, which for a
  protein is the *molecule object*. That object is written to but is no
  witness: it keeps its own untouched Color Common node, whose carbon grey
  (0.202) appears on no screen, and after a per-domain recolor or restyle its
  style is stale too. A freshly imported 4hhb - four chains in four distinct
  colors - therefore opened showing one dark grey, which looked like a correct
  "mixed" answer while being an accident of reading the wrong object. Reading
  the first *domain* instead would have been just as wrong in the other
  direction: one chain's color presented as if it spoke for all four.
  `appearance_objects_for_row` now returns what actually draws the item (a
  protein's domains, falling back to the molecule object only when it has
  none), and `seed_from_objects` reads across all of them: agreement gives the
  real value, disagreement gives `MIXED_COLOR` grey with a note for color and
  the existing empty "Multiple" entry for style. Neither placeholder is ever
  applied on the way out, because `commit_visual_edit` only writes fields that
  differ from what they were seeded with.
  Guarded by `test_visual_edit_dialogs.py::test_protein_with_differently_colored_chains_seeds_grey`,
  `::test_protein_seeding_ignores_the_molecule_object`,
  `::test_protein_seeds_the_real_color_once_its_chains_agree`,
  `::test_style_seeds_multiple_only_when_the_parts_disagree` and
  `::test_each_chain_seeds_its_own_color_not_a_siblings`. Ground truth is each
  object's own Color Common **Carbon socket**, read straight off the node -
  not `get_object_color`, which is the reader the seeding goes through and
  would pass whichever object it picked. Verified red by mutating
  `seed_from_objects` back to "first object, never mixed".
  Seeding only happens in `invoke()`, which headless never runs, so the wiring
  from invoke to the live fields is covered in the foreground UI lane
  (`invoke_and_cancel_protein_visuals_dialog` asserts the open dialog's
  `vs_color`, `vs_color_is_mixed` and `vs_style`).

- **Moving a protein's pivot translated the whole protein.**
  Every chain domain is *parented* to its molecule object, and a child's world
  transform is `parent.matrix_world @ matrix_parent_inverse @ basis`. So when
  `domain_space.set_pivot_world` rehomed the molecule object's origin, it
  dragged every domain by the same vector - the pivot moved and the molecule
  followed it across the scene. Reported from the UI: import 1atn, Edit Pivot
  on the protein row, drag X, click again, and the protein has translated
  instead of just its pivot. `set_pivot_world` now captures each direct child's
  world matrix and writes it back after rehoming the parent, which re-derives
  the child's basis and leaves it exactly where it was.
  A second defect sat on top: the protein row wrote its pivot onto every domain
  as well as the molecule object, which was both redundant (the domains are
  parented, so the protein already rotates as one about that origin) and
  destructive (it silently overwrote whatever pivot the user had set on each
  domain from its own row). `row_pivot_objects` now narrows a PROTEIN row to
  the molecule object, while `row_objects` - what color and style use - still
  covers every domain.
  Guarded by `test_visual_edit_dialogs.py::test_edit_pivot_on_a_protein_moves_the_pivot_not_the_protein`,
  whose ground truth is Blender's *renderer* (`H.render_coverage` pixel
  coverage before vs after), the only witness that cannot move with the bug -
  `matrix_world` and the GN Pivot input are rewritten together, so the add-on's
  own `local_to_world` would report "nothing moved" either way. Verified red at
  93 changed pixels via `git stash push -- proteinblender/core/domain_space.py`.
  The pivot-clobbering half is guarded by
  `::test_protein_pivot_moves_only_the_molecule_object` and
  `::test_edit_pivot_on_a_protein_moves_only_the_molecule_object`, both verified
  red by mutating `row_pivot_objects` back to the wide set.

- **Edit Pivot let the viewport steal the gizmo, and left the outliner ticked.**
  Reported from the UI: while the pivot helper is on screen the Move gizmo
  keeps switching between the pivot and the protein, and after the session the
  molecule is still ticked in the Protein Outliner.
  One omission behind both. The mode deselected everything on the way in but
  never stopped anything being *re*-selected, and the molecule is exactly what
  is sitting under the cursor: a click aimed at the helper lands on the
  protein, Blender moves the selection - and therefore the gizmo - onto it, and
  the next drag slides the whole molecule instead of placing the pivot. The
  same stray click ticks that row via the selection-sync poll, and nothing
  cleared it when the session closed.
  Fixed by making Edit Pivot own the viewport for as long as it is open:
  `_lock_scene_selection` makes the helper the only selectable object (only
  objects it actually locked are unlocked again, so a user's own lock
  survives), and `end_pivot_edit` leaves nothing selected - clearing the
  outliner rows directly rather than waiting on the 0.2 s poll, which does not
  run headless at all.
  The mode was also keeping what it borrowed: it switched the active tool to
  Move and forced `show_gizmo_object_translate` on, and restored neither, so a
  user who entered with the Rotate tool came out with Move and every protein
  they selected afterwards wore a translate gizmo it never had. `_borrow_viewport`
  now records the tool and each viewport's gizmo flags, and `end_pivot_edit`
  hands them back alongside the 3D cursor and transform orientation it already
  restored.
  That ownership then bought a second thing: **clicking anywhere in the
  viewport that is not the helper now applies the pivot and ends the mode**,
  which is how a user finishes without going back to the panel. With every
  other object unselectable, "the helper is no longer selected" means exactly
  "the user clicked somewhere that is not the helper" - empty space and the
  molecule alike - and a gizmo drag never changes the selection, so it cannot
  be mistaken for letting go. `click_away_watcher` is a `bpy.app.timers` poll
  registered by `begin_pivot_edit` and only while a session is open, for the
  same reason the selection sync is one: Blender has no reliable
  selection-changed event, and a modal running for the life of a mode has to be
  nursed through file loads, undo and its own cancel paths. It closes through
  the operator, so the apply is one undo step exactly like the button's second
  click.
  Guarded by `test_visual_edit_dialogs.py::test_edit_pivot_makes_the_helper_the_only_selectable_object`
  (ground truth is Blender's own `object.select_all(action='SELECT')` - if the
  molecule comes back selected, a user's click would have selected it too),
  `::test_edit_pivot_leaves_the_outliner_deselected`, and
  and `::test_edit_pivot_returns_objects_the_user_had_locked_still_locked`
  (the one test here that cannot be red pre-fix - there was no lock to unlock
  selectively; it exists so a future "unlock everything" shortcut fails). The
  tool and gizmo restore needs a real window, so it is guarded in the
  foreground UI lane (`tests/ui/run_ui_scenarios.py`,
  `edit_pivot_second_click_applies_and_closes`). The other three were verified
  red pre-fix - the outliner one on `['4hhb'] stayed ticked`, the selection one
  on the molecule and all four chain objects coming back selected, and the UI
  one on `left the active tool at builtin.move`.
  Click-away is guarded at three depths, because a headless test can only
  reproduce the *state* a click leaves behind:
  `::test_clicking_away_from_the_helper_applies_the_pivot` and
  `::test_the_click_away_watcher_stops_when_nothing_is_open` drive the watcher
  directly; the foreground UI lane pushes a real `LEFTMOUSE` event through the
  window manager (`edit_pivot_click_away_applies_and_closes`, then settle ticks
  so the watcher runs on its own schedule); and `test_live_pivots.py::test_clicking_away_from_the_helper_applies_the_pivot`
  does it against the deployed add-on with the real timer, including a second
  of *not* clicking first so a session that closed on its own would fail. The
  UI-lane one was verified red on `clicking away left the Edit Pivot session
  open` - the reported behaviour, reproduced by a real click.

- **"Snap Protein Pivot to Center" put the centre outside the protein.**
  `snap_protein_pivot_center` averaged `obj.matrix_world @ corner` over
  `obj.bound_box`, with a comment claiming `bound_box` was evaluated geometry
  and therefore already pivot-applied. It is not: it is the *raw* mesh's
  bounds, and a molecule object has no evaluated bounds of its own to borrow -
  it evaluates to an **empty** point cloud, because the atoms are drawn by its
  chain domains. Raw bounds mapped with `matrix_world` are off by exactly the
  pivot (CLAUDE.md's first silent-failure rule), which on 1ubq put the "centre"
  at x = 0.305 for a molecule spanning [-0.150, +0.150] - twice its half-width
  outside itself. Fixed by mapping the corners with
  `domain_space.local_to_world`.
  It survived because the only assertion on it was that the result was
  *finite*. Now guarded by
  `test_operator_surface.py::test_snap_parent_pivot_center_lands_inside_the_molecule`
  and its live twin, both measuring Blender's own evaluated point-cloud atoms
  (`helpers.evaluated_atom_positions`) rather than anything the add-on derives.
  Verified red pre-fix with that exact 0.305-vs-0.150 signature in both lanes.
  The new helper also replaces `eval_positions` for molecular objects, where
  `to_mesh()` returns zero vertices and reductions over the empty array raised
  instead of failing an assertion - which is how the live test that should have
  caught this had been dying before it asserted anything.
  The same mistake had three more copies, in `molecule_wrapper`'s
  bounding-box fallbacks: two in `_calculate_center_of_mass` and one in the
  outliner row's **Center** button. Those fire only for a structure with no Cα
  to average - a nucleic acid, or a ligand-only entry - which is why no fixture
  ever reached them. All three now go through one `_bound_box_center` helper
  that maps with `local_to_world`, and the branch is reached deterministically
  by `test_proteins.py::test_center_protein_centres_a_molecule_with_no_alpha_carbons`,
  which removes the `is_alpha_carbon` attribute (exactly the condition the
  fallback tests for) and then measures against the evaluated atoms. Verified
  red pre-fix: the centred origin sat at 0.0 for a molecule spanning
  [-0.455, -0.154].

- **`outliner_select` never reached the viewport without a UI area.**
  Its redraw tail called `context.area.tag_redraw()` unguarded, and that tail
  sits *before* the `sync_outliner_to_blender_selection` call - so for any
  caller with no area (a script, an MCP session, the headless suite) the
  operator threw halfway through and the row ticked without the object ever
  being selected. The suite had been documenting this as a headless caveat and
  swallowing the `RuntimeError`. Guarded by
  `test_outliner.py::test_outliner_select_reaches_the_viewport_without_an_area`,
  which asserts on `Object.select_get()` rather than the row flag (the flag is
  set before the throw, so it passes with the bug in place). Verified red
  pre-fix via `git stash push -- proteinblender/panels/protein_outliner_panel.py`.

- **A renamed chain was wiped by the first undo.**
  `scene_manager._refresh_molecule_ui` rebuilds `scene.molecule_list_items` by
  snapshotting every persistent field, clearing the collection, and writing the
  snapshot back. `chain_custom_names` was added later, by the chain-rename
  feature, and was never added to `_snapshot_list_item` - so it was reset to
  `""` on every rebuild. That JSON map is the only home a chain name has (chain
  rows are regenerated from `auth_chain_id_map` on every outliner rebuild), so
  the rename was gone the first time the user pressed Ctrl+Z. This is the exact
  shape of the documented "Save/load wiped every persisted field" regression
  below, reintroduced for one field by a later feature.
  Only `sync_molecule_list_after_undo` reaches that function, so **save/load was
  never affected** - a renamed chain survives save and reopen. The bug was found
  while auditing the round-trip lane precisely because the old verifier called
  the undo handler in place of the load path.
  Fixed by carrying `chain_custom_names` through `_snapshot_list_item` /
  `_restore_list_item`. Guarded by
  `test_rename_chain_domain.py::test_rename_chain_survives_the_undo_redo_reconstruction`
  (ground truth is the literal string the test set; verified red pre-fix -
  the stored map came back `{}` and the row reverted to "Chain A").

- **Renaming a chain or domain left its outliner tooltip quoting the old name.**
  `rename_domain` wrote the new label onto every matching row but not onto
  `row.tooltip`, which is pre-rendered and only regenerated by
  `build_outliner_hierarchy`. The row read "Alpha Globin" while hovering it
  still said "Chain: Chain A", until some unrelated action happened to rebuild
  the outliner and it silently corrected itself.
  Found by the save/load round-trip lane: the reopened file (which rebuilds the
  outliner on load) disagreed with the live scene, and the reopened one was
  right. Fixed by rebuilding the outliner at the end of the operator - the
  rename is already persisted to the model at that point, so the rebuild
  re-derives the new name rather than reverting it. Guarded by
  `test_rename_chain_domain.py::test_rename_chain_updates_the_row_tooltip_not_just_its_label`.

- **The save/load lane reported on the file-load path while exercising undo.**
  `roundtrip/_verify.py` reopened the .blend and then called
  `sync_molecule_list_after_undo` to "drive the same reconstruction the panel
  does on first draw after load". That function is registered on `undo_post` and
  `redo_post` and nowhere else; no panel calls it, and it is not a load handler.
  None of the ten `load_post` handlers a real File > Open runs had ever executed
  in a test, and the three that defer their real work to `bpy.app.timers`
  (registry rebuild, linker rebuild, force-field re-apply) were doubly
  unreachable, since timers never tick in `--background`.
  Fixed by `_verify.simulate_file_load`, which runs the real handler chain and
  then pumps the deferred bodies. Guarded by
  `test_persistence_contract.py::test_the_verifier_does_not_drive_the_undo_path_instead_of_the_load_path`
  and `::test_every_deferred_load_pass_is_pumped_by_the_verifier`.
  See the "Save/load lane" section above for the rest of the rebuild.

- **A linker with an endpoint on a split chain was silently never created.**
  Reported: import 1atn, make a domain on chain A, puppet the chain, Create Linker with the chain as an endpoint -> nothing appears (log: `No object found for item ..._chain_0`, then `Could not find residue A:1`).
  Root cause: once a chain is split into domains its CHAIN outliner row owns no object (`object_name == ''`) by design - the residues live in the domain objects. `linker_geometry.get_residue_position_from_item` bailed the moment the chain's own object was missing (no fallback), so `add_linker` reported "Could not find residue" and `return {'CANCELLED'}` before creating anything. Pre-existing on `alpha`.
  Fixed by `_objects_for_item` / `_resolve_residue`: when a CHAIN row has no object, resolve residues via its DOMAIN children's objects. Backbone-direction resolution (`get_backbone_object_for_item`) was routed the same way at all four call sites (add/edit/handler/update) so rigid zones still align.
  Guarded by `test_linkers.py::test_split_chain_endpoint_resolves_residue_via_domain_objects` (chain-row resolution must match the independent domain-row path; verified red - returned `None` pre-fix).

- **The random-coil linker looked like a jagged EKG trace / a regular telephone-cord spiral.**
  The old `compute_random_coil_points` summed a few sine waves and bisected their amplitude to hit the arc length; the result had sharp cusps (turning >70 deg between control points) and an obviously periodic silhouette (tester feedback: wanted "gently rounding curves, but not regular spirals").
  Rebuilt as a "confused fly" wander: the path leaves the straight chord by two channels of smooth band-limited (low-pass) noise in the perpendicular plane, with a steady handedness precession for coil character; an envelope pins both endpoints and the offset amplitude is solved for the arc length. Fully vectorised (no per-step Python loop) so it still rebuilds every linker every frame in ~0.3 ms.
  `RANDOM_COIL` is now the default behaviour.
  Guarded by `test_linker_geometry.py::test_random_coil_turns_are_gently_rounded_not_jagged` (max turn <45 deg on a moderate-slack linker; the old code cusped at ~75 deg, verified red) plus `_is_three_dimensional_not_a_flat_ribbon`, `_endpoints_exact_and_absorbs_slack`, `_deterministic_for_seed`, and `_taut_is_straight`.

- **The random-coil linker corkscrewed as the endpoints moved.**
  Tester report: moving the two connected chunks closer/further made the coil wind up and unwind, as if the ends were twisting - unnatural. Cause: the loop count was `(L - D) / (2*pi*coil_width)`, i.e. a function of the endpoint distance `D`, and it drove the precession angle, so changing `D` changed the number of turns. Fixed by making the loop count a *fixed* property of the linker (`COIL_REST_SLACK * L / (2*pi*coil_width)`, anchored to a half-slack resting pose); moving the endpoints now only breathes the offset amplitude, like a spring at a fixed turn count.
  Guarded by `test_linker_geometry.py::test_random_coil_winding_is_distance_invariant_no_corkscrew` (total angle swept around the chord axis must match at two endpoint distances; verified red - it scaled ~2x with distance pre-fix).

- **The random-coil linker flipped 180 deg as an endpoint orbited the other.**
  Tester report: swinging one connected chunk around the other (clock-hand motion) made the coil suddenly flip at one position. Cause: the perpendicular frame the coil wraps was built from a fixed world axis (`cross(direction, Z)`), which vanishes and reverses when the chord points along world Z - so a vertical orbit flipped the coil there. A frame field on the sphere must have one singularity (hairy-ball), so it cannot be removed, only relocated. Fixed by capturing the linker's rest chord direction (`rest_direction`, set once at creation) and rotation-transporting a canonical frame from it (`_transport_perp_axes`); the singularity now sits at the pose 180 deg opposite the rest pose, which ordinary animation never reaches.
  Guarded by `test_linker_geometry.py::test_random_coil_frame_does_not_flip_when_endpoints_orbit` (sweeping the chord through +Z, consecutive coils must differ by only the endpoint's small motion; the fixed-axis frame jumped ~12x more, verified red at 0.23 vs 0.02 BU).

- **The DNA/RNA builder (HELIX mode) produced geometrically wrong helices: a torn backbone and mispaired bases.**
  The old builder extracted single residues from one crystal (1BNA), re-centred each on its own C1' (`_extract_one`: `t.coord -= c1_pos` plus a de-rotation by only the C1' azimuth), then stamped them onto an idealised 36°/3.38 Å screw. Re-centring discards each residue's helical-frame Z position and base orientation, so no uniform screw can reconnect the sugar-phosphate backbone. Measured on a 12-mer: O3'(i)->P(i+1) averaged 2.56 Å on strand A and 4.56 Å on strand B (up to 8.68 Å) versus the real 1.60 Å covalent bond, and only 1/12 bases paired with their true Watson-Crick complement (strands collapsed to ~7.5 Å C1'-C1' vs the canonical ~10.5). The prior "Alpha 1.0.6 pairing fix" only held for the palindromic 1BNA sequence, not a general one.
  Fixed by replacing the HELIX path with a canonical **fiber-diffraction / screw-transform** generator (`sequence_builder._build_fiber_helix` + vendored `fiber_data.py`, a BSD-licensed transcription of AmberTools NAB `fd_helix.c`). Each residue is one fiber repeat unit in helix-frame cylindrical coordinates, replicated by a rigid screw (rotate by twist, translate by rise); the antisense strand mirrors phi/z (`hxmul = ∓1`). Backbone continuity and Watson-Crick pairing then hold by construction. B-DNA, A-DNA, and A-RNA supported (`helix_form` prop; RNA is always A-form). LADDER mode (stylised, intentionally non-atomic) is unchanged. Helix axis stays +Z so the bend rig is unaffected.
  Guarded by `tests/unit/test_dna_geometry.py`, which asserts against ground truth independent of the builder: O3'->P = 1.6 ± 0.1 Å on both strands, WC-partner C1'-C1' in [9.5, 11.5] Å, purine-N1/pyrimidine-N3 H-bond < 3.2 Å, measured rise/twist == published fiber constants (B 3.38/36.0, A 2.56/32.7, A-RNA 2.81/32.7), no bond > 2.0 Å, and `struc.filter_nucleotides` all True (MN's cartoon gate). Verified red on the pre-fix builder (O3'->P up to 8.68 Å); port matches reference `fd_helix.c` output to 0.0007 Å, and B-DNA/A-DNA/A-RNA render as proper double helices (cartoon + ball-and-stick) in Blender 5.2.

- **The DNA bend rig floated above the strand: control nodes sat half a helix too high, and dragging one deformed the wrong slice.**
  Reported (manager, playing with the DNA tool): "the deformers aren't aligned with the structure - they're shifted up relative to the DNA structure".
  Cause: `bender` built the rig from raw `mesh.vertices` z values, but a molecule's geometry-nodes pivot is applied inside the MolecularNodes modifier, so the strand renders at `matrix_world @ (co - pivot)` (see `core/domain_space`, and the CLAUDE.md rule this broke).
  On a 16-mer the pivot is the centre of mass, so the curve, its bezier points and every control node were offset by half the helix length; because the Curve modifier runs *after* the node tree, the deformation was misaligned by the same amount and pulling the top node did nothing to the top of the strand.
  Fixed by moving the origin with the pivot instead of rewriting mesh data (`shift_origin_to_bottom` / `restore_origin_to_centre` now call `domain_space.set_pivot_world`) and by measuring the strand in pivot-applied space (`_strand_z_extent` replaces `_mesh_z_extent`).
  Guarded by `test_dna.py::test_dna_bend_nodes_align_with_the_strand`, `::test_dna_bend_deforms_the_half_of_the_strand_its_node_owns` and `::test_dna_bend_nodes_stay_aligned_after_a_sequence_edit`; ground truth is the *evaluated* strand's world-space extent, which no bender code contributes to.
  Verified red pre-fix (bottom node 0.266 BU off a 0.587 BU strand; pulling the top node moved the top by exactly 0).

- **The add-on failed to load on Windows when a bundled wheel was only partially extracted.**
  Blender's extension installer occasionally extracts a bundled wheel WITHOUT its sibling `<pkg>.libs` folder - the OpenBLAS (scipy) / Arrow (pandas/pyarrow) DLLs, which are not listed in the wheel's RECORD.
  The package then imports at top level but its compiled submodules raise `ImportError: DLL load failed` (e.g. `scipy.linalg._fblas`), so scipy / MDAnalysis / starfile break; `_can_import_core_packages()` returns False, the daily cache blocks a pip retry, and even a retry into user-site is shadowed by the broken `.local`, leaving the add-on dead with an unhelpful "Dependencies failed to install".
  Root-caused live on Blender 5.2: the installed alpha extension's `.local` had scipy and pandas each missing only their large `.libs` DLL (a 0-byte leftover `.whl` in site-packages confirmed a partial/interrupted extraction); a direct test of Blender's `wheel_manager` proved it extracts `.libs` correctly when it runs cleanly, so the corruption is an intermittent Windows extraction failure, not a repo/wheel defect (the bundled scipy wheel does carry its 20 MB openblas DLL).
  Fixed by `__init__._repair_partial_wheels` (core `_restore_missing_libs`), which - before importing any compiled dep - re-extracts just the missing `.libs` members from the matching bundled wheel into the site-packages that has the partial install. Offline, deterministic, idempotent (no-op once healthy), and not rate-limited by the dependency cache.
  Guarded by `tests/unit/test_wheel_repair.py` (synthetic wheels as independent ground truth: restores the exact DLL bytes, leaves a healthy install untouched, respects the Python ABI tag, skips uninstalled packages). Verified end-to-end on real Blender 5.2: a broken `.local` that previously failed to load now self-heals and the pivot flow returns FINISHED.

- **Every pivot operator was broken on Blender 5.1 and earlier (5.0, 4.2): all returned `CANCELLED`.**
  Blender 5.2 replaced the long-standing geometry-nodes modifier-input subscript (`modifier[identifier]`) with a typed `modifier.properties.inputs` interface; on 5.1 the subscript is the only API and `modifier.properties` does not exist.
  `core/domain_space.set_pivot_local` / `get_pivot` used only `getattr(mod.properties.inputs, identifier).value`, so on 5.1 `set_pivot_local` raised `AttributeError` (caught -> returned False) and every First/Center/Last/Snap/Center-protein operator cancelled with "Could not find alpha carbons" / "No valid objects".
  Root-caused live on Blender 5.1: alpha carbons were found (76 for 1ubq chain A) but `domain_space.set_pivot_world` returned False because `mod.properties` is absent there; a minimal modifier probe confirmed `mod[identifier]` works on 5.1 and raises "id properties not supported" on 5.2, the mirror image.
  Fixed by routing `domain_space` reads/writes through the shared `utils/gn_compat.py` (the same 5.2-vs-4.2/5.1 split the membrane builder already relied on; it was promoted from `membrane_builder/` to `utils/` so `core` could share it instead of duplicating the version logic).
  This is exactly why the pivot/domain-geometry/rendering suite showed 16 failures on 5.1 and none on 5.2; the headless `source-suite` CI matrix omitted 5.1 (now added: 4.2/5.0/5.1/5.2).
  Guarded by the existing `tests/integration/test_pivot.py`, `test_domain_geometry_invariants.py`, `test_domains.py::test_snap_pivot_to_residue`, `test_operator_surface.py::test_snap_parent_pivot_center_is_finite`, `test_proteins.py::test_center_protein_moves_to_origin`, and `test_rendering.py` pivot cases; verified red on 5.1 pre-fix (16 failed) and green post-fix (276 passed, 0 failed).

- **The Protein Blender workspace loaded a stock "Scene Collection" Outliner above the Protein Outliner.**
  The workspace is built by duplicating Blender's default "Layout", whose right column is an Outliner editor stacked above Properties.
  `set_properties_context` switched Properties to Scene context (where the Protein Outliner panel renders) but nothing removed the Outliner editor, so users saw the stock Scene-Collection tree sitting directly above the Protein Outliner.
  The area-closing loop that used to strip non-viewport editors had been deleted because closing areas from a captured collection crashes on Blender 5.2 ("Area not found in screen" - each `area_close` invalidates the remaining Area handles); the deletion over-corrected and kept *all* editors.
  Fixed by `workspace_setup._close_extra_editors`, which closes every editor outside the canonical set (VIEW_3D / PROPERTIES / DOPESHEET / TIMELINE) one at a time, re-reading `screen.areas` after each close and bounding the loop by the area count, then re-resolving the managed area handles.
  Reproduced identically on Blender 5.0, 5.1 and 5.2 - not version-specific; the sole workspace-layout job ran only on 5.2 and never asserted the Outliner was absent.
  Guarded by `tests/ui/run_ui_scenarios.py::verify_workspace_ui` (asserts no OUTLINER editor and nothing stacked above the panel column), now run by the `foreground-ui` CI job across Blender 5.0/5.1/5.2; verified red pre-fix with "still shows a stock Outliner editor (1 found)".

- **A linker could not connect two domains of a chain when the puppet was made from the chain.**
  Reported workflow: import 1atn, split chain A into domains 1-50 / 51-end, create a puppet from *Chain A* (the natural action, not selecting the two domain rows), then Create Linker.
  The endpoint dropdown is built by `linker_operators._build_chain_items_for_puppet`, which listed one entry per puppet member.
  A chain-with-domains puppet has the chain as its single member, so both endpoints defaulted to it and `add_linker` failed with "Start and end must be different chains".
  Fixed by expanding a chain member into its DOMAIN children when the chain has been split into two or more domains, so the domains become the linkable endpoints (linkers attach to the domain objects).
  An unsplit chain (whose whole-chain auto-domain has no separate DOMAIN row) is unchanged, and puppeting the domain rows directly already worked.
  Guarded by `test_linkers.py::test_split_chain_puppet_exposes_domains_as_linker_endpoints` (endpoint list must equal the two domain ids taken from the molecule model) and `test_add_linker_between_two_domains_of_split_chain_puppet` (the full create flow); both verified red pre-fix.

- **Splitting a chain AFTER it was puppeted left the split pieces behind - only the un-split chain followed the puppet and got saved into poses.**
  Reported workflow (Blender 5.2): puppet two chains, split one of them, move things, then build poses from the puppet. Only the chain that was NOT split moved/animated; the split pieces stayed put. Splitting the chains BEFORE making the puppet was fine.
  Two independent root causes. (1) The split deletes the chain's single controller-parented object and creates new piece objects parented to the MOLECULE, never re-parenting them to the puppet controller, so moving the puppet moved only the intact chain (`operators/domain_ops.py`). (2) `panels/pose_library_panel.get_puppet_objects` resolved a chain member's split pieces by matching the chain INDEX ("0") against split-domain keys that use the chain LETTER ("A"), matched nothing, and dropped the split chain from the pose entirely.
  Fixed by re-parenting each new split piece to the puppet controller with keep-transform (mirroring `create_puppet`), and by routing `get_puppet_objects` through the canonical `chain_utils.get_puppet_member_objects` (the same split-aware resolver keyframing and selection sync already use).
  Guarded by `test_split_after_puppet_regression.py::test_split_pieces_follow_the_puppet` (moving the controller moves all 3 objects) and `::test_pose_captures_all_split_pieces` (capture_pose stores every controlled object); ground truth is the raw parent graph, independent of the resolver. Both verified red pre-fix (`assert 1 == 3` - the puppet controlled only one object after the split).

- **Deleting a protein left its puppets' poses in the Protein Pose Library.**
  Reported (Blender 5.2): after deleting the entire model, the Pose Library still listed poses for puppets/proteins that no longer existed. The outliner rebuild dropped the orphaned PUPPET rows but nothing scrubbed `scene.pose_library`.
  Fixed by `scene_manager.ProteinBlenderScene._cleanup_orphaned_puppets`, called from `delete_molecule` BEFORE the outliner rebuild (while the puppet rows still resolve): any puppet with no surviving member object is torn down through the normal `delete_puppet` operator (controller Empty, member linkers, pose transforms), then poses left empty are pruned. Puppets still spanning a surviving molecule are untouched.
  Guarded by `test_delete_molecule_cleanup.py::test_delete_molecule_clears_puppets_and_poses`; verified red pre-fix (pose library still had the orphaned pose).

- **Moving/rotating a chain then splitting it snapped the pieces back to the imported pose.**
  Reported (Blender 5.2): move and rotate a chain in the Domain Maker, split it, and it jumps back to its original location. Cause: each split piece is a fresh copy of the parent MOLECULE object (`domain.create_object_from_parent` sets `matrix_world = molecule.matrix_world`), so it takes the molecule's transform and drops the chain object's move/rotate.
  Fixed in `operators/domain_ops.py` by carrying the split source's world mapping onto the pieces. Because a domain maps a mesh coord as `matrix_world @ (co - pivot)`, the transfer is computed in that render space: `delta = (src_mw @ T(-src_pivot)) @ (ref_mw @ T(-ref_pivot))^-1`, applied as a rigid premultiply AFTER the pivots are set. Computing it in render space (not from `matrix_world` alone) makes it EXACTLY identity when the source already draws its atoms where a fresh piece would - e.g. an unmoved chain, or a chain on a re-centred copy whose `matrix_world` differs but whose rendered position matches - so it only fires for a genuine user move.
  Guarded by `test_split_domain_regression.py::test_split_preserves_a_moved_and_rotated_chain` (every piece must draw atom 0 where the moved chain drew it, `_render_world` as independent ground truth); verified red pre-fix (piece ~13 units away). The existing `test_split_on_a_copy_does_not_move_the_split_chain` guards the identity case against re-introduction.

- **Re-ranging a domain destroyed its puppet membership, linkers, animation and pivot.**
  A domain's id embeds its residue range (`_create_domain_with_params` builds `{molecule}_{chain}_{start}_{end}_{name}`) and its object name embeds the range too (`DomainDefinition.create_object_from_parent`).
  Every downstream consumer keys off one of those two strings - puppet membership and linker endpoints and saved per-molecule poses store the domain id; the scene pose library stores the object name; pose/color keyframes and the geometry-nodes pivot live on the object itself.
  The only route to "change this domain's range" was delete-and-recreate (`proteinblender.split_domain`), so every one of those references silently went stale: the outliner rebuild pruned the unknown puppet member and, if that emptied the puppet, deleted its controller Empty and the puppet's animation with it.
  Fixed by making a range edit an in-place mutation. `MoleculeWrapper.update_domain_range` keeps the id and the object, retargets only the domain's own `Select Res ID Range` node and the matching parent mask, and re-mirrors to the persisted collection; it replaces the dead, never-called `update_domain`, which re-derived a *different* id scheme (no name suffix) and renamed the object.
  On top of it, `core/domain_layout.py` reconciles a whole desired layout against the chain's current domains: rows carrying a known domain id are updated in place, rows without one are created, and only domains genuinely absent from the layout are deleted (with puppet-membership strip and linker prune, the prune running *after* the outliner rebuild so it resolves against current rows).
  Guarded by `test_domain_splitter.py`: identity (`::test_reranging_keeps_the_domain_id_and_its_object`), animation (`::test_reranging_preserves_per_domain_animation`, evaluated through Blender's own animation data), puppets (`::test_reranging_preserves_puppet_membership_and_controller`, deliberately built from DOMAIN rows because a chain-row puppet's id never moves and would pass even when broken), linkers (`::test_reranging_preserves_linker_endpoints`), cleanup on genuine deletion (`::test_removing_a_domain_strips_it_from_puppet_membership`), persistence (`::test_layout_edit_is_mirrored_into_the_persisted_collection`) and that the geometry actually follows the new range (`::test_domain_geometry_follows_its_range`, measured as rendered pixel coverage because a MolecularNodes style emits instanced geometry and `to_mesh()` reports zero verts for every molecule and domain object).
  All seven verified red against a delete-and-recreate reconcile.

- **The Domain Splitter edits boundaries, not two independent numbers.**
  A layout tiles the chain end to end, so a domain's start *is* the previous domain's end plus one - the same boundary seen from both sides.
  Moving one therefore moves the other (`domain_layout.retile_after_edit`), instead of leaving the user to keep two numbers in sync by hand and failing validation when they do not.
  Two rules keep it sane: a boundary never drags through the neighbour beyond it (the neighbour keeps at least one residue - removing a domain is what Merge and the row's X are for, not a side effect of dragging), and pulling the first domain's start off the beginning of the chain (or the last domain's end off the end) creates a domain to own the residues that would otherwise belong to none.
  The explicit "Build Domains" button is gone: the domain-count field re-divides the chain as it changes, and OK commits.
  Guarded by `test_domain_splitter.py::test_moving_a_start_moves_the_boundary_with_the_domain_above` and `::test_moving_an_end_moves_the_boundary_with_the_domain_below`, `::test_pulling_the_first_start_off_the_chain_creates_a_domain_above` and `::test_pulling_the_last_end_off_the_chain_creates_a_domain_below`, `::test_a_boundary_cannot_swallow_its_neighbour`, `::test_retiling_clamps_to_the_chain_and_never_inverts_a_domain` and `::test_retiling_a_single_full_chain_domain_is_a_no_op`. Every case also asserts the result still tiles the chain exactly.

- **Domains on one chain were named by three different generators, so they disagreed.**
  Reported: splitting a chain gave a first domain named "Chain A: Residues 1-248" and a second named "Domain 1".
  Three places produced a default name and none of them agreed: `_create_domain_with_params` generated `Chain A: 1-248`, the outliner rebuild re-derived display names as `Chain A: Residues 1-248`, and the Domain Splitter dialog used `Domain N` - which the rebuild's auto-name patterns did not recognise, so it was preserved as though the user had typed it.
  Fixed by moving both rules into `chain_utils`: `default_domain_name(chain_id, start, end)` -> `"Chain A: 1-248"` (the wording the user asked for), and `is_default_domain_name(name)`, which recognises every historical auto form (blank, `Residues N-M`, `Chain X`, `Chain X: N-M`, `Chain X: Residues N-M`, `Domain N`). The create path, the dialog and the outliner rebuild all go through them.
  An auto-generated name is re-derived whenever its range changes - on a boundary drag, a merge, a remove, or a re-divide - so it never advertises a span it no longer covers. A name the user typed is never rewritten, including across a re-divide that changes its range.
  Guarded by `test_domain_splitter.py::test_auto_generated_names_name_the_chain_and_the_range`, `::test_every_historical_auto_name_is_recognised_as_auto`, `::test_a_name_the_user_typed_is_never_treated_as_auto`, `::test_split_domains_are_all_named_for_the_chain_and_their_range` and `::test_the_outliner_keeps_a_name_the_user_typed`, plus the live-dialog assertions in `tests/ui/run_ui_scenarios.py::edit_chain_domains_live_boundary_drag`.
  Note `test_domains.py::test_split_domain_default_name_includes_chain_and_residues` now pins `"Chain A: 1-50"`; the expected string is written out in full rather than built with `default_domain_name`, so it cannot silently follow a change to the generator it exists to pin.

- **Changing the Domain Splitter's domain count raised AttributeError and did nothing.**
  `domain_count`'s update callback called `instance.redistribute()` on the ``self`` RNA hands a property update callback. That wrapper does not expose the operator's own **methods** - the same limitation that makes plain class attributes unreachable there - so re-dividing the chain raised `AttributeError: no attribute 'redistribute'` and silently left the rows alone.
  Fixed by routing through `_active()` (the instance published at invoke/draw time), as the row callbacks already did.
  Only reachable through a live modal dialog, so guarded in `tests/ui/run_ui_scenarios.py::edit_chain_domains_live_boundary_drag`.

- **A Domain Splitter boundary edit did not move the neighbour, and the viewport preview did not follow.**
  Reported: "when I adjust a domain's start/end it just snaps back to where it was", and "it doesn't adjust the res_id on-the-fly in the 3d viewer".
  The re-tile was computed in the row's property update callback but *applied* in the operator's `check()`, on the assumption that Blender calls `check()` after any dialog property edit.
  It does not call it for an edit to a **CollectionProperty element** - only for a property directly on the operator - so the re-tiled layout was computed and then never written: the neighbour stayed put and the layout stopped tiling the chain.
  Fixed by writing the re-tiled values immediately, in the update callback. Only *resizing* the row collection is unsafe there (it reallocates the collection Blender is mid-write on), so only the edge-insert case is still deferred to `check()`, and the edited row's own clamped value is applied immediately even then.
  The preview also now drives the **edited domain's own object** rather than always the chain's first domain, so the user watches that domain grow and shrink where it actually sits; switching rows hands the previous object its range back.
  Guarded by `tests/ui/run_ui_scenarios.py::edit_chain_domains_live_boundary_drag`, which drives a **real modal dialog in a foreground Blender** (background Blender routes `INVOKE_DEFAULT` to `execute()`, so there is no live instance to drive and this cannot be covered in the headless lane) and deliberately never calls `check()`.
  Verified red pre-fix: `AssertionError: neighbour did not follow: rows[0].end=66, expected 78`.

- **Dragging the FIRST domain's Start stalled one residue in and left a 1-1 domain behind.**
  Reported: "the start one just snaps to 2 and creates a new domain from 1-1"; the End field of the same domain was fine, because that is an ordinary middle boundary.
  Raising the first Start orphans the residues below it, and the fix for that was to insert a domain in front - which moves the edited row, and every row after it, down by one. Blender's number widget stays bound to *row 0*, so what the user carried on dragging was the domain just inserted ahead of theirs, and that one is pinned to the start of the chain and cannot move at all. The drag died at the first residue.
  It was also non-deterministic: the insert was parked in `_state["pending_layout"]` for `check()` to apply, and Blender does **not** call `check()` for an edit to a CollectionProperty *element* - which is what every row field is. So it landed at whatever unrelated moment `check()` next fired, or never; committing without it silently left a gap.
  Fixed by never adding a row while the dialog is open. The row list may stop short of either end of the chain, `execute` completes it through the new `domain_layout.complete_layout`, and the orphaned stretch is shown as an **adjuster drawn from operator properties** - a grid line above the first row or below the last, with the boundary editable, the chain's own end greyed out, and an editable name. Operator properties cannot be inserted into, so there is nothing for a drag to trip over.
  A debounced timer was tried first and is the wrong shape: a real drag pauses for longer than any sane debounce, so the row landed mid-drag and reintroduced the identical stall (measured: `STALLED at 1  rows: [(1, 1), (2, 66), ...]`). Reverted in 87fb50f. The lesson generalises - **a CollectionProperty row must never be added ahead of a row the user may be dragging, at any time, however it is timed.**
  Guarded by `test_domain_splitter.py::test_complete_layout_*` for the arithmetic (orphaned head, orphaned tail, both ends at once, an interior hole, an already-tiling layout left alone, the degenerate empty layout, no mutation of the caller's list, and the names it invents), plus two foreground scenarios for the interaction, which is the only lane that can reach it since the headless lane never calls the row-element update path at all. `run_ui_scenarios.py::edit_chain_domains_first_start_drag` drags the first Start and asserts it does not stall, that no row is inserted mid-drag, that the head adjuster appears with the right range and drives the boundary both ways, and that a name typed into it reaches the created domain. `::edit_chain_domains_last_end_drag` is the mirror for the tail. Both commit through the live instance's `execute()` rather than `layout_json`, which is taken literally and would prove nothing about the completion, and each runs on its **own** chain: they are the only committing scenarios and the undo scenarios below assume the first chain's domain ordering.
  Both scenarios read `item_id`/`parent_id` into plain values before committing, because `build_outliner_hierarchy` rebuilds `scene.outliner_items` and every `bpy_struct` into it goes stale - the tail scenario failed with `KeyError: ''` until it did.
  Verified red pre-fix: `AssertionError: the drag stalled: rows[0].start reached 1, expected 13`.

- **Sizing a domain ghosts everything else in the viewport, and the ghosting is always undone.**
  Residue numbers alone are a poor way to choose a domain boundary, so while a range is being edited the geometry-nodes residue range is driven live (the same technique `split_domain_popup` uses) and everything except the domain being sized is ghosted - the rest of the chain, the rest of the protein, and every other visible molecule. Only an object with no Style material to swap falls back to being hidden.
  The chain itself stays whole: the domain under the cursor is drawn solid, in the color its dialog row carries (its own color until the user picks one - there used to be a fixed gold `HIGHLIGHT_COLOR`, replaced when the rows grew editable color swatches); its neighbours are shown at the ranges the pending layout gives them but ghosted. Isolating the one domain alone left it floating with nothing to judge a boundary against; ghosting everything around it gives the boundary something to be a boundary *of*.
  Ghosting swaps a material *pointer* on the Style node rather than dialling alpha down in place: every domain of a molecule shares `MN Default`, so editing alpha on it would ghost the whole scene.
  What is swapped in is a **copy of the domain's own material** with its alpha lowered, not a material of our own. The first attempt built a stand-in from scratch - an Attribute node reading `Color` into a fresh Principled BSDF - which reproduced every domain's color correctly and so looked right in the node graph and in an F12 render, but rendered **effectively opaque in the Material Preview viewport at any alpha**: MolecularNodes shades through its own group node reading the *instancer*, and the stand-in does not reproduce it. Copying the real material changes exactly one thing.
  The copies are swapped back out and deleted when the preview ends, so nothing survives the dialog.
  **Per-surface alpha compounds, and on this geometry it compounds to nothing.** A space-filling chain stacks ~20 sphere surfaces along any view ray and each one blends again, so a ghost at alpha 0.2 still rendered at 68% of its opaque brightness - visibly flat, but not visibly *behind*, which is what "I still don't see it" meant. `show_transparent_back = False` (draw only the surface nearest the camera) is the load-bearing setting: it alone takes the same chain from 68% to 42%, and 0.1 alpha on top lands at 25%. Percentages are mean per-pixel distance from the viewport background over the opaque render's silhouette, measured in a live Material Preview viewport.
  Judge this effect in a **live viewport**, never an F12 render: the isolation uses `hide_viewport`, which Cycles and EEVEE renders ignore, and a from-scratch ghost that renders translucent under F12 can still render opaque in the viewport.
  **Most rows in this dialog have no object.** A chain imports as a *single* domain, so the ordinary way in - open the splitter on a chain, set the count to 3, drag - leaves one row backed by a real object and two backed by nothing; the domains a layout describes are created on OK, long after the preview must draw them. Previewing only the rows that already had objects meant the common path had nothing to ghost at all. Rows without objects are now given throwaway copies of a real chain object (`PB Splitter Preview N`), deleted on restore.
  A copied node group keeps its *group nodes* pointing at the original's sub-trees, so a stand-in shares its `Color Common` tree with the object it was copied from. That makes the tree shared, which is exactly the case this module refuses to write color into - costing the highlight on the stand-in **and** on the real domain. The color tree is copied too.
  Every other test in this file splits the chain up front, which hands the preview a full set of objects and hides all of this; `::test_a_chain_that_was_never_split_still_gets_ghosted_context` is the one that exercises the real entry path.
  This is the only part of the dialog that touches the scene *before* the user confirms, so a leak is highly visible - the user would be left looking at a scene missing most of its contents, or at a molecule the dialog silently repainted. The bookkeeping therefore lives on the scene, not the operator instance, so a preview left behind by a dialog that died without closing can be cleared by the next `invoke`; `execute` and `cancel` both restore.
  Guarded by `test_domain_splitter.py::test_preview_ghosts_the_rest_of_the_scene_and_restores_it_afterwards` (ground truth is the visibility flags, material names and node ranges captured *before* previewing - it imports a second protein so "everything" provably includes other molecules - and it also asserts a second preview call does not re-capture the previewed state as the original), `::test_preview_ghosts_the_chain_and_keeps_the_sized_domain_solid` (materials and colors read straight off the node graph, never through the splitter's own accessors), `::test_preview_paints_row_colors_and_restores_the_real_ones`, `::test_the_ghost_is_a_copy_of_the_domains_own_material` (asserts the ghost's node types and links match the real material's, which is the only assertion that catches the opaque-stand-in failure - one about color or about which material is assigned passes straight through it), `::test_a_new_row_gets_its_own_stand_in_and_leaves_the_real_domains_alone` and `::test_restoring_a_preview_that_was_never_started_is_harmless`.
  Note for future work here: Blender does **not** expose a plain (non-RNA) class attribute through an operator *instance* inside a property update callback - `instance.suspended` raises AttributeError even with `suspended = False` on the class - so the dialog's re-entrancy guard and deferred-layout state are module-level, not class attributes.

- **Re-ranging a domain silently repainted it with a fresh random color.**
  `_setup_domain_network` looked its color node up by tree name `== "Color Common"`, but the first setup renames that tree to `Color Common_<domain_id>` to make it unique - so every later re-range found nothing, added a *second* color node (name-collided to "Color Common.001", and wired in place of the first), rolled a fresh golden-ratio color for it, and overwrote `domain.color`. Every boundary nudge in the Domain Splitter recolored both domains at the boundary. Two same-shaped exact-match bugs rode along: `update_domain_color` and the splitter's `_color_sockets` matched the *node* name `== "Color Common"`, so once the ".001" node existed, color writes silently did nothing.
  Fixed by matching the tree name and node name by prefix (`startswith("Color Common")`) in all three places.
  Guarded by `test_domain_splitter.py::test_a_layout_without_colors_leaves_the_domains_colors_alone` (color read through the link that actually feeds Set Color, so it keeps reading truth whatever the node is called); verified red pre-fix with the exact signature - a color-free boundary nudge changed the Head domain's rendered color.

- **The Domain Maker panel has been removed.**
  It offered Split, Merge and "Edit Domains...", all of which the Domain Splitter does in one place, reached from the pencil button on any chain row in the Protein Outliner. Keeping a second, weaker route to the same model edits was the source of its own bugs - it once drew an entire unreachable block wired to two operator ids that do not exist anywhere (`proteinblender.update_domain_range`, `proteinblender.delete_domain`), which only never raised in front of a user because the branch could not be reached.
  Removed with it: `panels/domain_maker_panel.py`, its `PROTEINBLENDER_PT_domain_maker` registration, and the write-only `Scene.domain_maker_start` / `domain_maker_end` properties (nothing ever read their value - the Protein Outliner's selection handler wrote them and no one consumed them).
  Deliberately *kept*: `PROTEINBLENDER_OT_split_domain_popup` and `PROTEINBLENDER_OT_merge_domains`. Both lose their only UI caller, but the popup is the split entrypoint the whole suite goes through (mandated by `test_repository_contracts.py`) and both remain scriptable and covered; deleting them would have meant deleting live coverage to justify deleting code.

- **Renaming a domain never survived an outliner rebuild, and chains had no rename at all.**
  `build_outliner_hierarchy` unconditionally reset every non-copy DOMAIN row name to `"Residues N-M"`, clobbering any name set via the (UI-less) `rename_domain` operator - so renaming appeared not to work. Chains were regenerated from `auth_chain_id_map` with no custom-name store.
  Fixed by: preserving a user-set domain name in the rebuild (only auto-generated `Residues N-M` / `Chain X` / blank names are normalised); adding a persistent `MoleculeListItem.chain_custom_names` JSON store consulted during the rebuild; generalising `proteinblender.rename_domain` to rename chains too (explicit `target_item_id` + `item_type`); and exposing a Rename (pencil) button on CHAIN and DOMAIN rows in the Protein Outliner.
  Guarded by `test_rename_chain_domain.py` (chain rename persists across rebuild, blank restores the default, domain rename persists on the wrapper) and the existing `test_domains.py::test_rename_domain_updates_wrapper_and_list_item`.
  Relatedly, a split domain's default outliner name now names both the chain and the range ("Chain A: Residues 1-50") instead of the bare "Residues 1-50". The rebuild normalises any auto-generated form (bare residues, "Chain X", "Chain X: N-M") to this canonical name while still preserving a user rename. Guarded by `test_domains.py::test_split_domain_default_name_includes_chain_and_residues`.

- **Linkers were unmakeable on puppets whose chains had been split (and a domain deleted), and defaulted to a residue that didn't exist.**
  Reported (Blender 5.2): with a puppet built from chains that were split then had one domain deleted, the Add Linker endpoint dropdown listed the split parent chain (Chain A / Chain B) *and* its domain; picking the chain gave "Valid range 1-999" and every create failed with "Could not find residue". Several coupled causes in `linkers/linker_operators.py`:
    - `_build_chain_items_for_puppet` only expanded a chain into its domains at >= 2 domain children; after deleting a sibling piece a split chain had one child, so it listed the parent chain - whose object the split had deleted, so it resolved to no residues. Fixed to expand on >= 1 domain child (a split chain never lists itself; unsplit chains still list as chains).
    - `get_residue_range_for_item` read res_id off the domain's shared whole-molecule mesh and reported the parent chain's span (1-141) instead of the domain's (51-198). Fixed to read the range from the domain model. `get_chain_letter_for_item` likewise now reads the chain letter from the model (the "Chain A: Residues …" display name parsed to "A:").
    - The endpoint residue defaulted to a hard-coded 1. Fixed with endpoint update callbacks + an invoke that snap the residue to the endpoint's first real residue, plus an execute retry that falls back to it instead of erroring.
  Guarded by `test_linker_split_domains.py` (endpoint list offers domains not split chains; domain range is the domain's own; a linker created with no residues lands on a real residue and is valid).
  Follow-up: the endpoint dropdown also listed each domain twice when a puppet's membership held both a split chain AND its domains (selecting the chain cascades to its domain rows), producing duplicate enum identifiers. `_build_chain_items_for_puppet` now de-duplicates by endpoint id. Guarded by `test_linker_split_domains.py::test_endpoint_list_has_no_duplicate_domains`.

- **Random Coil is now the default linker behaviour, and the Coil Width slider actually works.**
  Reported: Gravity is irrelevant at this scale; Random Coil is the realistic default, but was too spring-like and its Coil Width slider did nothing. `compute_random_coil_points` accepted `coil_width` but never used it. Fixed by scaling the coil cycle count inversely with `coil_width` (wider loops -> fewer coils), defaulting the behaviour to `RANDOM_COIL` and the width to a looser 0.06 (across the add/edit operators and the linker PG). Aesthetic tuning is deliberately left to the now-live slider.
  Guarded by `test_linker_split_domains.py::test_new_linker_defaults_to_random_coil` and `::test_coil_width_actually_changes_the_coil`.
  Follow-up on the coil shape (three reported defects): the discrete-kink generator that preceded this made every kink the same size (a uniform "EKG" ripple), let the coil erupt at the domain surface when the endpoints were close (its straight lead-in was a *parametric* margin that collapsed to nothing in world space as the chord shrank), and flipped the whole coil abruptly when one domain was orbited around the other (the perpendicular frame was `direction x Z` with a hard branch near vertical - a full 90 deg jump in one update). Replaced with a smooth value-noise meander: independent smoothstep value noise on each of the two perpendicular axes (wanders in full 3D, never a flat repeating wave), interior nodes kept off-axis with varied magnitudes (`COIL_NODE_MIN_MAG`) so every loop is a different size and there are no straight mid-coil runs, a squared-smootherstep window (`COIL_END_TAPER`) that zeroes the offset at both ends regardless of endpoint distance, and loop count from residues x Coil Width only (`WAVES_PER_RESIDUE`/`MIN_WAVES`/`MAX_WAVES`) so it is constant during a drag and the shape morphs instead of popping. The perpendicular frame is now parallel-transported from the previous update via an in-memory per-linker cache (`_coil_frame_cache`, keyed by uid, cleared on delete/unregister), so orbiting swings the coil smoothly through vertical; `compute_random_coil_points` stays deterministic when called without a `frame_key` (the pure/test path). Guarded by `tests/unit/test_linker_geometry.py::test_random_coil_shape_is_smooth_and_taper_bounded`, `::test_random_coil_loops_vary_in_size`, `::test_coil_frame_is_continuous_through_vertical`, and `::test_random_coil_leaves_endpoints_straight` (plus the existing endpoint/arc-length, taut-is-straight, deterministic, and never-doubles-back cases).

- **Guard: editing an invalid linker back to a valid residue re-attaches it.**
  Reported (Blender 5.2) as a linker that stayed detached after being fixed. On the current code the edit path restores `is_valid` (the coil-width property callback re-runs `update_linker_curve` once endpoints are valid), so the fixed linker follows movement again - this could not be reproduced as a live defect, and the test exists to keep that behaviour from regressing.
  Guarded by `test_linker_edit_reattach_regression.py::test_editing_invalid_linker_reattaches_and_follows_movement` (drive a linker invalid, edit it back keeping every appearance param identical, then assert it re-snaps to a moved endpoint through the real frame-change handler).

- **Keyframing a DNA bend deformer at a frame other than the playhead recorded the pre-drag position.**
  Reported as "moving the deformers works great, but keyframes don't seem to be recorded".
  `create_keyframe.execute` moved the playhead to the dialog's target frame *before* reading the values to key.
  That frame change re-evaluates animation, which wipes any edit with no keyframe behind it - so dragging a bend control node and then typing a later frame into the dialog keyed the node's *old* position, the two keyframes were identical, and the strand never moved.
  Fixed with `utils.animation.capture_unkeyed_edits` / `restore_unkeyed_edits`: any animated value that differs from its own F-curve at the current frame is a pending user edit and is carried across the frame change. Applies to every keyframe target (puppet controllers and members, DNA bend rigs, membrane holes and lattice `co_deform`), not just DNA.
  Guarded by `test_keyframes.py::test_create_keyframe_at_a_later_frame_keeps_the_dragged_deformer` (ground truth is the constant the test drags the node to; verified red pre-fix - frame 60 keyed x=0.0 instead of 0.15).

- **Re-editing a DNA strand silently deleted its bend animation.**
  Same report. The strand's edit dialog rebuilds the molecule on OK, and `reattach_after_rebuild` recreates the control-node Empties from scratch, so every F-curve keyed against the old strand object and old nodes was destroyed.
  The bend *curve* survives the rebuild as the same object and keeps its keys, so `get_keyframe_frames` still listed the frames - the Animate panel showed keyframes that no longer animated anything, which is what made this read as "not recorded" rather than "deleted".
  Fixed with `bender.capture_bend_animation` / `restore_bend_animation`: the strand's and each node's action is held (with a fake user) across the rebuild and re-bound afterwards, matching nodes by bezier-point order and binding the action slot explicitly when the 4.4+ slotted-action auto-bind comes up empty.
  Guarded by `test_keyframes.py::test_re_editing_a_dna_strand_preserves_its_bend_animation` (verified red pre-fix - the rebuilt node had no keyframes at all).

- **Membrane head / tail lipid colors never reached the membrane.**
  Reported: "changing the lipid colors in the membrane can be buggy (if you change representations, change colors, repeat) especially when trying to change the color of head domains. This doesn't seem to work for me."
  `color_head` and `color_tail` were the only membrane properties declared without an `update=_sync_to_active_membrane` callback, so setting them left the value in the scene props and never touched the membrane or its shared materials.
  Two consequences: no live preview (every other membrane control previews as you drag it), and - because the pick lived nowhere but the props - the object->props msgbus sync that fires on any active-object change replaced it with the membrane's stale stored color. Every in-dialog button (Add Hole, Edit Deformation, Select Hole) changes the active object, so touching one after picking a color silently reverted the pick, and OK then re-applied the old value. That is the "change representations, change colors, repeat" path.
  Fixed by giving both props the same `update` callback as the rest.
  Guarded by `test_membrane.py::test_head_and_tail_colors_write_through_to_the_active_membrane` (asserts the Principled BSDF base color on the shared material, against a color constant the test picks) and `::test_head_color_survives_an_in_dialog_action` (builds with an explicit baseline color so the resync has something to clobber, and asserts the setup baseline so the case cannot pass vacuously). Both verified red pre-fix.

- **Creating a second membrane reshaped the first.**
  Reported (tester, alpha 1.2.3): "I wanted to build two membranes 1 sheet and 1 hemisphere. I can create the first one no problem but when I go to create the second different one it changes my first one to whatever I am making in the second one so i end up with two sheet membranes".
  Create New Membrane and Edit Membrane draw the same scene props, and every one of them writes through to "the relevant membrane" as it changes - the active one, or failing that the only one in the scene.
  In Create there is no membrane for a change to belong to, but straight after a build the active membrane is the one just built, so choosing a shape for the second rebuilt the first before OK was pressed.
  Fixed by making the Create dialog a *draft* (`membrane_props.begin_new_membrane_draft`, called from `build_membrane.invoke`): while it is open the props reach no membrane.
  OK ends the draft and builds; cancel ends it and puts the props back as they were, because the same form is drawn by Adjust Last Operation and a change there applies every field - a leftover draft would have delivered the abandoned shape with the next slider touched.
  `helpers.build_membrane` opens a draft too: without it the helper's overrides were edits to the previous membrane, so every two-membrane test was quietly running the bug.
  Guarded by `test_membrane.py::test_choosing_a_shape_for_a_new_membrane_leaves_the_built_one_alone` and `::test_cancelling_a_new_membrane_does_not_leak_into_the_built_one` (ground truth is the depth-to-width ratio of the base mesh's own vertices: 0 for a sheet, 0.5 for a hemisphere, 1 for a sphere), and end to end by `--scenario membrane`, a foreground run through the real dialog: hemisphere, OK, reopen, choose Sheet, OK, then a cancelled Sphere and an edit.
  Verified red pre-fix in the real window (`{'Membrane_001': 0.0}` with the dialog still open on Sheet), and each headless test red with its own guard disabled.

- **Edit Membrane reported a new size and resized nothing.**
  Found while reproducing the entry above.
  The live write-through recorded the typed width / height / radius on the membrane (`pb_mem_width` ...) without rebuilding the mesh, and OK decided whether to resize by comparing the props against that record - which by then already held the new value.
  So OK compared the new width with itself, skipped the resize, and reported "Updated Membrane_001: 40.0 x 20.0 nm" over a patch still 20 nm wide.
  Fixed in `apply_props_to_membrane`, which now rebuilds the mesh and lattice whenever the size it is about to record differs from the one recorded, so the record cannot run ahead of the geometry; `_update_existing_membrane`, the second copy of the resize, is gone.
  Guarded by `test_membrane.py::test_editing_a_membranes_width_resizes_it` (base-mesh X and Y extents against the width asked for) and by the last steps of `--scenario membrane` (a hemisphere's radius raised in the open dialog, the sheet beside it unchanged).
  Verified red pre-fix (`2.0 == 4.0`).

- **Nothing could be imported or built while a membrane's deformer was in edit mode.**
  Reported: "I can't seem to download a protein after creating and editing a membrane."
  `membrane_edit_deform` parks the user in Lattice edit mode by design so they can drag deformation points. MolecularNodes appends its style node groups with `bpy.ops.wm.append` and the builders call `bpy.ops.object.select_all`, neither of which polls outside Object mode, so protein import died with "context is incorrect" and no molecule appeared. The DNA builder and a second membrane build failed identically - the add-on put the user in the one state where its own creation paths could not run.
  Fixed with `utils.blender_utils.ensure_object_mode`, called at the top of `create_molecule_from_id`, `import_molecule_from_file`, `build_dna.execute` and `build_membrane.execute`. Fixing it at the creation sites covers every edit mode, not just the membrane lattice.
  Guarded by `test_membrane.py::test_import_protein_works_after_editing_membrane_deformation` and `::test_builders_work_after_editing_membrane_deformation` (ground truth is the molecule registry plus real Blender objects with vertices). Both verified red pre-fix with the real `bpy.ops.wm.append.poll() failed` signature.

- **The hole operators failed - and half-completed - from Lattice edit mode.**
  The same root cause as the import/builder regression above, in three places that fix missed. `membrane_add_hole`, `membrane_remove_hole` and `membrane_select_hole` all finish by calling `bpy.ops.object.select_all`, which does not poll outside Object mode, while `membrane_edit_deform` parks the user in Lattice edit mode by design. `build_membrane` and the importers got `ensure_object_mode` in the earlier fix; these three did not.
  Add Hole was the worst: it created the hole object, linked it, parented it, resynced the cache and rebuilt the GN hole assignments, and only then hit `select_all` and raised. Measured from edit mode: `holes_before=1`, `RuntimeError`, `holes_after=2`. So the user saw a red error and reasonably concluded nothing happened, while a hole silently existed in the scene - a half-completed operator rather than a clean failure, on the exact path a membrane tutorial walks (shape the deformer, then add a pore).
  Fixed by calling `utils.blender_utils.ensure_object_mode` at the top of all three `execute` methods.
  Guarded by `test_membrane.py::test_hole_operators_work_from_lattice_edit_mode`, which drives all three from `EDIT_LATTICE` and asserts on hole counts it tracks itself plus whether the controller object exists in `bpy.data` - never on the operators' own return values alone. Verified red pre-fix via `git stash push -- membrane_operators.py`, with the real `bpy.ops.object.select_all.poll() failed` signature.

- **The DNA builder's Length field did nothing.**
  Reported: "using the 'length' feature doesn't seem to work? I tried changing it to 100 and no change, but copying/pasting the random 50 so that there was 100 bp worked."
  `sequence_length` was the only builder field declared without an `update` callback. It was read solely by the randomize-arrows operator, so typing a number into Length left `sequence` - and therefore the built strand - exactly as it was. The control looked like it set the length and silently didn't; the reporter worked around it by pasting the sequence twice, and only later found the arrows.
  Fixed by giving the field an update callback that resizes the sequence in place: grow by appending bases from the type's alphabet, shrink by truncating, so nudging 50 -> 51 does not discard the sequence you already have (the arrows still reroll outright). Guarded to Length (`RANDOM`) mode so it can never rewrite a sequence typed in Sequence mode.
  `input_mode` also gained a callback that points Length at the sequence's real length on switching into Length mode. Without it the field could sit on a stale default (50) beside a 12-base sequence, and typing 50 would be a no-op write that Blender never fires an update for - the same silent failure, reachable a second way.
  Guarded by four tests in `test_dna.py`: `::test_setting_length_resizes_the_sequence`, `::test_length_change_builds_a_strand_of_that_length` (end to end, asserts the built strand's `pb_sequence`), `::test_length_respects_the_rna_alphabet`, and `::test_switching_to_length_mode_shows_the_real_length`. Ground truth is the integer the test asks for, never a length read back from the code that sets it. All four verified red on the pre-fix module via `git stash push -- dna_props.py` (`Length=100 left the sequence at 50 bases`). `::test_length_does_not_clobber_a_typed_sequence` passes both before and after - it guards the fix from over-reaching into Sequence mode.

- **Overlapping membrane force fields carved a phantom hole, ignoring Z.** A
  protein lifted far above the sheet still bored a hole straight down, at any
  height, as long as it overlapped in XY. It was NOT the per-field Z-attenuation
  (a *single* field correctly closes its hole once its centre clears the sheet by
  its radius). The cause was the multi-field combiner in
  `membrane_geometry._compute_sdf_displacement`: it formed the combined
  penetration as `smin_sdf = -ln(Σ w_i)/α` (log-sum-exp), which is biased below
  the true minimum by `ln(N)/α`. N fields stacked at the same XY, each already
  Z-attenuated to radius 0 (so `sdf_i ≈ dist_flat`, and `≈ 0` for lipids right
  under the shared centre), summed to `total_w ≈ N` and produced `ln(N)/α`
  (~0.69 BU for N=4 at α=2) of penetration - a hole conjured from overlap with no
  field actually reaching the membrane. Enabling the force field on a whole
  protein AND each of its chains (the toggle sets the flag on all of them) stacks
  exactly such fields. Fixed by replacing the penetration with the
  softmax-weighted mean `smin_sdf = Σ(w_i·sdf_i)/Σ w_i`, which is bounded by the
  individual sdfs (`min ≤ smin ≤ max`), so out-of-reach fields carve nothing and
  a single field is unchanged (weights cancel). `GN_TREE_VERSION` 34 -> 35.
  Guarded by
  `test_membrane.py::test_stacked_force_fields_do_not_carve_a_hole_from_afar`
  (verified red pre-fix: four fields 50 nm above the sheet carved it completely,
  341 -> 0 lipids), which also asserts the field still carves when embedded.
  Root-caused live over the BlenderMCP socket against the user's actual scene,
  where the field was enabled on the molecule plus all three chains.

- **Morphing a membrane made the lipids flicker violently, so membranes could
  not be animated.** Reported as "it redraws/resets the lipids when the shape
  deforms" - which is exactly right. The Lattice modifier sits *before* the GN
  modifier, so `_build_membrane_gn_tree` fed the already-deformed mesh straight
  into Distribute Points on Faces. Poisson-disk sampling is a function of the
  triangle geometry, so moving a single lattice point re-sampled the entire
  sheet: over a 10-frame lattice bulge the lipid count drifted 1240 -> 1267 and
  each lipid teleported across the membrane every frame (max per-lipid step
  4.70 BU on a 4 BU grid). The lipids weren't flickering, they were being
  replaced. Fixed by scattering on the mesh's REST shape, which is
  frame-invariant: the deformed position and normal are captured on the mesh
  point domain, Set Position flattens the mesh back to `rest_position`,
  Distribute runs on that, and the resulting points are immediately pushed onto
  the live surface with the captured deformed position (Distribute propagates
  anonymous attributes onto the points, barycentrically interpolated). Doing the
  remap right after Distribute means every downstream `Input Position` - the
  half-thickness offset, the hole/force-field SDF pushers, the six wobble
  channels - still reads real deformed coordinates and needed no change. Max
  per-lipid step dropped to 0.027 BU. Two things that are not optional: the
  captured *deformed* normal must replace `dist.outputs["Normal"]` for the tilt
  and bilayer offset (on a domed sheet the rest normal measures 0.0000
  off-vertical against the true 0.4152, so every lipid would stand bolt upright
  on a curve), and the `rest_position` read is wrapped in an Exists switch
  falling back to the live position - without it, a membrane whose object lacks
  `add_rest_position_attribute` collapses to a point and renders ZERO lipids
  (measured). `add_rest_position_attribute` is set per-object by
  `membrane_operators._enable_rest_position`, on build and again in
  `reapply_membrane_settings` so older .blend files pick it up on load; it is a
  native Object property and survives save/load (verified). Consequence by
  design: lipid count is fixed by the rest area, so stretching spreads the
  lipids apart rather than spawning new ones - which is how a bilayer under
  tension behaves, and the only pop-free option. `GN_TREE_VERSION` 35 -> 36.
  Guarded by `test_membrane.py::test_lipids_keep_their_identity_while_the_membrane_morphs`
  (verified red pre-fix with the exact signature above) and
  `::test_morphed_membrane_lipids_follow_the_deformed_surface`, which guards the
  obvious wrong fix - leaving the lipids frozen on the rest shape - and was
  already green pre-fix. Both measure the depsgraph instance list (what actually
  renders) against a dome the test itself authors, so the expected value never
  comes from the node tree. Removing only the object flag reproduces the
  original signature exactly, so each half of the fix is independently covered.
  Green on Blender 5.0, 5.1 and 5.2.

- **Lipids snapped 180 degrees about their own axis while a membrane morphed.**
  Reported as "a superfast flip, almost like they are going from a negative
  angle to a positive and they flip at a specific angle value" - which is
  exactly the shape of the defect. The per-instance rotation came from
  `AlignRotationToVector` with `pivot_axis = "AUTO"`, which derives the azimuth
  frame from its own input vector and swaps to a different pivot as that input
  crosses a critical direction. v9 had already hit this and worked around it by
  feeding the *un-perturbed* normal, so the node's input stopped moving - a fix
  that only held while the surface was rigid. v36 (morphable membranes) put a
  slowly-swinging normal back into it and the flip returned. Measured over a
  20-frame lattice bulge: the lipid's long axis tracked the surface smoothly at
  1.59 deg/frame while its SPIN about that axis jumped 179.91 deg in a single
  frame - the lipid never tumbled, it snapped about its own axis, which is why
  it looked instantaneous and hit only the few lipids whose normal crossed the
  critical direction. Fixed by replacing the node with `AxesToRotation`, which
  takes the azimuth reference as an explicit input instead of guessing one; the
  reference is `normalize(cross(rest_normal, helper))` built from the REST
  normal, so it is constant in time by construction and the only time-varying
  input left is the primary axis. A flip is therefore impossible rather than
  merely unlikely. `helper` picks world X or Y by which is less parallel to the
  rest normal - a branch that is safe precisely because it reads a per-lipid
  constant and so cannot flip mid-animation. Tilt behaviour is untouched (max
  step identical at 1.59 deg before and after). `GN_TREE_VERSION` 36 -> 37.
  Guarded by `test_membrane.py::test_lipids_do_not_flip_about_their_own_axis_during_a_morph`
  (FLAT and SPHERE), which asserts a lipid's total rotation between adjacent
  frames cannot greatly exceed how far its long axis actually tilted - both
  measured from the rendered instance matrices, so neither side comes from the
  node tree - plus a tilt floor so it cannot pass on a frozen scene. Verified
  red by reverting *only* the rotation node while keeping v36 (179.93 deg flat,
  179.22 deg sphere); stashing the whole file instead passes vacuously, because
  without v36 the lipids have no stable identity to compare across frames.

- **The v37 flip fix moved the singularity instead of removing it.**
  Found by driving the live Blender past the gentle domes the v37 tests use.
  v37 fed `AxesToRotation` a secondary axis built from the REST normal, on the
  reasoning that a frame-invariant reference cannot flip. That reasoning is
  incomplete: `AxesToRotation` projects the secondary onto the plane
  perpendicular to the primary, and the projection collapses when the two go
  parallel. The rest normal never moves - but the DEFORMED normal (the primary)
  swings onto it once a lipid tilts ~90 degrees from rest *in the direction of
  the reference*, and the lipid then snaps 180 degrees about its own axis. Same
  user-visible symptom v37 was meant to end, and "a specific angle value" is
  literally 90 degrees from rest. Measured on a flat sheet folded 120 degrees
  about X: 178.98 deg of total rotation in one frame against 19.13 deg of
  actual tilt, with every culprit lipid sitting 80-90 deg from its rest
  orientation. Fixed by carrying the reference onto the deformed surface with
  the minimal (Rodrigues) rotation that takes the rest normal to the deformed
  normal: `ref' = ref cos + (k x ref) sin + k (k . ref)(1 - cos)` for
  `k = normalize(rest_n x def_n)`. That rotation is rigid and `ref` starts
  perpendicular to the rest normal, so `ref'` is perpendicular to the deformed
  normal *by construction* at every frame - parallel is now impossible rather
  than merely unlikely, which is the property v37 claimed but did not have.
  Both endpoints are safe: at `def_n == rest_n` the cross product is zero and
  Blender's NORMALIZE maps zero to zero rather than NaN, so the sin and
  (1-cos) terms vanish and `ref' = ref`; at `def_n == -rest_n` it degrades to
  `ref' = -ref`, still perpendicular to the normal. The only discontinuity left
  is exactly antipodal, where the sheet has folded fully back on itself and the
  azimuth is undefined for any stateless frame. Tilt behaviour is untouched -
  the per-frame tilt steps are bit-identical before and after across the whole
  fold sweep (2.21 / 6.18 / 15.47 / 38.59 / 156.90 deg), only the spurious spin
  is gone, and on the dome sweep total step now equals tilt step exactly where
  it previously carried a small residual (19.00 vs 18.61 at a 16 BU bulge).
  `GN_TREE_VERSION` 37 -> 38. Guarded by
  `test_membrane.py::test_lipids_do_not_flip_when_a_fold_passes_the_azimuth_reference`,
  verified red pre-fix with exactly the signature above. The test folds about
  **X** deliberately: for a flat membrane the azimuth reference is world Y, so a
  fold about Y keeps the normal permanently perpendicular to the reference and
  cannot expose the defect (measured - a Y fold is clean at every angle even on
  the broken code). It also asserts a >90 deg tilt-from-rest floor, because the
  existing dome tests cannot reach the cliff at all: a radially symmetric bulge
  asymptotes at ~88 deg no matter how hard it is driven (87.71 deg at a 32 BU
  bulge, 2.3 deg short of failure). Green on Blender 5.0, 5.1 and 5.2, and
  re-confirmed against the live windowed Blender across the whole fold sweep
  and on FLAT / SPHERE / HEMISPHERE with `animate_bob` left ON (the headless
  morph tests disable it).

- **A membrane vanished entirely if its `_Group` collection was unlinked, and
  could never come back.** Found while hunting the reported "Reset Deformation
  makes everything disappear" (see the open note below - Reset turned out not to
  be the trigger, but this failure mode matches the symptom exactly). Every
  object a membrane owns - root, lattice, holes - lives in one `<name>_Group`
  collection, so unlinking that one collection makes all of them disappear
  together while the objects stay in `bpy.data`. That is an ordinary user
  accident, not file corruption: deleting the group's row in Blender's own
  outliner unlinks the collection without touching the objects.
  `_ensure_membrane_collection` looked the collection up by name and returned it
  as-is, so nothing ever re-attached it and the membrane could not be recovered
  by re-editing it. Building a *new* membrane that resolved to the same group
  name then failed outright, because the builder selects the root it just
  created and Blender refuses: `Object 'Membrane_001' cannot be selected because
  it is not in View Layer 'ViewLayer'`. Fixed by making the helper ensure the
  collection is *in this scene*, not merely that it exists - it re-links when
  the collection is not reachable from `scene.collection.children_recursive`.
  Reachability rather than direct parentage on purpose: a user who filed the
  group away inside another collection still sees the membrane, and re-linking
  to the scene root would yank it out of the place they put it. The repair is
  reachable from any path that builds or re-applies a membrane, so an already
  stranded membrane heals rather than staying lost. Guarded by
  `test_membrane.py::test_a_membrane_survives_its_group_collection_being_unlinked`,
  verified red pre-fix with exactly the RuntimeError above. Ground truth is
  Blender's own scene graph - membership in `scene.objects` and
  `scene.collection.children` - never the helper under test, and the test
  asserts its own setup actually stranded the membrane so it cannot pass
  vacuously.

- **Reset Deformation silently did nothing in the two cases that matter.**
  Found while investigating a reported "reset makes the membrane disappear",
  which did NOT reproduce (see the open note below) - but two real defects in
  the same operator did. (1) It wrote `lattice.data.points[*].co_deform`
  directly, and Blender holds an authoritative edit-mode copy of a lattice that
  overwrites the datablock on exit, so pressing Reset while *in* deformation
  mode had no effect at all, neither immediately nor after leaving - and edit
  mode is exactly where a user reaches for it. Fixed by dropping to Object
  mode, resetting, and restoring edit mode. (2) On a keyframed lattice the
  reset landed and was then re-asserted by the F-curves on the next depsgraph
  evaluation, so the membrane snapped back the instant the frame changed.
  Harmless while lattices were static; a lie once v36 made lattice keyframes
  the way membranes are animated. Fixed by clearing the lattice *data*
  animation as part of the reset (that is where `co_deform` lives), leaving any
  object-level animation on the lattice alone, and reporting what was dropped
  since the operator is undoable. Guarded by
  `test_membrane.py::test_reset_deform_sticks_while_in_edit_mode` and
  `::test_reset_deform_clears_lattice_keyframes`, both verified red pre-fix
  ("did not stick" / "keyframes re-asserted the deformation"); ground truth is
  each point's own rest `co`, which the operator never computes.

- **Deformation mode moved out of the Edit Membrane dialog onto the PB
  Outliner row.** Reported as "when I click Edit Deformation on the popup then
  Okay it doesn't let me edit, it takes me out of that mode" - confirmed:
  `build_membrane.execute()` calls `ensure_object_mode()` (it has to; building
  calls `select_all`, which does not poll in an edit mode), so confirming the
  dialog tore the mode straight back down and the lattice could only be reached
  by *dismissing* the dialog instead. The root cause is a category error rather
  than a bug: deformation is a **mode**, and it was being launched from a
  **transient popup**, which cannot host one. Blender offers no way to pin an
  `invoke_props_dialog` open - it closes on OK, Esc and click-away alike - so
  the entry point became a toggle on the membrane's Outliner row, which stays
  on screen and makes entering and leaving the same control.
  `membrane_toggle_deform` resolves its membrane by name (so it works on a row
  that is not the active object), hands the mode over cleanly when a
  *different* membrane is already being deformed, and invokes `edit_deform`
  with `INVOKE_DEFAULT` so the Esc/Enter modal is actually armed - an EXEC call
  would silently skip it. The Edit Deformation button was removed from the
  dialog rather than left as a trap, and the Deformation section was then
  dropped from it entirely (along with the now-dead `show_deform_section`
  property). Reset Deformation moved to the deform banner instead of being
  orphaned - the same dead-operator trap `finish_deform` used to be in - which
  is also the one surface guaranteed to be on screen while the lattice is being
  shaped, and it works from there because Reset now drops out of edit mode,
  resets, and returns. Guarded by
  `test_membrane.py::test_outliner_toggle_enters_and_leaves_deform_mode` and
  `::test_deform_toggle_is_per_membrane` (two membranes: only the one actually
  open may read as active, and toggling the other hands over rather than
  stacking). The row draw itself is not reachable from background pytest, so it
  was smoke-tested in a real GUI in both states.

- **Esc / Enter now leave membrane deformation mode.** Follow-up to the
  one-way-door fix below: a banner button helped, but the mode is entered from
  a popup and worked on in the viewport, so users still had no keystroke out.
  `membrane_edit_deform` now stays resident as a modal operator and owns the
  exit key itself, rather than registering a global keymap item that would
  hijack Esc for every lattice in the file (the add-on registers no keymaps at
  all, and this is not a good place to start). It falls back to the old
  one-shot behaviour whenever a modal handler cannot be attached (headless, no
  window), so the mode is never entered without *some* way back out. The risky
  half is not the exit key but swallowing keys normal lattice editing needs, so
  the per-event decision lives in `deform_modal_step()` - testable without an
  event loop - and everything except an exit-key PRESS returns "pass". A
  running transform sits above this handler in Blender's modal stack, so Esc
  mid-grab is consumed there and cancelling a grab does not drop the user out
  of the mode. Guarded by
  `test_membrane.py::test_esc_and_enter_leave_deform_mode`, which pins the
  whole decision table: the three exit keys, key releases (must not re-fire),
  the stand-down case outside deform mode, and 16 editing/mouse events that
  must pass through.

- **Membrane deformation mode was a one-way door.** Reported as "once you enter
  deformation, there is not an obvious way to exit it". `membrane_edit_deform`
  drops the user into Lattice edit mode from inside a dialog that then closes,
  and `membrane_finish_deform` was registered but drawn nowhere - so the only
  exit was already knowing to press Tab. Fixed with
  `PROTEINBLENDER_PT_membrane_deform_banner`, a `bl_order = -1` panel that polls
  true only in Lattice edit mode on a membrane deformer, plus a status-bar hint
  set on entry. The banner's poll doubles as the cleanup hook for the status
  text, since Blender's own Tab leaves the mode without going through the Finish
  operator. Guarded by
  `test_membrane.py::test_deform_mode_offers_a_visible_way_out` (banner poll
  false before, true while editing, false after Finish).

- **"Set Pivot Last" landed in the centre of the chain, not the C-terminus.**
  A bound metal ion whose atom name is "CA" (a calcium ion - element Ca, e.g.
  the Ca(2+) in actin, 1ATN chain A res 373) was flagged `is_alpha_carbon`,
  because the (locally modified) MolecularNodes `att_is_alpha` matched any atom
  named "CA". The ion sits in the centre of the protein and carries the highest
  res_id in its chain, so "Set Pivot Last" (max-res_id alpha carbon) landed on
  it - dead centre - instead of the real C-terminus (res 372, out at the
  periphery). It also spliced the ion into the cartoon/backbone spline. Fixed in
  `att_is_alpha`: require `struc.filter_amino_acids(array)` as well as the name,
  which drops ions and ligands while keeping modified residues (1ATN's HIC at
  res 73 stays). This is a vendored-MolecularNodes edit; note it for the
  4.2.10 -> 4.5.x sync. Guarded by
  `test_pivot.py::test_calcium_ion_is_not_counted_as_an_alpha_carbon` (reads the
  mesh attributes directly) and
  `::test_set_pivot_last_lands_on_the_terminus_not_the_center` (asserts Last is
  off-centre) - both verified red pre-fix, using ground truth independent of the
  pivot operators' own helpers.

- **A full chain's default pivot landed on its first residue, so "Set Pivot
  First" looked like a no-op.** Select a chain, click Set Pivot First - nothing
  moves, because the pivot is already there. Two independent causes in the
  initial-pivot setup (`molecule_wrapper._create_domain_with_params`): (1) an
  off-by-one - `chain_residue_ranges` can report a chain min of 0, but auto-
  created domains are normalised to start at 1, so the `is_full_chain` test
  failed for such chains and they were pivoted at the start residue instead of
  the centre of mass; (2) `_calculate_center_of_mass` never actually filtered by
  chain - it compared the mesh's integer `chain_id` attribute against a chain
  *letter*, never matched, and fell back to the bounding-box centre of the shared
  full mesh (the same wrong point for every chain). It only appeared to work
  before because it read the *evaluated* mesh, which is masked to one chain, so
  the bbox happened to bound the right atoms. Fixed by normalising the chain min
  the same way domain creation does, and by resolving the chain letter to its
  integer index via `obj["chain_ids"]`; `_calculate_center_of_mass` now reads the
  *raw* mesh (deterministic, unmasked) and returns the true per-chain centroid.
  Guarded by `test_pivot.py::test_full_chain_domain_default_pivot_is_center_of_mass`
  and `::test_first_center_last_move_the_pivot_and_land_correctly` (both verified
  red pre-fix). The alpha-carbon world-position snapshot was re-baselined once:
  import centring now uses the true atom centroid rather than the centroid of the
  style spheres, a small rigid shift of the whole molecule (geometry, overlap and
  rendering are unchanged - the other 19 geometry/render tests still pass).

- **Duplicating a protein and then splitting a chain on the copy moved that
  chain.** The two proteins overlapped perfectly until a chain was split on the
  copy, at which point the split chain jumped (~0.39 units on 1ATN). Two causes,
  both in the copy's *parent* pivot, which is masked out of the render and so was
  invisible until a split created a domain that inherited it: (1) the pivot lives
  as a geometry-nodes modifier input value, which the duplicate operator's
  RNA-property copy loop does not carry, so the copy's parent defaulted to a zero
  pivot; (2) the duplicate then re-centred the copy via `center_protein` *after*
  its domains existed, and `center_protein` moves only the parent, desyncing it
  from the already-placed domains. Fixed by copying the source parent's pivot
  onto the copy (`domain_space.copy_pivot`) and removing the redundant, harmful
  re-center - a duplicate is an exact overlay of the source and needs no
  re-centring. Import is unaffected because it centres the parent *before*
  creating domains, so they are born consistent. Guarded by
  `test_split_domain_regression.py::test_split_on_a_copy_does_not_move_the_split_chain`
  and `::test_parent_pivot_matches_its_domains` (both verified red pre-fix). The
  latter asserts the general invariant - a molecule's parent and its domains must
  render the same atom at the same world position - so the class is caught at its
  source, not only via this one workflow.

- **Every imported molecule rendered nothing.** The pivot's Transform node was
  wired to its own geometry input, so the atoms never entered the tree:
  `Group Input.Atoms` fed nothing and the viewport stayed empty while the
  molecule appeared normally in the PB Outliner. Reported against 1ATN; it
  affected *every* structure and every style. Root cause: `ensure_pivot_input`
  decided which links to move behind the Transform with
  `if link.to_node is not transform`. **Blender returns a fresh `bpy_struct`
  wrapper on every attribute access, so `is` compares Python wrapper identity,
  not node identity** - it was always True, so on any tree where the pivot was
  already wired the Transform's own input was collected as "downstream" and
  relinked to the Transform's own output, clobbering the real source. Fixed by
  comparing node *names* (`bpy_struct` implements `__eq__` for data identity;
  `is` does not). **Never use `is`/`is not` to compare bpy structs.** Guarded by
  the new `test_rendering.py` lane, verified to fail on the pre-fix code (6 of 7
  red).

  **Why 234 passing tests missed it:** every test asserted on raw mesh
  coordinates, pivot maths and world positions - none checked that a node tree
  emits geometry. The obvious check does not work either:
  `bpy.data.meshes.new_from_object` and evaluated `dimensions` both report zero
  for a *healthy* molecule, because the default Style Spheres emits a point
  cloud rather than a mesh. Measuring either way looked identical before and
  after the break. `test_rendering.py` therefore asserts on tree topology (the
  geometry path from Group Input to Group Output, style-independent) plus a real
  Cycles render at 96x96/1 sample counting covered pixels - which cleanly
  separated broken (0 px) from known-good (48 px).

- **Every domain deep-copied the whole molecule's mesh.** `core/domain.py` did
  `self.object.data = parent_obj.data.copy()`, so a domain covering 5% of a
  protein still stored 100% of the atoms - even though it masks itself down to a
  residue range inside geometry nodes, which is what actually makes it render.
  Import auto-creates one domain per chain, so stored atoms scaled as
  `(1 + n_chains) x n_atoms`: measured 5.0x on 4hhb (4558 atoms -> 22798 stored
  across 5 datablocks), and 61x on a 60-chain capsid. The copy existed solely to
  serve pivots: `bpy.ops.object.origin_set` moves an origin by rewriting mesh
  vertices (verified: 100% of 13674 coordinates), which on a shared datablock
  reaches every sharer while only the active object's origin compensates, so the
  siblings jump. Fixed by moving the pivot onto the geometry-nodes modifier
  (`core/domain_space.py`) and then sharing the datablock - now 1.0x. Guarded by
  `test_domain_geometry_invariants.py`, in particular
  `test_setting_a_pivot_never_writes_to_mesh_data` (the precondition; verified to
  fail on the pre-fix code) and `test_pivot_does_not_disturb_sibling_domains`
  (the symptom). **If the pivot ever regresses to mutating mesh data, the mesh
  sharing must be reverted with it** - the two are load-bearing for each other.
  Note `obj.matrix_world @ co` is no longer the local->world mapping for molecule
  objects; use `domain_space.local_to_world`. Coordinates read from an
  *evaluated* object already have the pivot applied and must not be re-mapped.

- **Duplicating a protein aliased the source's GN tree, so deleting the copy
  broke the original.** `MOLECULE_PB_OT_duplicate_protein` rebuilt modifiers by
  assigning every non-readonly RNA property, and `node_group` is a *pointer* —
  the copy's MolecularNodes modifier ended up aimed at the source's tree. That
  tree is per-molecule state (it holds `Domain_Boolean_Join` / `Domain_Final_Not`
  and a mask pair per domain), so both molecules shared one set of masking nodes.
  Deleting the copy ran `MoleculeWrapper.cleanup()`, which tore the Join/NOT out
  of the tree the original still rendered through, leaving the original's parent
  mesh unmasked and drawn on top of its own domain objects — reported as "the
  copy didn't get deleted, and lots of clipping". Fixed by giving the copy a
  private `node_group.copy()`, and stripping the source's per-domain mask nodes
  from it (the duplicate re-creates every domain against the new molecule, so the
  inherited masks are never reused, keep masking after their domain is deleted,
  and burn join input slots). Guarded by `test_proteins.py::`
  `test_duplicate_gives_copy_its_own_node_group`,
  `test_duplicate_does_not_inherit_source_domain_masks` and
  `test_delete_copy_leaves_original_domain_masking_intact` (all verified to fail
  on the pre-fix code). Note `molecule_wrapper._create_domain_mask_nodes` carries
  a self-heal that rebuilds missing infrastructure — it was a workaround for this
  aliasing, and can be revisited now the root cause is gone.

- **Outliner chain-range fallback raised NameError.** `build_outliner_hierarchy`
  resolves a chain's residue range from `idx_to_label_asym_id_map` first and
  `auth_chain_id_map` second, but the second branch tested a bare `chain_mapping`
  that was never bound in the function, so reaching it raised `NameError`. Every
  caller wraps the rebuild in a broad `except`, so the outliner silently failed to
  build instead of surfacing the error. Fixed to read `molecule.auth_chain_id_map`,
  which is what the branch's own comment says. Guarded by
  `test_outliner.py::test_outliner_chain_range_falls_back_to_auth_chain_id_map`
  (verified to fail on the pre-fix code).

- **Failed domain merge crashed with UnboundLocalError.** In
  `PROTEINBLENDER_OT_merge_domains`, `covers_entire_chain` was bound only inside
  `if created_domain_ids:`; the `else` branch reported "Failed to create merged
  domain" and then fell through to `if affected_groups and covers_entire_chain:`.
  Any failed merge whose domains belonged to a puppet raised `UnboundLocalError`.
  Fixed to report and return `{'CANCELLED'}`. Guarded by
  `test_domains.py::test_merge_domains_cancels_cleanly_when_creation_fails`
  (verified to fail on the pre-fix code — note the assertion inspects the printed
  traceback, because Blender surfaces `report({'ERROR'})` as `RuntimeError` either
  way and the message alone cannot distinguish a clean refusal from a crash).

- **Save/load wiped every persisted field but keyframes and poses.**
  `scene_manager._refresh_molecule_ui` preserved only `keyframes` and `poses`,
  then cleared `scene.molecule_list_items` and rebuilt each row writing just
  `identifier` and `object_ptr`. Everything else was reset: `object_name` to
  `""`, both JSON blobs to `"{}"`, `style` back to `cartoon`, the `domains`
  collection and the outliner's chain rows dropped entirely. A panel draw
  triggered the sync, so merely looking at the addon after loading degraded the
  molecule; the next save then persisted the cleared values. Fixed by snapshotting
  and restoring the full persistent field set. Guarded by
  `roundtrip/test_saveload.py::test_saveload_roundtrip`.

- **Domains never reached the .blend.** `_create_domain_with_params` added the
  domain to the runtime `MoleculeWrapper.domains` dict but never mirrored it into
  `MoleculeListItem.domains`, the CollectionProperty Blender actually saves. The
  panel showed domains the file did not contain, so on reload every custom
  color, name, residue range, split and copy was rebuilt from raw chain
  attributes and lost. Fixed by `_mirror_domains_to_property_group`, called at the
  end of each domain CRUD operation. Guarded by
  `roundtrip/test_saveload.py::test_saveload_roundtrip`.

- **Duplicate fabricated a spurious 0-0 domain.** Copying a freshly imported
  protein via the PB Outliner produced a copy whose first chain gained an extra
  degenerate `0-0` domain (read as "Chain A split into two"), because the
  duplicate path copied each domain through `create_domain`
  (`auto_fill_chain=True`) instead of replicating it verbatim. Fixed to call
  `_create_domain_with_params(..., auto_fill_chain=False)`. Guarded by
  `test_proteins.py::test_duplicate_preserves_domain_structure` (verified to
  fail on the pre-fix code).

- **Membrane build crashed on Blender 5.2 (Random Value socket order).** The
  membrane GN builder addressed the Random Value node's float/int Min/Max/Value
  sockets by positional index (`inputs[2]`/`[3]`, `inputs[4]`/`[5]`,
  `outputs[1]`/`[2]`). Blender 5.2 reordered them (a `NodeSocketInt` now sits at
  index 2), so building any membrane raised
  `TypeError: NodeSocketInt.default_value expected an int type, not float` and
  every membrane operation failed. Fixed by addressing those sockets by
  identity (name + `.type`) via `_socket_by_type`, which is stable across all of
  Blender 5.x. Guarded by all of `test_membrane.py` (10 tests build a membrane;
  verified to fail on the pre-fix code on 5.2 and pass after).

- **`molecule.create_domain` crashed on a partial chain range.**
  `MoleculeWrapper.create_domain` returns a **list** of ids (the requested
  domain plus any auto-filled fillers), but the operator treated it as a single
  id — `if domain_id in molecule.domains:` hashed the list and raised
  `TypeError` on any partial-range domain. Fixed in `domain_operators.py` by
  normalizing the return and focusing the first (requested) id. Guarded by
  `test_domains.py::test_create_custom_range_domain`.

- **`molecule.update_domain_color` crashed, then dropped the color.** It read
  `scene.domain_color`, which is never registered (only `scene.temp_domain_color`
  is), raising `AttributeError`; and it stored the live operator RNA-property
  array, which reverts to the operator default once `execute()` returns. Fixed
  in `domain_operators.py` to read `scene.temp_domain_color` and snapshot the
  color to a plain tuple before applying it. Guarded by
  `test_domains.py::test_update_domain_color_operator_applies_color`.

- **A headless Blender hung forever building the UI workspace.** Every leg of
  the nightly artifact job (ubuntu, windows, macos) printed add-on registration
  and then went silent until the 45-minute job timeout killed it; the lane had
  never once passed in CI.
  Root cause: `ProteinWorkspaceManager` rearranges editors with
  `workspace.duplicate`, `screen.area_close` and `screen.area_split`. Those are
  UI operators that complete via the window event loop, and `blender
  --background` has no event loop, so `bpy.ops.screen.area_close()` in
  `_reduce_to_main_viewport` never returns and spins at 100% CPU. Reached on
  startup through the `create_workspace_on_load` load_post handler, which is why
  Blender wedged before it ever ran the `--python` script - no watchdog inside
  that script could observe it, and Blender's crash handler swallows SIGABRT.
  Located by running the lane against a headless Linux Blender and profiling
  with py-spy: 790 of 798 samples in that one stack. It terminates on Windows,
  which is why local runs never showed it.
  Fixed by no-opping both public entry points of `ProteinWorkspaceManager` when
  `bpy.app.background` is set. Guarded by
  `test_workspace_background.py` (asserts the guard, not the symptom: a hang
  cannot be asserted on without wedging the suite, so the UI entry points are
  replaced with something that raises; verified red pre-fix).

- **`build.py` reported a missing module instead of the real install failure.**
  The nightly's ubuntu leg died in 32s with `ModuleNotFoundError: No module
  named 'tomlkit'`. Root cause: the import-time bootstrap ran `pip install
  tomlkit` into a system Python whose `dist-packages` the CI user cannot write
  (EACCES), and `run_python` called `subprocess.run` without `check=True`, so
  that exit status was discarded and the failed re-import became the visible
  error. Fixed by retrying into the user site directory and failing loudly with
  pip's own output. `check=True` matters beyond the bootstrap: `run_python`
  drives `pip download` for the whole release wheel matrix, so a swallowed
  failure let `update_toml_whls` write a manifest from whatever wheels landed -
  a partial dependency set shipping as a complete release. Guarded by
  `test_build_tooling.py` (verified red pre-fix).

- **Deleting a protein's last chain/domain left an empty protein behind.**
  The trash can on a chain or domain row deleted only that chain's domains, so
  removing the last one left a PROTEIN row with nothing under it - plus its
  wrapper, its Blender object and everything built on it (puppets, poses,
  keyframes, linkers) still holding on to a protein the user had emptied.
  Two older leaks sat behind it. A puppet whose members were all deleted was
  dropped silently by the outliner rebuild rather than through
  `delete_puppet`, so the Protein Pose Library kept listing its poses. And
  `delete_domain` stripped only the *chain* row from puppet memberships -
  never the deleted domain's own id, and via a `"{mol}_chain_{letter}"` string
  that never matched the index-keyed rows anyway - so a puppet built on a
  single domain went stale the same way. Every route now goes through
  `delete_molecule_cascade` / `delete_molecule_if_empty` /
  `prune_emptied_puppets`, the same cascade the protein row's own Delete uses,
  and the confirmation dialog says the whole protein is about to go. The
  Domain Splitter, which empties a chain transiently while re-laying it out,
  deliberately does not go through this. Guarded by
  `test_delete_last_chain_deletes_protein.py` (verified red pre-fix, green on
  Blender 5.0/5.1/5.2).

- **Biological assemblies could not be built from a `.pdb` file at all.**
  Two defects in the embedded MolecularNodes, both on the PDB side only.
  `PDBAssemblyParser.get_transformations` returned `(chain_ids, matrix)`
  tuples while its only consumer, `utils.array_quaternions_from_dict`, indexes
  them as dicts by `chain_ids`/`matrix`/`pdb_model_num`, so building raised
  `TypeError: list indices must be integers or slices, not str`.
  `CIFAssemblyParser` already returned dicts, so the two implementations of
  one abstract interface disagreed about what that interface was - and the
  `AssemblyParser` docstring still documented the tuple neither consumer
  accepted. Behind it sat a worse one: a chain set was sliced up to the start
  of the next one, sweeping in the blank separator line `REMARK 350` writes
  between BIOMOLECULE blocks, and `_parse_transformations` requires exactly
  three lines per transformation - so every assembly except the file's *last*
  raised `Invalid number of transformation vectors`. 4hhb hid this by having
  only one assembly. Both parsers now return the documented dict, the slice
  keeps only `BIOMT` records, and the download default moved to mmCIF (legacy
  PDB cannot express a large assembly: 99,999 atom serials, 62 chain ids).
  Guarded by `test_biological_assembly.py`, whose expected transforms come
  from the fixture's own `REMARK 350` text rather than from the parser
  (verified red pre-fix, green on Blender 5.0/5.1/5.2).

- **An assembly built on the molecule object alone would be invisible.**
  A ProteinBlender import creates one object per domain on top of the molecule
  object, all sharing one mesh, and the molecule object draws only the atoms
  *no* domain covers - which after a normal import is none of them. Rendering
  it in isolation produces zero covered pixels. MolecularNodes' own
  `assembly_insert` targets the molecule object, so reusing it directly would
  have produced a perfectly correct assembly that never appeared on screen,
  and every node-graph assertion about it would still have passed.
  `core.assembly` therefore wires the assembly node into every domain object
  as well. Guarded by `test_assembly_build.py`, which counts the instances the
  depsgraph places per domain object against the operator count in
  `REMARK 350` and separately asserts that rendered coverage increases;
  both were confirmed to fail when the node is wired into the molecule object
  only (green on Blender 5.0/5.1/5.2).

- **A cancelled Realize Copies destroyed the assembly it refused to realize.**
  Reachable from the UI in two clicks: cut an assembly down until only the
  original is left, then press Realize Copies. There was nothing to realize,
  so the operator reported as much and returned CANCELLED - but
  `realize_copies` had already called `clear_assembly` unconditionally on the
  way out, so the build still on screen was silently thrown away. A cancelled
  operator has to leave the scene as it found it. The teardown now happens
  only when copies were actually created. Guarded by
  `test_symmetry_realize_cutaway.py::test_realizing_nothing_leaves_the_assembly_alone`,
  plus an end-to-end test of the cutaway-then-realize sequence that surfaced
  it. Found by driving the panel in a live Blender session; no headless test
  covered the combination.

- **mmCIF assembly matrices carried uninitialised memory.**
  `pdbx._extract_matrices` allocated with `np.empty` and filled only rows 0-2,
  so the homogeneous bottom row was whatever happened to be in that memory -
  a downloaded 1ubq came back with `[1.5e-312, 1.1e-312, 1.5e-312,
  1.1e-312]` instead of `[0, 0, 0, 1]`. Nothing validates that row, and the
  damage surfaced far away: an identity operator no longer compared equal to
  the identity, so a *monomer* reported symmetry and put a Symmetry panel on
  screen whose Build button placed one identity copy and appeared to do
  nothing. Switching the download default to mmCIF made this the primary
  path. Both extractors now start from the identity. Guarded by
  `test_biological_assembly.py::test_mmcif_matrices_do_not_leak_uninitialised_memory`,
  which poisons `np.empty` with NaN to make the defect deterministic - a
  plain assertion on the bottom row is *not* reliably red, because a fresh
  `np.empty` often does come back looking like a valid matrix, which is
  precisely what let this ship. Found by driving the live GUI, not by the
  suite.

- **Assembly copies landed on top of each other instead of forming the assembly.**
  The copies were built with MolecularNodes' assembly node, which splits the
  structure into per-chain *centred* instances before transforming. Centring
  discards where each chain sits relative to the crystallographic origin -
  the exact thing a BIOMT operator is defined against - so the copies rotated
  about each chain's own centroid and piled up on the original: correct in
  number, wrong in space. For 4ins assembly 3, consecutive copies sat 0.0095
  apart where the operators put them 0.303 apart, a factor of 32.
  Neither the copy-count test nor the render-coverage test can see this: both
  pass with the copies stacked. ProteinBlender now applies each operator as a
  placement of the whole structure in the deposited frame, which is what
  ChimeraX's `sym` does. The translation carries a `R @ pivot - pivot`
  correction because the node tree has already shifted geometry by `-pivot`
  before our node sees it. Guarded by
  `test_assembly_build.py::test_copies_land_where_the_operators_put_them`,
  which takes chain A's centroid from the fixture's own ATOM records and
  asserts where the copies' *atoms* land - not where instance origins land,
  which is governed by the mass-weighted pivot and is right for the wrong
  reason. Found by driving the live GUI; verified red at 0.0095 pre-fix.

- **The Symmetry panel would never have appeared in a real session.**
  It resolved the active protein through `scene.selected_molecule_id`, which
  reads like the obvious accessor but is written by nothing except the rename
  operator - import does not set it. The panel therefore polled False forever
  while its tests passed, because those tests assigned the property by hand
  before polling. Fixed by `scene_manager.resolve_active_molecule_id`, which
  falls back from that property to the active `molecule_list_items` row and
  then to the manager's own `active_molecule`. The test helper no longer sets
  the property at all, so every panel/operator test now exercises the path a
  plain import leaves behind (verified red pre-fix: the poll, enum and
  no-argument operator tests all failed).

- **A protein whose chains are named with digits imported already split, and
  every chain-level action hit its neighbour too.**
  Reported: 1CD3 (the phiX174 procapsid, chains 1, 2, 3, 4, B, F, G) showed
  four chains split into two domains each straight after import, before the
  user had split anything.
  Cause: `chain_utils.chain_match_tokens` reconciled the outliner's chain
  *index* ("1") with the author chain *id* a domain stores ("B") by returning
  both forms and matching a domain against either. That only works while the
  two namespaces are disjoint, and digit chain ids collapse them: index 1 is
  chain "2", but "1" is also chain "1", so every numeric chain row collected
  its neighbour's domain as well. The trash can on chain "2" deleted chain "1"
  with it, and copy/recolor/select reached just as wide.
  Fixed by resolving instead of guessing: `chain_author_id` (digit = index,
  the convention every outliner row and `_create_domain_with_params` uses),
  `chain_index_token` (its inverse, for rows keyed by index) and
  `domain_chain_author_id` (digit = author id, the convention a *domain*
  stores), with `domain_in_chain` resolving both sides before comparing.
  `chain_match_tokens` is gone, and neither resolver invents an identity by
  alphabet math for an id the molecule's own maps do not know.
  The same ambiguity had a geometry half: `_calculate_center_of_mass` and
  `_find_residue_alpha_carbon_pos` each built a *set* of plausible chain
  indices (digit-as-index plus label lookup plus `chr(65 + idx)` both ways),
  so chain "1"'s centre of mass was averaged over chains "1" and "2" and every
  numeric chain's whole-chain domain pivoted between itself and its
  neighbour - measured at 0.12 world units off, on chains 0.25 apart. Both now
  resolve to the single index through `chain_utils.object_chain_index`, which
  reads the object's own `chain_ids` label list first and returns None rather
  than guessing.
  Guarded by `test_numeric_chain_ids.py` (rows unsplit on import, each row
  resolving to exactly its own chain's single domain, each whole-chain pivot
  on its own chain's alpha-carbon centroid, and deleting chain "2" leaving the
  other six) with the chain ids parsed out of `1cd3.pdb` as text and the
  centroid taken from raw mesh attributes, plus `test_chain_utils.py`'s
  resolver unit tests; all verified red pre-fix (four split rows, "Deleted
  chain 1 and 2 domain(s)", and the 0.12 pivot offset).

- **Opening local structure files** (GitHub #19, 2026-10-03).
  Reported: "I can import PDB files from the internet, but I cannot open local files."
  The Import Local File button itself worked on the stable 1.1.0 and on alpha (Blender 5.1 and 5.2, `.pdb`, `.cif`, `.mmcif`, `.mmCIF`, `.PDB`, `.ent`, `.pdbN`, `.gz`, CRLF, no element column, blank chain id), so the report could not be reproduced as a failing button.
  Two real defects made local files look unopenable, both reproduced first.
  Dragging a file onto Blender did nothing (`wm.drop_import_file` returned CANCELLED), because the only drop handler lived in MolecularNodes' own import classes, which ProteinBlender does not register, and File > Import had no entry.
  Importing the same file twice replaced the first protein's wrapper in the manager (one wrapper, two list rows with one identifier, two objects), so the first copy could no longer be edited or deleted correctly.
  `docs/import.md` also described controls that do not exist ("Import from File" section, "folder icon", "Fetch from PDB").
  Fixed with a `MOLECULE_FH_import_structure` file handler, a File > Import entry, multi-file support (`directory` + `files`) on `molecule.import_local`, and `ProteinBlenderScene.free_identifier` (`1ubq`, then `1ubq_002`); an explicit `identifier_override` that is already loaded, or given with several files, is now an error rather than a silent replace.
  Code review of the fix added three hardenings, each with a test verified red on the unhardened code: a failed finalize now rolls back the registered wrapper (otherwise every retry was renamed around a stale entry), the handler claims `.pdb1`-`.pdb30`, and "Multiple models" is `SKIP_SAVE` so one import's choice is not remembered for the next.
  Blender matches a file handler by final extension only, so `.pdb.gz` drops are intentionally not claimed, and it silently cuts `bl_file_extensions` at about 255 characters (a `.pdb99` entry stopped matching), so the list is capped at 234.
  Guarded by `test_local_file_import.py` (27 cases: two imports keep two independent proteins and deleting one leaves the other, explicit-id collision and override with several files, failed-import rollback and retry, multi-file and bad-file-among-good, drops of every extension family including `.pdb12`, `.pdb30` and the last claimed suffix, the chains of a dropped 4HHB read from the PDB text, unrelated drops left alone, `poll_drop` in and out of a file browser, handler/browser extension agreement, the menu entry appearing exactly once across re-registration), and by `--scenario local-import`, a foreground run (180 steps) through the drawn panel button, the real file browser (its listing, choosing a file, setting Multiple models, pressing Import, the same file again, multi-select), File > Import, and drops on the viewport and Properties editor.
- **A filament's Nodes field did nothing** (2026-10-12).
  Raising Nodes in Edit Assembly's Bend section and pressing OK left the path with the three control nodes it was built with, on actin and on a microtubule alike.
  The field only set a scene number; an unlabelled tick beside it was the thing that applied it, and nothing said so.
  Reproduced in a real window first (`--scenario filament-nodes`): Ctrl+click the field, type 6, Enter, and count the Empties hooked to the bend curve - red with `the path has (3, 3, 3) nodes, hooks and points, not 6`.
  Fixed by making the field the control: `bend_nodes` on the dialog reads the count off the edited filament's path and writes it straight back through `molecule.set_filament_bend_nodes` with an undo step of its own, and the tick is gone.
  A keyframed path keeps its count, so the field is greyed out there with a line saying why rather than snapping back unexplained.
  Guarded by the scenario on Blender 5.0, 5.1 and 5.2 (typed 6, the field's arrow to 7, OK keeps it, one Undo per change, reopening shows 7 and changes nothing, keyframed path locked) and by `test_filament_builder.py::test_the_nodes_field_*` and `::test_a_bend_added_afterwards_starts_with_the_nodes_last_chosen` headless.

- **Changing a bent filament's node count swung it off its path** (2026-10-19).
  With the Arc, S-curve and Coil shapes gone, a filament is shaped only by dragging its nodes, and on a path whose middle node was dragged 200 A sideways, raising Nodes from 3 to 7 moved subunits by 28 A on actin and 33 A on a microtubule.
  The path itself barely changed (2.4 A at most, 0.3 A of length); the resampler took its opening direction from the first short stretch of the flattened curve, 1.8 degrees off the handle, and a filament laid out from its first subunit turns with that.
  Reproduced headless by dragging the middle node 200 A sideways and changing the count (`test_the_nodes_field_gives_the_path_that_many_nodes`, red at 28-33 A against its old 10 A bound).
  Fixed in `bend_rig.resample_curve_arc_length`: the end tangents come exactly from the old curve's handles, interior tangents from a centred difference, and each segment's handle reaches are a least-squares fit to the old path with the tangents fixed (Schneider 1990) rather than 0.3 of the spacing.
  Subunits now move 0.2 A on actin after a 100 A drag and 4.3 A on the dragged microtubule; the test's bound is 5 A (a tube's dimers stand 112 A out from the path), and `test_bend_rig.py` holds the opening tangent to 0.01 degrees and every sample to 0.5% of the length.

- **A duplicated protein lost its chain names** (2026-10-26).
  `duplicate_molecule` registered the copy without a molecule-list row, and chain renames live on that row (`chain_custom_names`).
  So every copy - Duplicate and Realize Copies alike - showed "Chain A" whatever its source was called, and a rename on the copy had nowhere to go.
  The copy now gets its own row carrying the source's names.
  `test_filament_subunits.py::test_realized_tubulin_dimers_keep_their_chain_names` was red before the fix (`['Chain A', 'Chain B']`).

- **The test harness leaked new assembly controls between tests** (2026-10-26).
  `H.reset_scene()` unset the assembly builder's scene controls from a hand-written list, so the new `pb_symmetry_shrink_plus/minus` survived from `test_filament_ends.py` into `test_filament_builder.py`, which then built tubes with ends missing (5 failures that passed alone).
  The reset now reads the controls from `SYMMETRY_SETTINGS`, the list the builder itself uses.

- **A subunit highlight outlived its filament** (2026-10-26, caught before release).
  Highlights were kept by the filament object's name, so a filament deleted while a subunit was lit lit the same subunit on the next filament built under that name; in the suite it showed as four `test_filament_ends.py` failures after `test_filament_colors.py`, each one copy short.
  They are now kept by the object's `session_uid`, which Blender never reuses in a session.
  `test_filament_colors.py::test_a_highlight_does_not_pass_to_a_new_filament_of_the_same_name` was red before the fix (`(9, 1) == (10, 0)`).

- **The daily site and extension-index publish failed for eleven days** (2026-11-01).
  `publish-extension.yml` ran on `ubuntu-latest`, and `ruby/setup-ruby` needs a Ruby prebuilt for that exact image; when `ubuntu-latest` became 26.04 on 2026-10-20 there was no 3.1.7 build for it, so every run failed until one appeared on 2026-10-31.
  The job is now pinned to `ubuntu-26.04`.
  `test_repository_contracts.py::test_jobs_that_install_prebuilt_ruby_pin_their_runner_image` was red before the fix.

- **A broken dependency made the add-on vanish without a word** (2026-11-01, reported after an alpha update).
  Blender deletes `bl_info` from an extension's module before calling `register()`, and the missing-dependencies `register()` read `bl_info['name']`, so it raised NameError and Blender dropped the add-on: no tab, no popup.
  The fallback now registers a ProteinBlender sidebar panel that names the failing import and offers **Retry Install**.
  `test_dependency_fallback.py::test_broken_dependencies_still_register_and_say_why` was red before the fix (`NameError: name 'bl_info' is not defined`); the same NameError was reproduced end to end by installing the built zip in an isolated Blender 5.2 profile and removing biotite from its `.local` site-packages.

- **The dependency error popup crashed Blender** (2026-11-01).
  `_show_error_popup` called `popup_menu` while the add-on was still importing; in a background session that is an access violation, and at an interactive startup there is no window, so the message was lost.
  Messages are now logged at once and shown from a timer once a window exists (never in background mode).
  Every `test_dependency_fallback.py` case that reaches the installer died with `Windows fatal exception: access violation` in `popup_menu` before the fix.

- **A healthy start suppressed the next day's dependency repair** (2026-11-01).
  Every successful start refreshed the same 24-hour timestamp that a failed install used, so dependencies that broke within a day of a good start were never repaired and the log claimed "an install was attempted recently".
  The record now holds repair attempts only and is cleared when the packages import.
  `test_dependency_fallback.py::test_a_healthy_start_does_not_hold_back_a_later_repair` was red before the fix (`assert []`); `test_a_failed_repair_is_not_retried_on_every_start` keeps the back-off and `test_retry_runs_a_repair_even_inside_the_back_off` covers the panel's button.

- **Splitting a filament's chain collapsed it to one monomer** (2026-11-01).
  A split replaces the chain's object with one object per piece, and the assembly node that draws the copies stayed behind on the deleted object.
  The wrapper now carries the assembly (copies, settings and keys) across the delete and rebuilds it on each new piece, including the Domain Splitter and merge paths that delete objects directly.
  `test_filament_chain_split.py` (4 tests) was red before the fix: each piece drew 1 copy instead of 10.

- **Setting a pivot on a filament moved its subunits** (2026-11-01).
  Each copy was placed from a pivot stored with it at build time, so a pivot set later left every copy but the first standing somewhere else.
  `domain_space.set_pivot_local` now rewrites the stored pivot.
  `test_filament_chain_split.py::test_moving_a_filament_chain_pivot_moves_none_of_its_subunits` was red before the fix.

- **B-factor motion broke a ribbon into fragments** (2026-11-01).
  The ribbon judged backbone gaps by C-alpha distance on the jiggling atoms, so neighbours drifting past the cutoff cut chain A of 1atn into short pieces that changed every frame; the cartoon had been fixed for this, the ribbon had not.
  The ribbon now shares the cartoon's continuous backbone, whose gap test reads the unjiggled positions.
  `test_thermal_ribbon.py` (3 tests) was red before the fix: 48 of 48 frames lost a quarter (1x) to 70% (5x) of the ribbon.

- **A puppet's pose and keyframes ignored its filament's bend and subunit count** (2026-11-01).
  A pose stored only chain transforms, and a filament's shape is its bend rig and the numbers its copies are placed from, so two poses of an actin puppet (straight and bent, or 10 and 14 subunits) applied to the same shape and keyed nothing.
  Poses now keep each held filament's rig and numbers, Apply Pose restores them after the chains, and Create Keyframe on a puppet keys them with its pose.
  `test_filament_poses.py` (3 tests) was red with the filament carry switched off (`assert 14 == 10`).

- **B-factor motion could only be set on a whole protein** (2026-11-02).
  The toggle lived on the protein dialog and switched every chain at once.
  It now sits in the Visual Set-up block of the protein, Edit Chain and Edit Domain dialogs, each setting only the objects its row draws, with a note when only some parts move; split pieces keep the motion of the piece they replace, and copies take their original's.
  `test_thermal_per_chain.py` (6 tests); the split and copy cases were red with the inheritance switched off.

- **Remembered split state could leak into a later domain** (2026-11-02).
  What deleted domain objects carried (a filament's build) stayed remembered after the split that deleted them, so a domain made later, such as a copy, could pick it up.
  It is now forgotten when the split, merge or Domain Splitter edit ends.
  `test_thermal_per_chain.py::test_a_copy_moves_like_its_original_not_like_an_earlier_split`.

- **Edit Domain on a whole-chain domain showed a magenta surface** (2026-11-02).
  A domain with no outliner row of its own seeded the dialog from nothing, so it showed the field defaults and an empty name as if they were the domain's.
  It now seeds from the domain's object and name; verified by GUI screenshot (dialog seeding runs only in a windowed Blender).

- **A membrane test failed after the sphere-morph test ran first** (2026-11-02, test isolation).
  The scene reset left `membrane_builder_props` alone, so the sphere shape from `test_lipids_do_not_flip_about_their_own_axis_during_a_morph[SPHERE]` turned the next test's 40 x 40 sheet into a 15 A sphere with the protein outside it.
  `helpers.reset_scene` now restores the membrane settings as it does the import settings.

- **Alpha 1.2.5 was published but the alpha channel kept offering 1.2.4** (2026-11-03).
  Two causes.
  A publish run started by a docs push read the Releases API before 1.2.5 existed, finished after the release's own run, and replaced gh-pages with the older index; the workflow now has a `publish-pages` concurrency group, so runs queue instead of overlapping.
  The run dispatched to repair it then died with "Disk quota exceeded": `generate_index.py` kept every release's zips on disk until the end, about 1 GB more per release; it now deletes each zip as soon as it is hashed and its manifest read.
  `test_repository_contracts.py::test_workflows_that_deploy_gh_pages_never_overlap` and `::test_index_generator_keeps_one_release_zip_on_disk_at_a_time` were red before the fix.

- **A protein's pencil failed when its chains or domains wore different styles** (2026-11-03).
  The dialog seeded its style dropdown with an empty identifier, which Blender treats as a heading, so `invoke` raised `enum "" not found`.
  Mixed styles now seed a real "Multiple" item that applies nothing until a style is chosen.
  `test_visual_edit_dialogs.py::test_protein_pencil_opens_when_its_chains_differ_in_style` and `::test_chain_pencil_opens_when_its_domains_differ_in_style` run the registered `load_visual_state` against real operator properties; the UI lane's "mixed-style protein pencil" step invokes it in a window and picks Spheres. Both were red with the reported traceback.
  The UI lane also closes the pencil with Escape three ways (untouched, after picking Spheres, reopened): each time the dialog lets go of itself and its seed, untouched leaves the chains' different styles alone, a picked style stays (edits apply live; Escape does not roll back), and reopening seeds the style now worn. The filament lane does the same on the filament's pencil.

- **A puppet made from 1STM's assembly put its controller off the copies' centre** (2026-11-03).
  The centre came from `bound_box`, which ignores geometry-nodes instances, so it was the asymmetric unit's box rather than the 60-copy shell.
  It now comes from the evaluated instances (`core/evaluated_bounds.py`), with exact sphere reach under rotation and non-uniform scale.
  `test_puppet_center.py` compares the controller with the evaluated atom box (moved, turned and stretched); it was 33-41% of the diagonal off before the fix. A hand-computed sphere case pins the bounds maths.

- **Linkers could not end on a Morphset's chains** (2026-11-03).
  The endpoint list stopped at the Morphset row, and a linker end read the Basis shape, so it stayed behind as the morph played.
  `test_morph_linkers.py` builds a ChimeraX-like 2BBN morph, links chains A and B and checks each end against the alpha carbon Blender draws at several frames and after the puppet moves and turns; the `morph_linkers` roundtrip repeats it after a fresh-process reopen and checks the sources come back where the puppet carried them.

- **A linker between Morphset chains did not survive the Morphset's life** (2026-11-09).
  Remove Morphset left the linker pointing at rows that were gone, with its curve still in the scene; deleting the source protein removed the linker although the Morphset (and its chains, as copies) stays; dragging a morphing chain neither moved its linker end nor was held back at the linker's reach, because the handler watched the hidden source object.
  Removing a Morphset now moves its linkers onto the chains it gives back and removes only those whose chain is gone; the source's deletion stops at the Morphset; the handler watches the output the user drags.
  `test_morph_linker_lifecycle.py` (5 checks against the alpha carbons Blender draws) was red before the fix; the `morph_linkers` roundtrip now also removes the Morphset in the reopened file and checks the linker ends on the revealed chains' drawn atoms.
  Undo of these steps is not covered headless (`ed.undo` does not poll in background mode).

- **Render Animation drew every linker where the scene was left, not where each frame put it** (2026-11-09).
  Linkers are rebuilt in a frame-change handler that read the original objects' `matrix_world` and a morph's shape-key values, which only the viewport keeps in step with the frame; a render evaluates frames in its own depsgraph.
  The handler now reads transforms and shape-key values from the render's depsgraph, and Blender re-evaluates the frame before rendering it.
  `test_linker_render_animation.py` compares Render Animation's image of frame 49 with a still render after jumping to frame 49, for a linker between keyed plain chains and one between morphing chains: 557 and 389 pixels differed before the fix, none after.
  The residue lookup behind it is also vectorised (a whole-attribute read instead of a per-atom Python loop): `update_linker_curve` on a 20-state 2BBN morph went from 10.2 ms to 5.2 ms, and no longer grows with atom count in Python.

- **Filament subunits could not be hidden, and only painted rows had a swatch** (requested 2026-11-03).
  Each Subunits row now has an eye and a swatch at its right; the eye drops the copy in the node tree (`pb_hidden`), and the swatch paints that subunit alone, then hands over to its keyable `pb_filament.colors` entry.
  `test_filament_colors.py` judges which copy went by the copies' order from the pointed end read off the structure, including painted, grown, shrunk-and-restored, microtubule and pre-existing builds; Realize Copies keeps hidden copies hidden (both realize branches) and the PB Outliner eye shows them again. All were red before the fix (realize drew 10 of 10 actins with one hidden).
  The `bent_filament` roundtrip checks a hidden subunit stays hidden after a fresh-process reopen and returns where it stood; the filament UI lane clicks the real eye, checks the swatch hand-over and presses I over it.
  It also clicks the swatch to open Blender's own color picker (seen as a screenshot change of 40,000-odd pixels around the swatch), presses Escape, and checks the color, and the list of painted subunits, did not change; on a painted swatch twice and on an unpainted one, which must not become painted by a cancelled picker.

- **The Cytoskeleton Subunits Strength slider is gone** (requested 2026-11-03: "Take strength out but make sure color of individual actin (etc.) are keyframable").
  Stored and keyed strengths still play back (`test_a_keyed_strength_fades_a_subunit_back`, the `bent_filament` roundtrip); the UI lane checks the panel no longer draws it and was red before.

- **A morph saved from ChimeraX would not import, and the error named a choice that does not exist** (2026-11-03).
  The error asked for "Conformations"; the dialog says "States for Morphsets". The file browser's side panel also cut "Multiple models" to "Multiple mod...".
  `test_local_file_import.py::test_a_morph_file_names_the_choices_that_import_it` reads the labels from the operator's RNA; the local-import UI lane checks the options draw as a heading and full-width choices that fit the panel. Both were red before the fix.
  The browser's confirm button, cut to "Import Local Structu...", now reads "Import Structure": the UI lane checks the registered name and the open browser's button title, and screenshots it.
  The UI lane also picks an option and presses Cancel (nothing imports, the browser closes), then reopens the browser and checks it starts from "Detect from file" again.

- **Importing with "States for Morphsets" still left the user to press Create Morphset** (reported 2026-11-03).
  The explicit choice now makes the Morphset of every chain on import, in the same undo step; Detect from file (an NMR ensemble) and PDB-ID imports make none, as before.
  `test_local_file_import.py::test_choosing_states_for_morphsets_makes_the_morphset` checks the model count and chain letters read from the file text; it was red before the fix (`expected one Morphset, got []`).

- **Foreground UI runs overwrote the developer's session-recovery file** (2026-11-08).
  A windowed Blender saves `quit.blend` to its temp, the system Temp, on quit.
  `run_ui_tests.py` now gives each run a private temp, refuses to start unless a headless probe of the same Blender reports it, and fails a run that saves recovery elsewhere; `tests/unit/test_ui_runner_temp.py`.

- **One save/load builder's verifier note failed every builder after it** (2026-11-08).
  `bent_filament` records the subunit it hid in `scene["pb_rt_hidden_subunit"]`; `reset_scene` did not clear scene custom properties, so the next builders' files carried it and their verifiers looked for a filament that was not there (22 `StopIteration` failures per Blender version).
  `reset_scene` now clears `pb_rt_*`, the note names its molecule, and the verifier fails with "leaked" if that molecule is missing.
  `test_saveload.py::test_a_builders_verifier_notes_do_not_reach_the_next_scene` builds the filament, scrubs, builds `domains` and reopens it; it was red before the fix.

- **A realized filament's hidden and painted subunits reached later assemblies** (2026-11-09).
  Realize Copies handed each copy its color and visibility but left the filament's subunit list behind, so a ring built afterwards on the original or a realized copy came up with a copy missing or painted, and no Subunits list to undo it.
  Realize now clears the list, its keys and its hidden subunits from the filament and every protein it made.
  `test_filament_colors.py::test_a_realized_filament_hands_on_no_hidden_or_painted_subunits` was red before the fix (5 of 6 copies drawn).

- **Pressing I over the Subunits panel's color field keyed something that repainted the wrong subunits** (2026-11-09).
  Played back, the keyed field set itself each frame and painted whatever was selected then.
  The field is no longer animatable; a subunit's color is keyed on the subunit (Create Keyframe, or I over its row's swatch).
  The scene-level Strength property, whose slider was removed on 2026-11-03, is gone too; stored and keyed strengths still play back.
  `test_filament_colors.py::test_pressing_i_over_the_panels_color_field_keys_nothing_that_repaints` was red before the fix.

- **The local-import UI lane crashed Blender 5.1.0** (2026-11-09).
  A scripted `screen.screenshot` while a file browser window is open, then Import closing it, crashes 5.1.0 in the NVIDIA OpenGL driver (`nvoglv64.dll`); Blender's own OBJ importer crashes the same way, so it is not the add-on's.
  The lane skips that one screenshot on 5.1 and now runs to the end there.

- **The style dropdown offered "Multiple" as a choice when every part agreed** (2026-11-09).
  Picking it applied nothing while the list said it was chosen.
  It is now listed only while the item's parts wear different styles, and leaves the list once a real style makes them agree.
  `test_visual_edit_dialogs.py::test_the_dropdown_offers_multiple_only_while_the_parts_disagree` was red before the fix; the settable values are found by assigning them, since Blender does not list a dynamic enum's items through RNA.

- **A Subunits row put its eye before its swatch, unlike every PB Outliner row** (2026-11-09).
  It now draws the swatch, then the eye at the right edge; the filament UI lane walks the row from the right and fails unless the eye comes first from that edge.
  The lane then points at the middle of the eye before pressing it, since a press goes to the button under the mouse and the walk ends on the swatch.

- **The assembly-conformations UI lane could pass only on Blender 5.2** (2026-11-09).
  It found the dialog's dropdowns by Ctrl+C, which copies nothing from a dropdown before 5.2, so on 5.0 and 5.1 it walked the whole dialog and failed (alpha too).
  It now marks the dialog's own settings with `ui.reset_default_button.poll()` where `context.property` is None, and maps them in order onto the dialog's introspected layout, failing if the counts disagree.
  The UI harness also writes its report with `repr` for values JSON cannot hold and quits Blender even if writing fails, so a step returning an odd value can no longer hang a lane.

- **The dependency repair tried to replace Blender's own numpy** (2026-11-09).
  A tester's Windows install (Blender 5.2) stopped before Blender unpacked the bundled wheels, and the repair then ran `pip install --force-reinstall numpy`, which fails on Windows because Blender has numpy's DLLs loaded ("Error installing 'numpy'"); it also force-reinstalled scipy with its dependencies and reloaded numpy in the running Blender.
  numpy is no longer on the repair's list, every forced reinstall carries `--no-deps`, and every command that resolves dependencies is constrained to the numpy Blender has loaded.
  `test_dependency_fallback.py::test_a_windows_repair_never_reinstalls_blenders_numpy` checks the recorded pip commands against pip's own flags; it was red with the reported numpy install.

- **Undo of a states import and of removing a Morphset that a linker joins had no window-level check** (2026-11-09).
  The local-import UI lane now imports a file as "States for Morphsets", checks the Morphset was made, and presses Ctrl+Z once: the protein and its Morphset both go.
  The new `morph-linkers` UI lane removes a Morphset joined by a linker, then Ctrl+Z brings both back with the linker on the drawn alpha carbons, and Ctrl+Shift+Z leaves the linker on the returned chains.

- **A ChimeraX morph failed to import unless States for Morphsets was found and chosen** (2026-11-10).
  Importing the reported `morph.pdb` on Blender 5.2 by Import Local File and by dropping it failed: Detect from file refused a file whose models say nothing ("This file has several models and does not say what they are"), and a drop offered nowhere to choose.
  Detect from file now reads such a file as states and makes its Morphset, as States for Morphsets does; `conformation_library.models_say_nothing` reads only its MODEL/EXPDTA or `exptl`/`pdbx_PDB_model_num` records with the rule Detect from file applies, so NMR ensembles keep no Morphset and `.pdb1` files stay copies.
  `test_local_file_import.py::test_a_morph_imports_as_states_with_its_morphset_untold` (.pdb, .pdb.gz, .cif) was red with the reported error; `::test_files_whose_models_say_what_they_are_keep_their_reading` keeps NMR ensembles and a chosen Assembly copies as they were.
  The local-import UI lane presses Enter on the morph with nothing chosen and gets the Morphset (red before), clicks Assembly copies in the side panel with real clicks and gets copies, and drops the morph for a Morphset.

- **Dragging in a subunit's color wheel left the filament its old look until the picker closed** (2026-11-10).
  Pointing at a Cytoskeleton Subunits row lights its subunit yellow, and the highlight is drawn instead of the subunit's color; Blender keeps naming the swatch as the button under the mouse while its picker is open, so every color picked stayed hidden under the yellow until the picker closed.
  A row's swatch no longer lights the highlight (its name, checkbox and eye still do).
  The filament UI lane opens a painted subunit's picker, finds the color wheel in the screenshot, drags to two hues and checks the subunit's drawn tint matches each color mid-drag, then that Esc restores it; it was red with the yellow highlight drawn over the picked color.

- **Moving a split chain's cut dropped every copy of the assembly but one** (reported 2026-11-10, 1STM capsid).
  `update_domain_range` re-ran `_setup_domain_network`, which clears every link in the domain's tree and rewires only the base chain, so the assembly node (and any hide or tint stage) was orphaned and deleted; it now retargets the wired "Select Res ID Range" node in place.
  `test_assembly_chain_split.py::test_moving_the_cut_keeps_every_copy_of_both_pieces` counts every drawn chain B C-alpha against the mmCIF (each of residues 17-157 exactly 12 times, at 12 places); it was red with each residue drawn once.
- **Duplicate and Realize Copies drew every copied domain in a default color** (reported 2026-11-10: "I also lost the colors I applied").
  `_copy_domain_color` copied only a "Custom Combine Color" node, the Visual Set-up picker's; a color set from an outliner swatch lives on "Color Common". The copy now reads whatever feeds the source's Set Color (`visual_style.drawn_color`, moved from the Domain Splitter) and writes it with `update_domain_color`; chain copies do the same.
  `test_realizing_a_split_chain_keeps_both_pieces_and_their_colors` reads the drawn `Color` of every copy; it was red with the pieces back on their default colors.
- **Copies of a split chain stood ~30 A off their source** (2026-11-16, found by the assembly-split UI screenshot).
  A split gives each piece its own pivot; `duplicate_molecule` copied the transform but not the pivot, and `_create_domain_copy` left the default one, so Duplicate, Realize Copies as proteins and Realize Copies as chain copies all scattered a split chain.
  Duplicate now copies the pivot with the transform; a chain copy adopts its source's pivot without moving (`domain_space.adopt_pivot`).
  `test_a_duplicate_of_a_split_protein_stands_exactly_on_it` (34.4 A before), the realize tests' no-atom-moves check, and `test_realizing_part_of_a_protein_keeps_a_split_chain_in_place_and_color` (1STM assembly 4) were red, green after.
- **Deleting a domain left its atoms on screen with no row** (reported 2026-11-10: "entire Chain B will be removed from the list, although they still appear in the viewport").
  The protein object draws every atom no domain covers, and deleting a domain removed its mask; the user's delete (`molecule.delete_domain`, and `molecule.delete_chain`) now keeps the mask under a `Removed_` name (`MoleculeWrapper.remove_domain_from_scene`), so the atoms go and stay gone in a duplicate and after reopening, while a re-layout still hands residues back.
  `test_deleting_a_piece_takes_its_atoms_off_the_screen[protein|assembly]` and `test_deleted_atoms_stay_gone_after_reopening_and_in_a_duplicate` were red with the deleted piece still drawn.
  The `assembly-split` UI lane (`tests/ui/run_assembly_split_scenarios.py`) walks the whole reported path in a real window: split and re-cut chain B, paint it, press the protein pencil on mixed styles, Realize Copies, press a copy's pencil and open the Domain Splitter on the copy's chain B.
- **A linker between two chains of a morph came out the wrong length** (reported 2026-11-10 with `morph.pdb`: "linker not the right length, possibly trying to link with a weird state?").
  Two causes.
  Before the Morphset is keyed, each chain is drawn by a domain object sharing the whole protein's mesh, and a Morphset row carried no chain, so an end on chain B residue 24 was read off chain A's residue 24 (28 A away on the fixture); the row now takes its chain from the domain its source draws (`linker_geometry._domain_chain_of_object`).
  And the minimum length came from the state shown when the linker was made, so once keyed the end hung short of its chain in a wider state, where the reach handler cannot pull a morph back; the minimum now covers the widest gap of the morph both ends are in, read from every state's own copy of the atoms (`compute_morph_spread`), and the dialog says "(widest state of the morph)".
  `test_morph_linkers.py::test_a_linker_on_a_fresh_morphset_ends_on_the_chains_it_names` imports the morph by Detect from file, links A to B before keys and checks the ends on the drawn alpha carbons, the length against the file's widest model (15, red with 12), and the ends at five frames once keyed; it was red with end B on chain A. `::test_the_linker_dialog_asks_for_the_morphs_widest_gap` checks the dialog's minimum and its label.
- **A local structure file came in as a cloud of balls** (requested 2026-11-10: "Default import PDB (morph.pdb) as cartoon style").
  Import Local File, a drop and File > Import drew every atom as a sphere while the protein's record said Surface; they now draw Cartoon and record it, and a file with no protein or nucleic acid chain (a lone ligand, which a cartoon would leave invisible) draws Spheres (`molecule_manager.local_import_style`).
  `test_local_file_import.py::test_a_local_structure_is_drawn_as_cartoon[1ubq.pdb|1atn.cif|morph]` reads the evaluated geometry (no atom points, a ribbon mesh) and was red with every atom drawn as a ball; `::test_a_local_file_with_nothing_for_a_cartoon_is_drawn_as_spheres` imports one heme of 4HHB and counts its atoms drawn.
  Tests that measure drawn atoms import their fixtures as Spheres through the operator's hidden `style_override` (`H.import_local(style="spheres")`, the default there).
- **Pick in Viewport and the checkbox icons on the subunit select buttons are gone** (requested 2026-11-10).
  `molecule.pick_subunits`, `subunit_spheres`, `subunit_on_ray` and the overlay's picker layer were removed; the list's hover highlight is the one overlay. `test_picking_subunits_in_the_viewport_is_gone` checks the operator is unregistered; the filament UI lane checks the panel draws no Pick in Viewport and no checkbox icon on Select All, None, Invert or the per-tubulin buttons.
- **A stray pyarrow in the shared Python user site broke every file call in Blender** (reported 2026-11-18, Windows, Blender 5.2.3: WinError 6714, then "Error installing", "No module named '...dependency_fallback'" and a blank Add-ons list).
  The add-on always appended `%APPDATA%\Python\Python313\site-packages`, which every Python 3.13 on the machine shares; starfile imports pandas, pandas imports any pyarrow it can find, and pyarrow 24.0.0 (mimalloc 3.2.7) writes its thread-local slot straight into the thread block, which past slot 63 overwrites other fields and at 103 the thread's file-transaction handle.
  The user site is now added only when the core packages do not import from Blender's own paths (`__init__._core_packages_importable`), so source and `pip --user` installs still load.
  `test_dependency_fallback.py::test_a_healthy_start_never_imports_from_the_shared_user_site` was red (a package only that folder had became importable); `::test_core_packages_only_in_the_user_site_still_load` keeps the user-site case working in a fresh Blender.
  Reproduced end to end with the 1.2.6 alpha zip in an isolated 5.2 profile, pyarrow 24.0.0 in a separate user site and TLS slots used up before add-ons load: the shipped loader failed exactly as reported, the fixed one loaded with pyarrow never imported and imported 1ubq.pdb and 1atn.cif.gz.
- **Cycling a linked morph through its conformations split its chains far apart** (reported 2026-11-24: "Linker animation (on morphset) transposes the pieces": import the morph, puppet its Morphset, link its chains, Cycle through Conformations over 1-250).
  Each Morphset output is built with every state's shape key at full strength, and the cartoon's orientation bake (`cartoon_motion._bake_turns`) evaluates the scene before the keys are set.
  The linker reach handler counted the new outputs as moved, read the linked residue there - every state's offset added up, 8.8 BU off on the reported morph - and moved both outputs to make up for it, for good: their location is not keyed and the next rebuild keeps it.
  The reach handler is now held off while a Morphset rebuilds (`linker_handlers.reach_paused` around `morphsets.compile_animation`); dragging a Morphset chain past reach is still held back.
  `test_morph_linkers.py::test_cycling_a_linked_morph_keeps_its_chains_where_the_file_puts_them` takes the reported path on a 21-model 2BBN with the Add Linker defaults and the chains in Cartoon, and checks the drawn gap between the linked alpha carbons against the file's model at five keyed frames; it was red at 55.9 A against 23.0 A (1101 A against 54.5 A on the reported `morph.pdb`).
  The `morph-linkers` UI lane does the same through the Cycle through Conformations dialog and plays the animation; it was red the same way without the fix.
- **Clicking a filament in the viewport did not bring its Cytoskeleton Subunits panel back** (requested 2026-11-24: "Make it so when you select the filament it brings the menu back").
  The panel followed only the filament's own PB Outliner row, and a click on a filament selects the chain its copies are instances of (or a bend node) and ticks that chain's row at most.
  It now shows for any filament with its row ticked or any part of it selected in the viewport (`subunit_operators.selected_filaments`).
  `test_filament_colors.py::test_clicking_a_filament_in_the_viewport_brings_its_subunits_back` and `::test_the_subunits_list_shows_the_filament_selected_in_the_viewport` were red; the filament UI lane now brings the panel back with a real click on the microtubule instead of ticking its row.
- **An eye for the selected subunits** (requested 2026-11-24: "Add an 'eye' to the filament selection menu (multiple selected)").
  Beside the color field and Clear, `Scene.pb_subunit_hide` hides every selected subunit at once and shows them again; it reads closed only while all of them are hidden.
  `test_filament_colors.py::test_the_eye_by_the_color_field_hides_every_selected_subunit_and_shows_them_again`, `::test_the_eye_hides_the_rest_when_only_some_selected_subunits_are_hidden`, `::test_the_eye_with_nothing_selected_hides_nothing` and `::test_the_panel_draws_the_eye_beside_the_color_field` count the copies drawn against the structure's own order; the filament UI lane finds the eye with the mouse and clicks it twice.
- **A style for the selected subunits** (requested 2026-11-24: "For the filament, you have color, clear and the eye. Can you add style change too for the Cytoskeleton Subunits?").
  `Scene.pb_subunit_style`, beneath the color field, draws every selected subunit in another style; the choice lives in `Object.pb_filament.styles`, each copy's point carries it as `pb_style`, and the assembly tree draws the chain's colored atoms in each style its subunits use and instances each copy in its own (`assembly.sync_style_stage`), ahead of the hide and tint stages.
  `test_filament_colors.py::test_the_style_field_draws_the_selected_subunits_in_another_style` and the tests after it read what Blender draws - each copy's kind (mesh or point cloud), vertex count and place up the filament - for: putting a subunit back with the filament's own style, a Cartoon among Surfaces, the field showing the first selected subunit, nothing selected, painting and hiding a restyled subunit, growing the filament, restyling the filament from its pencil, one tubulin of a dimer, and Realize Copies.
  The `bent_filament` save/reload case restyles a subunit to Cartoon among Spheres and checks it is the one mesh, where it stood, after reopening.
  The filament UI lane finds the field with the mouse, opens its menu, turns it with Ctrl+wheel, checks the selected copies (and only they) turn to spheres, and undoes and redoes it.
- **The first use of a style deselected every object** (2026-11-24, found by the filament UI lane while adding the style field).
  A style's node group is appended from MolecularNodes the first time a file uses it, through `bpy.ops.wm.append`, which deselects every object; the Cytoskeleton Subunits panel follows a selected filament, so it went away from under the mouse after one change.
  `visual_style.style_tree` now puts the selection and the active object back; `test_filament_colors.py::test_a_first_use_of_a_style_keeps_the_filament_selected` was red with the chain deselected.
  It now first-uses Sticks: an actin import brings Spheres in with its Ions object (below).
- **Ligands, ions and water are not chain residues** (2026-11-24).
  4BV3 numbers its protein 122-391, ligands/ions 1392-1400 and waters 2001-2124, all in author chain A; the chain range spanned every residue, so chain A (and its auto domain) read 122-2124 and a split dragged every ligand into the last domain.
  A chain's range is now its amino-acid/nucleotide residues; domains draw only `pb_group == 0` atoms (`hetero_groups.add_polymer_gate`); Ligands / Ions / Water are objects of their own parented to the protein, with `HETERO` outliner rows and eyes; assemblies, filaments, Realize Copies and Duplicate carry them.
  (Water had an entry in the code but never an object: MolecularNodes drops it on import. The checkboxes entry below brings it in.)
  `test_hetero_groups.py` reads the mmCIF text (ATOM vs HETATM) as ground truth and was red on the old code with `(122, 2124) != (122, 391)`; `::test_every_assembly_copy_carries_its_ions` (4INS assembly 3, three placements of its zincs) was red (`0 == 3`) without the assembly wiring. The `ligand_groups` save/load case covers a split chain with its Ligands row hidden.
  Range expectations that pinned the old contract were corrected from the files' ATOM records: 1UBQ A 1-76 (not 134), 4HHB A 1-141 / B 1-146, 1ATN A to 372 (373 Ca, 375 ATP), 1STM B 17-157.

- **Ligands, ions and water can be restyled and keyframed** (2026-11-24).
  The pencil on a `HETERO` row (`proteinblender.edit_hetero_group`) offers only styles that draw something (ligands: ball and stick, sticks, spheres, surface; ions and water: spheres), color by element or solid, and a Size that scales every style's radii through one keyable Value node. Create Keyframe lists each group in a section of its own (`hetero_items`, not new fields on `PuppetKeyframeSettings`: Blender requires every field of a dict row, and adding two broke 25 existing scripted callers) with Visibility, Color and Size toggles; the eye also sets `hide_viewport`/`hide_render` so visibility is animatable.
  `test_hetero_styles.py` reads drawn geometry (res_id, atomic_number, Color, positions) and the mmCIF text; all 10 were red before the operator and keyframe channels existed. Single-atom ions measure Size exactly (nitrate's width does not scale). The `ligand_groups` save/load case now also carries restyled, recolored, resized and keyed groups.

- **Ligands / Ions / Water rows have a color swatch** (2026-11-24).
  `HETERO` joins `outliner_colors.COLORABLE_TYPES`; a pick goes through `hetero_groups.set_color`, keeping by-element mode (only what was drawn in the carbon color changes), and the swatch reads the group's own color (`_sync_group_swatch`), following pencil edits too. `test_hetero_styles.py::*swatch*` were red (no swatch, no recolor, stale swatch); the protein-swatch check reads the domain's point cloud, which the helper first skipped and so passed vacuously.

- **Ligands / Ions / Water import in their protein's style** (2026-11-24).
  `hetero_groups.import_style` gives a new group its protein's style; Cartoon and Ribbon trace a backbone the groups lack, so those fall back to Ball and Stick (ligands) and Spheres (ions, water). A probe showed every other style draws ions (a lone ion as a sphere), so all four are offered for every kind. `test_hetero_styles.py::test_groups_import_in_the_proteins_style` (surface, spheres, sticks, ball and stick) was red; the fallback cases guard Cartoon/Ribbon.

- **Ligands, ions and water have a checkbox each in the protein's pencil** (2026-11-29; all three started off, until each ligand got a row of its own, below).
  `edit_protein_visuals` has `show_ligands` / `show_ions` / `show_water`; `hetero_groups.set_shown` turns a Switch on the group's own node tree (not hide flags, which leave a hidden object's matrix stale for assemblies and fight the eye's keyframes), and `_add_hetero_rows` lists only what is ticked. A duplicate, and a protein Realize Copies makes, keeps its source's ticks and looks; plain realized copies follow the protein's checkbox (`pb_hetero_copy_of`), and those of an unticked group are made when it is first ticked (`hetero_groups.realize_copies`), so Realize leaves nothing unseen in the scene.
  Water is now kept: `hetero_groups._water_mesh` builds the waters from the unfiltered structure on a mesh of their own, so the protein's atoms, and the atom matching of conformations and alignment, are unchanged.
  `test_hetero_show.py` reads the mmCIF and PDB text for which residues, how many and where; 16 were red on the old code (`['Ligands', 'Ions'] == []` on import, no checkboxes, no water). Two more problems were found by its later cases and were red before they were fixed: the waters' chains were numbered apart from the protein's, so an assembly of some chains drew another chain's waters (`::test_part_of_a_protein_draws_only_its_own_waters[...-A]`, 56 waters for 49), and ticking brought back a group whose realized copies replace it (`::test_waters_realized_inside_a_protein_follow_its_tick`, 788 waters for 460).
  The `ligand_groups` save/load case has a second protein showing only its water. `--scenario hetero-show` clicks the three checkboxes with the mouse in a real window, then OK, undo, redo and reopen.

- **Water and ions were not drawn in their swatch's color, and a new color changed nothing** (2026-11-29).
  A group was colored by element, where its color goes on carbons only; water and most ions have none, so water was drawn oxygen red under a blue swatch.
  Water and ions (and ligands with no carbon) now start in one color, the swatch's; a pick in by-element mode with no carbon to take it colors every atom; the swatch is the "mixed" grey while ions are colored by element; and the pencil offers Color by Element only where there is more than one element, with its color field greyed while it would do nothing.
  `test_hetero_show.py::test_the_swatch_is_the_color_drawn` (five styles, water and ions) and the color tests after it read the colors Blender draws; 15 of the 16 were red (`(0.8, 0.161, 0.16)` for a swatch of `(0.35, 0.65, 1)`), and the sixteenth keeps a ligand's swatch on its carbons alone. The earlier color tests all turned Color by Element off first, which is why they missed it.
  `--scenario hetero-show` checks the water against its swatch in a real window, then after a pick in the outliner and one in the pencil.

- **Reopening a file dropped overflow domain masks** (2026-11-24, surfaced by the `chain_copy` save/load case once the hetero mask took a join slot).
  Past eight masks the protein's Boolean joins chain (`Domain_Boolean_Join` -> `_2` ...); `_rebind_domain_infrastructure` wired the *first* join to the final NOT on reopen, so masks in overflow joins stopped hiding their atoms on the protein object. It now wires the last join.

- **A test's frame range and step leaked into every test after it** (2026-11-24, found running the filament and linker tests together on Blender 5.0 and 5.1).
  `test_linker_render_animation.py` renders frames 1, 25 and 49 with a frame step of 24, and `helpers.reset_scene` never put the timeline back, so `test_filament_colors.py::test_an_animation_render_draws_the_keyed_color_at_each_frame`, run after it, rendered frames 1-3 as frame 1 alone and failed reading frame 3; the full suite only passed because `filament` sorts before `linker`.
  `reset_scene` now restores the frame range, step and current frame (`helpers.TIMELINE`), and `harness_contract.assert_clean_scene` flags any left behind.
  `test_harness_smoke.py::test_reset_restores_the_timeline` holds the reset to a scene Blender has just made and was red with the leaked range, step and frame; `::test_clean_scene_contract_flags_a_leaked_timeline` was red with no complaint.

- **Agent Simulation pose prerequisites** (`test_agent_pose_prereqs.py`, 2026-12-03).
  A free nucleotide is a ligand: 1EFC's chain A read `(8, 513)` because its GDP (513) counted as a chain residue; `polymer_mask` now keeps a modified nucleotide only when it is bonded into a strand (port of 82d4ed8; the 1OB2 tRNA keeps every modified base, GNP is a ligand).
  A puppet of split domains found no protein (`None`): `get_puppet_protein_object` now walks domain -> chain -> molecule.
  Create Pose ticked every puppet; it now ticks only the selected/active ones (all when none is).
  Pose members carry stable `slot_id`s, multi-puppet poses store each partner controller relative to the anchor (first) puppet, pose uids are backfilled, Create/Update/Delete Pose wait for Dock Edit, and Delete Pose warns when a brain node uses the pose.
  Thumbnail views are shared by poses with the same anchor puppet (`[E]` and `[E, D]`) and are stored in the anchor's frame (the old code took the sorted-first controller).
  `fit_partner_from_complex` fits proteins by CA, DNA/RNA by P/C4', ligands by heavy-atom name, else carries the partner with the anchor's fit; ground truth is a transform the test applies to 1OB2.
  The workspace manager leaves an active Agent Brains workspace alone, and Ctrl+Z in the Brain Editor skips the outliner rebuild when no molecule changed.
  All behavioural cases were red on the pre-change code (21 of 24).

## Crash regressions (guard against reintroduction)

- **Split domain after duplicate → delete → crash.** Splitting a domain after
  duplicating a molecule and deleting the copy dereferenced stale cached node
  pointers in `molecule_wrapper._create_domain_mask_nodes` — a hard native
  crash on Blender 5.1, a `KeyError: "Result" not found` on 5.0. Fixed by
  re-resolving the domain-mask infrastructure nodes by name at use time
  (`_refresh_domain_node_refs`) and rebuilding the infrastructure if the copy's
  deletion tore it out of the shared node group. Guarded by
  `test_split_domain_regression.py` (both the real workflow and a deterministic
  stale-pointer trigger). Verified to fail on the pre-fix code on both 5.0/5.1.

- **An operator button in Assembly Controls crashed Blender once a field in it had been edited.**
  Reported as Keyframe crashing after the progress slider was moved.
  The popup was the operator's own `invoke_props_popup`, which re-runs its operator after every button in it.
  Keyframe is itself an operator, so it became the last one registered, and Blender then registered the popup's operator a second time and freed it twice (`wm_block_redo_cb` -> `wm_operator_register` -> `WM_operator_free`).
  Every operator button in the popup had the same fault.
  The popup is now a panel (`PROTEINBLENDER_PT_assembly_controls`), whose fields are ordinary undoable property edits and whose buttons are ordinary operator calls.
  The assembly animation controls (progress and copy delay sliders, Keyframe, `molecule.keyframe_assembly`, and the scene and object slider handles) were then removed from the UI altogether, so the guard used the fault's other route: type a Cut Depth, click Cut Away, and read back from Blender's operator history that the click ran with the typed depth.
  That scenario was confirmed to die with the same access violation on the pre-fix code on Blender 5.2, and passed on 5.0, 5.1 and 5.2.
  The popup itself has since been folded into the Edit Assembly dialog (see "One dialog per assembly" below), and `--scenario assembly-edit` runs the same field-then-button sequence there.
  `test_assembly_build.py::test_assembly_animation_controls_stay_retired` keeps the removed controls and the popup from coming back.

- **Cut Away threw away the settings an assembly was built with, and spread a one-chain assembly across the whole protein.**
  The cut rebuilt the assembly node from nothing, so a cut generated symmetry reopened in its dialog as a deposited assembly, and a ring made from one chain was re-applied to every chain.
  `core.assembly.replace_operators` now changes a build in place, keeping its settings record and the objects it reaches.
  Guarded by `test_symmetry_realize_cutaway.py::test_a_cutaway_keeps_the_settings_the_assembly_was_built_with` and `::test_a_cutaway_stays_on_the_chain_the_assembly_was_built_from`, both confirmed red on the pre-fix code.

- **Symmetry axes outlived the assembly they described.**
  Clearing an assembly left its axes in the scene with nothing able to remove them, and rebuilding with different settings left the old symmetry's axes on screen.
  Shown axes are now redrawn on a rebuild and removed on a clear (`refresh_symmetry_axes`).
  Guarded by `test_symmetry_axes.py::test_clearing_the_assembly_takes_its_axes_with_it` and `::test_shown_axes_follow_the_assembly_when_it_is_rebuilt`, both confirmed red on the pre-fix code.

- **Realize Copies made objects the PB Outliner never listed.**
  Each copy was a bare Blender object outside the molecule registry, so nothing in the add-on could select, color, hide or delete it.
  A copy of the whole protein is now a protein of its own (the Duplicate machinery), and a copy of a chain or domain is a chain or domain copy inside the protein (`operators/assembly_realize.py`).
  Guarded by `test_symmetry_realize_cutaway.py::test_realized_copies_are_proteins_in_the_outliner` (confirmed red on the pre-fix code), with `::test_an_original_that_was_cut_away_becomes_the_first_copy_left`, `::test_a_ring_of_one_chain_realizes_as_copies_of_that_chain` and `::test_deleting_one_realized_copy_leaves_the_others_drawn`.
  `test_feedback_regressions.py::test_realization_preserves_each_chains_world_placements` still checks every copy against the instance it replaces on the 1stm capsid.

- **A duplicated protein or a copied chain was drawn in a different style from its source.**
  A local file is drawn as spheres under a wrapper that remembers surface, and both copy paths applied the remembered style, so copying a sphere model produced a surface.
  Both now carry over the style the source is actually drawn in.
  Guarded by `test_proteins.py::test_duplicate_is_drawn_in_the_style_its_source_is_drawn_in` and `test_copy_chain.py::test_a_chain_copy_is_drawn_in_the_style_of_the_chain_it_copies`, both confirmed red on the pre-fix code.

## Bugs this suite surfaced (now fixed - see Behaviour regressions above)

- **Split-domain dialog cancellation violated Blender's callback contract.**
  Its `cancel()` returned `{'CANCELLED'}`, which causes an RNA callback error
  when a real user presses Escape. The foreground UI lane reproduced it; the
  callback now returns `None` as Blender requires.
- **Undo left newly created domains in the Python singleton.** Blender restored
  the PropertyGroup rows and objects, but the still-valid molecule wrapper kept
  its pre-undo domain dictionary. The undo handler now refreshes existing
  wrappers from Blender's undo-aware rows, guarded by the foreground domain
  create/undo/redo scenario.
- **The UI runner accepted a failed report.** It searched for any literal
  `"ok": true`, which matched successful individual steps even when the
  top-level result was false. It now parses JSON and checks the root result.
- **Artifact tests inherited the developer profile.** The first implementation
  used a nonexistent umbrella environment override and then discarded enabled
  preferences with `--factory-startup`. It now isolates Blender's actual config,
  scripts, datafiles, and extension directories and preserves the install step's
  enabled state for smoke testing.
- **Protein Blender workspace existed with no visible add-on panels.** Workspace
  creation closed editors through stale Blender 5.2 `Area` handles and aborted
  with `Area not found in screen`; reuse then returned without binding any
  screen or editor references. Workspace activation also selects its screen
  asynchronously, so the Scene context was applied to the previous Layout
  screen. Setup now preserves existing editors, repairs existing workspaces,
  and reapplies Scene context after the real screen switch settles. The
  foreground lane now selects the actual Protein Blender workspace and asserts
  that its own Properties editor is in Scene context before requesting redraw.
- **Split-domain pivots used the whole chain instead of the domain range.** A
  selected 1ATN domain spanning residues 1-50 placed Last on chain residue 372;
  Center was likewise the full-chain centroid. Domain objects share the full
  raw molecule mesh and are visually masked by Geometry Nodes, so chain-only
  filtering was insufficient. Pivot targets now include the outliner domain's
  inclusive start/end bounds, and each selected target receives its own pivot.
  `test_split_domains_first_center_last_respect_domain_residue_ranges` splits
  1ATN exactly this way and validates First, Center, and Last for both resulting
  domains against independently parsed PDB C-alpha coordinates.

## Modal-dialog operators driven via their execute() path

These operators are modal `invoke_props_dialog`s, but `invoke()` only fills a
settable operator property that `execute()` reads, so they are driven headless
by passing that state directly (no dialog needed):

- `proteinblender.create_keyframe` — `invoke()` fills the `puppet_items`
  `CollectionProperty`; the test passes those rows via `bpy.ops` and asserts the
  puppet controller is keyframed (`test_keyframes.py::test_create_keyframe_keys_puppet_controller`).
- `edit_puppet` (EDIT membership) — `invoke()` fills the `item_selections` dialog
  collection; for scripted use `execute()` now also accepts a `member_ids`
  string, so the test drives a membership change directly
  (`test_puppets.py::test_edit_puppet_membership_change_via_member_ids`).

## Intentional xfails (design, not bugs)

- None at present. `proteinblender.create_pose` was one until 2026-11-02: its
  selection lived only in `invoke()`. It now takes a `puppet_ids` string when run
  without its dialog (`test_filament_poses.py`,
  `test_poses.py::test_pose_library_create_pose_without_puppets_saves_nothing`).

## Not reachable headless (skipped)

- Panel `poll()` — no registered panel defines a `poll` of its own any more, so
  there is nothing to exercise. The one that did, `PROTEINBLENDER_PT_domain_maker`,
  was removed along with its panel.
- Edit-mode operators (`dna_edit_bend`/`dna_finish_bend_edit`,
  `membrane_edit_deform`/`membrane_finish_deform`) degrade to a skip if
  headless mode-switching fails; their non-edit siblings are asserted.
- `draw()` for panels — no window/screen exists in `--background`, so panels
  are checked via registration + `poll`, not rendering.

## Known issues surfaced but not fixed here

- **`--scenario assembly-conformations` cannot run on Blender 5.1.** It finds the dialog's source dropdown by hovering and pressing Ctrl+C, and on 5.1 Ctrl+C over a dropdown in a popup copies nothing (number fields and buttons copy as on 5.2), so it fails with "No control showing GENERATED in the dialog".
  Found 2026-10-19; the release commit `30b9adc` fails identically, so the add-on is not involved. The scenario passes on 5.2. Making it run on 5.1 needs another way to find a dropdown.

- **Three live-lane failures that predate the pivot-mode work.** Confirmed
  pre-existing by installing the branch-point product files into the live
  Blender and re-running the lane; the pivot/centre fixes took it from 11
  failures to 3, and these are what is left.
  - `test_live_visual_color.py::test_the_multiple_style_sentinel_changes_nothing`
    sets the style picker to `""`, the old "Multiple" sentinel. That value is
    no longer in the enum (`spheres, cartoon, surface, ribbon, sticks,
    ball_and_stick`), so the assignment raises before the test asserts
    anything. The headless dialog tests still cover a "Multiple" seed, so the
    concept exists somewhere - which property now carries it needs deciding
    before the live test can be rewritten.
  - `test_live_domains.py::test_changing_one_domain_style_restyles_only_that_domain`
    and `::test_deleting_a_domain_removes_its_geometry_from_the_screen` both
    fail on `xor == 0`: the captured viewport is byte-identical across a change
    that should be plainly visible. Two unrelated features reporting "the
    screen did not change" points at the capture rather than at either feature,
    but that is a hypothesis, not a finding.
  - Separately, `test_live_linkers.py::test_a_linker_actually_renders` is
    **order-dependent**: it passes alone and in small groups, on branch-point
    and current code alike, and fails in some whole-lane orderings. Lane
    hygiene, not a product regression.

- **STILL UNCONFIRMED: "Reset Deformation makes the whole membrane, hole and
  lattice disappear; you have to undo until it comes back."** Reported against a
  membrane that already existed and was reopened through the PB Outliner's edit
  pencil, with Reset clicked inside that dialog. Not reproducible from the
  operator: driven headless in Object mode, with a hole, from inside
  `EDIT_LATTICE`, on a fully keyframed lattice, and after a stale-`pb_gn_version`
  tree upgrade (the state a .blend saved by an older build lands in), the root,
  lattice, hole, per-membrane collection and all 1240 lipid instances survive
  every time. Two real defects in the same operator *were* found and fixed (see
  "Reset Deformation silently did nothing" above), but neither deletes anything.
  **The `invoke_props_dialog` + undo-push hypothesis has now been tested and
  eliminated.** It was driven in the foreground UI lane
  (`--enable-event-simulate`, steps advanced one per application timer so the
  window manager really processes the modal dialog): membrane with a hole and a
  keyframed lattice, edit dialog opened through the outliner pencil path, Reset
  clicked while the dialog was still up, then confirm / cancel / undo /
  double-Reset / Edit-Deformation-then-Reset. Everything survives every arm.
  One caution for anyone re-running this: operators driven from an application
  timer do **not** push undo steps of their own (`ed.undo.poll()` fails outright
  after a timer-built membrane), so without explicit `ed.undo_push` calls the
  dialog's push is the only step on the stack and a single undo lands on the
  factory-startup scene - which looks exactly like the reported disappearance
  but is an artifact of the harness. That false positive is what the no-dialog
  control arm exists to catch. What *was* real is the collection half of the old
  hypothesis, now fixed and no longer a candidate explanation either (see "A
  membrane vanished entirely if its `_Group` collection was unlinked" above).
  So the original report remains unexplained, and its stated trigger (Reset) is
  now positively ruled out on every path we can drive. Needs a live repro with
  the system console open - ideally the user's own .blend.

- **`pdb_model_num` and `entity_id` fail to write on every PDB import.**
  `_create_object` builds them from `array.pdb_model_num` / `array.entity_id`,
  which a PDB-sourced biotite `AtomArray` simply does not carry, so both raise
  `AttributeError` on every single `.pdb` import. This was invisible until the
  attribute writer stopped swallowing failures - it now logs one WARNING apiece.
  Consequence: MolecularNodes' `Select Entity_` node has no attribute to read for
  PDB-format structures. ProteinBlender does not use entity selection, so nothing
  in the add-on is broken by it today. The real fix belongs upstream (default the
  annotation when the array lacks it) and should be picked up with the
  4.2.10 -> 4.5.x sync rather than patched into the vendored copy.

## Cross-lane coverage outside background pytest

- **Undo/redo** — the foreground event-loop lane creates a partial domain,
  performs undo and redo, drives the add-on reconstruction path, and asserts
  runtime domain state after both transitions. Extend that scenario list for
  every new stateful UI workflow.
- **UI and modal context** — the foreground lane forces all ProteinBlender
  panels through real redraws, invokes and cancels pose/puppet dialogs via
  synthetic window events, finalizes a custom pivot through its deselection
  handler, and enters/exits DNA and membrane edit modes.
- **Installed package** — the artifact lane validates and installs the built
  ZIP in an isolated repository, rejects source imports, checks bundled binary
  dependencies, imports a molecule, and reopens its `.blend` in a second
  process.
- **Visual regression** — Cycles tests assert nonempty pixels and distinct
  masks for cartoon, spheres, and surface styles. This catches blank output and
  ignored style wiring without imposing device-fragile byte-exact PNGs.

### Structural alignment and playback (2026-09-07)

- Native popup regression: End changed geometry but left the scrubber at 50%; the live test failed with that exact value before the slider was made a view of the scene frame.
- Stable-core regression: highly divergent 214-residue coordinates retained only 99 fitting pairs; the test failed before pruning was bounded at half the pairs (107).
- Imported atom identity follows the solvent-filtered mesh rather than the unfiltered MolecularNodes array. Exact residue/atom identifiers persist for subsequent alignment after file load.
- Transition-specific tests and save/reopen pass in Blender 5.0 and 5.2; deployed native popup creation/cancel, scrubbing/playback, Done, undo/redo pass in Blender 5.1 and 5.2. The final Blender 5.0 focused run passes 12 checks, including the UI-timer persistence contract and rendered color changes. Final full suites: **719 passed, 7 skipped, 1 existing xfail** on both Blender 5.2 (602.18 s) and 5.1 (599.47 s), exit 0. The strengthened displayed-geometry pivot regression also passes separately on 5.2.
- Rendered color regression: the intended blue transition rendered pink because its fresh node tree lacked Set Color; a pixel test failed before enabling that node path. Playback color changes are also verified by a red render.
- Normal-profile save/reopen: a 5.2-created transition file plays in the deployed 5.1 profile, and its saved structures create another 214-residue alignment without re-import. All six installed addon copies are byte-verified.
- Validation limitation: the final 5.2/5.1 full runs emitted 6/2 Windows native access-violation diagnostics while continuing to completion. These resemble diagnostics recorded in earlier feature work; their cause is not established. No Python test failed, and the focused 5.0, deployed popup, and normal-profile reopen checks were clean. Logs: `/tmp/pb-conformations-final-full52.log`, `/tmp/pb-conformations-final-full51.log`.

### Surface in conformational playback (2026-09-07)

- The playback popup omitted Surface although the shared style system supports it. Before adding the enum entry, the new rendered-surface test failed with `enum "surface" not found` at the public edit operator.
- The render regression now covers both Cartoon and Surface at the start, midpoint and end of the 1AKE/4AKE chain A transition, asserts changing silhouettes and blue color, and verifies recoloring to red. A separate Surface save/reopen case preserves the representation and animation in a fresh Blender process.
- Focused Surface render and persistence checks pass in Blender 5.0 and 5.2 (2 each). Installed native popup tests pass in normal-profile 5.1 and 5.2 (2 each), including Surface selection, Done, reopening, scrubbing and playback. The test's RNA lookup uses the registered operator type rather than the base Operator RNA.
- Visually reviewed three 512-pixel Cycles renders and the native Surface popup from deployed Blender 5.2. All six installed addon copies are byte-verified.
- Full suites: **721 passed, 7 skipped, 1 existing xfail** on both Blender 5.2 (597.99 s) and 5.1 (587.92 s), exit 0. The 5.2 run emitted no native access-violation diagnostics; 5.1 emitted 10 while continuing to completion. Their cause remains undetermined. Logs: `/tmp/pb-conformation-surface-full52.log`, `/tmp/pb-conformation-surface-full51.log`.

### Continuous cartoon motion (2026-09-07)

- Reproduced a **4.72 Å** arrow jump in one frame of 1AKE → 4AKE chain A despite atom steps of about 0.36 Å. The final regression fails with that same signature when the stabilization calls are removed, then passes with the fix restored.
- Both sheet and helix rendering contain thresholded orientation corrections. The transition records their choices on the starting conformation and reuses them while the actual normals and atom positions animate. Ordinary protein cartoon assets are left intact; the transition uses copies of the affected groups. No playback handler or driver is needed for the fix.
- The five continuity cases cover new transitions, upgrading an old transition at frame 50, reopening without the original cartoon template, switching through Spheres/Surface/Cartoon, and whole-protein playback. They check every frame, arbitrary-order scrubbing, no leaked shape keys, and the starting surface against the untouched MN asset. The surface comparison uses bidirectional nearest-point distances at the original 1e-6 tolerance because a 180° rectangular-profile correction can permute equivalent vertex indices.
- An initial temporary mesh copy left an invalid orphan Key datablock in Blender 5.0, causing the following import test to fail. Copying geometry and attributes through BMesh avoids creating that temporary Key.
- Save/reopen snapshots include both sheet and helix reference-turn values and their version. Native popup coverage includes single-chain and whole-protein upgrades, continuous scrubbing and playback, plus the existing cancellation, Done, undo/redo and Surface workflows.
- A normal-profile 5.1 reopen exposed a missing-template upgrade failure: Blender had discarded the unused original `Style Cartoon` group. The automated reproduction failed with that exact KeyError before upgrading was changed to restore the bundled template when needed.
- Final focused Blender 5.0 run: **18 passed**, including the missing-template case and persistence. Final installed native popup tests: **4 passed each** in Blender 5.1 and 5.2. A saved earlier renderer upgrades successfully through its pencil after normal-profile reopen.
- Visually reviewed adjacent 512-pixel Cycles frames from the final installed 5.2 addon. The final chain-A cartoon's largest frame step is **0.348 Å**. The 5.2-saved animation reopens in normal-profile 5.1 and has the same maximum across all 73 frames without calling any operator that could rebuild it. All six installed addon copies are byte-verified.
- Final full suites: **726 passed, 7 skipped, 1 existing xfail** in Blender 5.2 (797.99 s) and 5.1 (795.52 s), both exit 0. The 5.2 run emitted 44 Windows native access-violation diagnostics while continuing; the 5.1 run emitted none. Their cause remains undetermined. Focused 5.0 and final native popup/render/reopen checks were clean. Logs: `/tmp/pb-arrow-verified-full52.log`, `/tmp/pb-arrow-verified-full51.log`.

- **Unified Morph workflow:** stored states can be paired across proteins; the
  same popup browses, previews, creates, and edits. Covered by
  `test_conformation_library.py::test_morph_can_pair_stored_states_from_different_proteins`,
  `test_conformations.py::test_shared_morph_entry_point_edits_after_sources_are_deleted`,
  and the foreground Morph scenarios. Source deletion after preview/confirmation
  exposed stale domain-mask RNA pointers; the cache now stores node names and
  deletion resolves each node immediately before removal. The foreground
  `verify single Morph and edit without sources` scenario reproduced the error
  before the fix and passes after it.
- **Unified popup regressions, reproduced before fixing:** replacing a 610-frame
  preview with a 50-frame preview releases the old playback range; Show From
  retains the stored From coordinates under alignment instead of fitting them
  to To; selecting individual chains clears a now-hidden whole-protein pairing.
- Unified Morph final validation: **758 passed, 7 skipped, 2 network tests
  deselected, 1 existing xfail** in the Blender 5.2 offline suite (exit 0);
  **102/102** foreground scenarios in each installed normal Blender 5.1 and 5.2
  profile; **24/24** focused foreground scenarios in 5.0. Focused 5.0 regressions
  passed 55 tests, 5.1 conformation/save-reopen passed 42, and 5.2
  conformation/domain/persistence contracts passed 124. The full run emitted 81
  Windows native diagnostics in pytest environment updates, a previously observed
  class of unresolved diagnostic; focused and foreground runs did not. Full log:
  `/tmp/pb-unified-full52.log`; demo notes: `docs/change-notes/unified-morph.md`.

- **ChimeraX-style depth silhouettes:** real Eevee/Cycles pixel tests cover front-facing occlusion boundaries, perspective/orthographic views, pixel widths, transparent-film edges, implicit compositor inputs, repeated Apply, and restoration of artist compositor/color settings. Save/reopen snapshots include the compositor topology, depth passes, and display settings; foreground tests cover Apply and viewport-guide restoration.


### Morphsets, lighting restoration, and temperature motion (2026-09-15)

Morphsets replace the old alignment/morph browser and authoring operators.
`test_morphsets.py` covers moved ownership, exact atom correspondence without
fitting, preservation of pre-aligned PDB coordinates through import centering,
model states, frame interpolation, per-member visibility, selection/filtering,
source deletion, and reversible temperature motion. The model-storage tests now
exercise imported ensembles through Morphsets and verify the retired operators
are unavailable. Save/load builders cover Morphsets alone and combined with
B-factor motion and colored illustration lighting. Foreground scenarios exercise
the new creation and Keyframes dialogs, including cancellation and member visibility.

Validation logs are in `/tmp/pb_final_contracts.log` (40 passed),
`/tmp/pb_roundtrip_final.log` (2 passed), `/tmp/pb_51.log` (44 passed including
renders), and `/tmp/pb_normal52_final.log` / `/tmp/pb_normal51_final.log` (installed UI).
The 5.1 headless run emitted three Windows access-violation diagnostics in pytest's
environment updates while completing with exit 0; the focused 5.2 run and save/load
checks did not emit these diagnostics. Their cause is not established.

### Style changes with B-factor motion (2026-09-15)

The regression reproduced three failures before fixing: domain style changes
with temperature motion enabled, and stale Morphset playback with motion both
off and on. Style lookup now finds the representation after motion modifiers;
source style edits update extracted states and the corresponding animated
members without replacing their shape keys. Playback style choices persist
through key edits, motion toggles, and save/reopen. Cartoon stabilization is
restored when switching back from another style.

Blender 5.2 passed 40 visual-dialog/Morphset tests (`/tmp/pb_style_fixed52.log`),
plus the later-source isolation regression and updated thermal-Morphset
save/reopen case (`/tmp/pb_style_persistence52.log`). All five new style
regressions passed cleanly in Blender 5.1 (`/tmp/pb_style_focused51.log`). The
broader 5.1 run exited 11 after repeated Windows access-violation diagnostics
in pytest environment updates (`/tmp/pb_style_fixed51.log`); its cause remains
unresolved, and that run is not counted as passing.

After deployment, fresh normal-profile Blender 5.1 and 5.2 windows each passed
all 97 UI steps, including live Surface/Cartoon changes with B-factor on/off
for ordinary proteins and Morphset playback. Both exited 0 with no native
diagnostics or Python tracebacks (`/tmp/pb_style_ui51.log`,
`/tmp/pb_style_ui52.log`; screenshots in `/tmp/pb-style-ui51` and
`/tmp/pb-style-ui52`).

## Independent morph rows in Morphsets (2026-09-16)

Morphsets now group complete morph definitions. Each morph owns matching atom
snapshots for named Start, End, and optional intermediate states, with its own
state and member-visibility keyframes. The Keyframe dialog lists selectable
morph rows; unchecked rows retain their existing keys. Removing a morph restores
its members and removes only its keys. The previous snapshot-per-set format is
converted during hierarchy reconstruction without dropping saved coordinates
or timing.

`test_morphsets.py` covers independent timing for two multi-model proteins,
evaluated midpoint geometry, holds/reversal, unchecked-row preservation,
constant member visibility, state/morph removal, invalid pairing and duplicate
ownership, source deletion, selection filtering, style/B-factor retention,
pre-aligned PDB coordinates, combined puppet/morph keys, and old-format conversion.
Both Blender 5.1 and 5.2 completed all 13 cases. The related keyframe, visual-edit,
lighting, and imported-model cases completed 58 checks in Blender 5.2.
Both Morphset save/reopen cases passed with two independent morphs, a third named
state, hidden members, and B-factor/style edits; the verifier rekeys the reopened
file through the public operator.

Some earlier long-lived Windows runs exited with native access violations
(including pytest environment-variable updates); these are not counted as
passes. The fresh full Morphset runs completed without those diagnostics.
A reproducible state-removal crash found during development was fixed by copying
member records before replacing their owning Blender IDProperty array.

The added outliner regression also verifies that an unkeyed morph retains its
visibility toggle while another morph is animated (passed in Blender 5.2).
The installed normal-profile UI suite completed **111/111 scenarios on both
Blender 5.1 and 5.2**, including live endpoint selection, independent keyframe
checkboxes and visibility, the stacked morph editor, removing one morph, native
Undo restoring its definition/keys/outliner members, and B-factor/style changes.
Both runs exited cleanly without Python/draw or native-crash diagnostics.

During foreground verification, a timer-driven Undo test lacked a VIEW_3D
context, and temporary progress-file rewrites failed with Windows/WSL EINVAL.
The test now supplies the same context as existing Undo scenarios and logs to
stdout. The UI launcher retains Blender's log and screenshots even on timeout,
so a stopped timer leaves actionable diagnostics rather than only a timeout.
Deployment byte-verified all 150 Python files in each installed legacy/extension
copy before the final normal-profile runs.

### Repeated Add Morph clicks and Builders placement (2026-09-16)

The previous foreground scenarios opened the first Add Morph form but created
the second morph through the operator API. That left repeated clicks in the
parent editor untested. A click-through probe confirmed that the editor can
stack multiple morphs, but Blender remembered the previous row's protein and
model choices. Confirming those defaults again fails the duplicate-ownership
check. New Add Morph forms now start with unused checked members or the next
unassigned protein/chain, and explain the ownership restriction in the form.
Additional states of the same members remain in Edit Morph → Add State.

The foreground regression creates a Morphset, clicks the actual Add Morph
button twice, checks the untouched member/model defaults, fills each live form,
and confirms both with window events. It asserts two rows and two removal
buttons in the drawn editor, then verifies both definitions in Keyframes.
Panel introspection verifies Create Morphset immediately follows Create New
Assembly in Builders and is absent from the Keyframe panel. The focused run
also includes keyframe visibility, removal/Undo, and B-factor/style changes.
Dialog fields are assigned on the live operator; dropdown choices themselves
are not selected with simulated mouse clicks.

All **49/49 focused scenarios passed** from source in Blender 5.2 and in fresh
installed normal-profile Blender 5.1 and 5.2 windows, with clean exits and no
Python or native-crash diagnostics. Deployment byte-verified 150 Python files
in each of the six installed legacy/extension copies. Reports, logs, and
screenshots are in `/tmp/pb-morph-repeat-focused52b`,
`/tmp/pb-morph-repeat-installed51`, and `/tmp/pb-morph-repeat-installed52`.
Run this subset with `python tests/run_ui_tests.py --scenario morphsets`.

After correcting the observer, the full installed normal-profile Blender 5.2
foreground suite passed **119/119 scenarios** with a clean exit and no Python
or native diagnostics (`/tmp/pb-morph-repeat-all-installed52`). Blender 5.1
also passed all **14 Morphset integration tests**, without native diagnostics
(`/tmp/pb_morph_repeat_core51.log`).

This is not a claim that the full suite is green. Two headless Blender 5.2
Morphset integration attempts ended with native access violations while
evaluating animation in `compile_animation` (`scene.frame_set`), including
independent key edits and rekeying after source deletion. Logs are
`/tmp/pb_morph_repeat_core52.log` and `/tmp/pb_morph_repeat_core52b.log`; these
runs are failures. An initial UI test observer also caused a native failure;
its draw callback now uses Blender's two-argument signature, and the focused
UI runs above passed after that test correction.

### Grouped keyframe panel (2026-09-16)

Set Up Lighting now sits above a shared box containing Create/Edit Keyframe,
navigation, the current frame, and the individual keyframe list. Deployment
byte-verified all installed copies. Screenshots from fresh normal-profile
Blender 5.1 and 5.2 windows confirm the layout with populated keyframe lists
(`/tmp/pb-keyframe-layout51/morphset-editor.png` and
`/tmp/pb-keyframe-layout52/morphset-keyframe-dialog.png`). The existing focused
foreground suite passed 49/49 scenarios in 5.1. The 5.2 run exited 11 with a
native access violation during step 27, Morphset keyframe/visibility verification,
after capturing the layout; it is not a passing suite run. Its log is
`/tmp/pb_keyframe_layout52.log`.

### Editable models and the 1D3Z 1 → 4 → 8 sequence (2026-09-16)

Reproduced the reported editor in installed Blender 5.1: a state's pencil opened
a rename-only form with editable `morph_id` and `state_id` strings, while Add
State defaulted to checked outliner members and offered no 1D3Z models until
the protein was selected again. Baseline screenshots are in
`/tmp/pb-1d3z-baseline`.

State pencils now open Edit Model / State. Definitions retain model provenance
and show model names in the morph editor and Keyframes dropdown. Adding a state
defaults to the existing members. Model replacement validates atom correspondence,
retains the state's ID and all keyed times, updates playback, and releases unused
snapshots. Name-only edits preserve coordinates; older definitions without model
provenance can keep their saved coordinates. Internal IDs are hidden.

The new integration cases verify 1D3Z Model 1 at frame 1, Model 4 at frame 45,
and Model 8 at frame 90 against imported model-coordinate differences and
evaluated atom coordinates, including intermediate frames 23 and 67. They also
cover correcting an already-keyed End model, preserving times and state identity,
name-only edits, rejecting mismatched structures without mutation, and repeated
model/key updates. Save/reopen builders edit a keyed End to Model 8 and verify
that provenance, coordinates, labels, styles, and keys survive.

`--scenario morph-states` runs a new 53-step foreground workflow. It clicks the
actual End pencil and Add Model / State buttons, checks prefilled model choices,
confirms and cancels through window events, fills three live Create Keyframe
forms, and checks the evaluated shape and Cartoon mesh at each keyed frame.
Fields/dropdowns are assigned on the live operators. It saves a framed, editable
example with keys at 1/45/90. An initial test incorrectly treated the default
sphere point cloud as a mesh; the demo now explicitly selects Cartoon before
measuring rendered mesh vertices.

A native access violation recurred during the first broader 5.2 save/reopen run
(`/tmp/pb_state_edit_roundtrip52.log`). Key edits now retain the existing morph
controller action/slot binding and replace its curves, instead of deleting and
replacing the action while the controller remains alive. After that change:

- Blender 5.1: **17 Morphset integration cases passed**
  (`/tmp/pb_state_edit_all51.log`).
- Blender 5.2: **17 Morphset cases plus 2 save/reopen cases passed**
  (`/tmp/pb_state_edit_stable_actions52.log`), including twelve successive model
  replacements and repeated key edits.
- Installed normal-profile Blender 5.1 and 5.2: **53/53 new UI steps each**
  (`/tmp/pb-state-edit-installed51`, `/tmp/pb-state-edit-installed52`).
- Installed 5.2: the previous two-morph, keyframe/visibility, removal/Undo, and
  B-factor/style workflow passed **49/49** (`/tmp/pb-state-edit-regression52`).
- The actual example saved in 5.1 was reopened in a fresh normal-profile 5.2
  process: all three keyed shapes, visible Cartoon geometry, model provenance,
  and the End model editor were verified (`/tmp/pb-state-edit-reopen-example52`).

These final runs exited cleanly without Python or native-crash diagnostics.
Deployment byte-verified 150 Python files in each installed legacy/extension
copy. The user example is `tmp_tests/morphset-model-editor/1d3z-model-sequence.blend`
(an ignored local artifact); the updated walkthrough is in `docs/morphsets.md`.

### Multiple morph rows on the same protein (2026-09-16)

Removed the exclusive member-ownership restriction. Morph definitions sharing
a Start member now contribute keys to one animated object for that member.
Matching endpoints at the same frame are allowed; conflicting shapes or
visibility are rejected before changing the animation. Independent proteins
still produce separate animated objects. Add Morph can reuse checked members
and existing proteins, and continuing the same members defaults Start to the
previous End model. Chain labels no longer accumulate earlier morph names.

Six new integration cases cover the exact 1D3Z two-row sequence (Model 1 → 4
at frames 1/45, Model 4 → 8 at 45/90), intermediate coordinates, atomic key/model
conflict handling, deletion in either order across separate Morphsets, shared
source deletion, and partial chain overlap. Save/reopen fixtures now include
a third row sharing the first protein, including the thermal/style variant.
An initial roundtrip run failed because the new test row omitted Blender's
required collection `name`; supplying the same row metadata as the existing
fixtures fixed the test setup.

Verification:

- Blender 5.1 and 5.2: all **6 new shared-member integration cases passed**
  (`/tmp/pb_shared_morphs51.log`, `/tmp/pb_shared_morphs52.log`).
- Blender 5.2: **23 Morphset integration cases passed** in the broader run
  (`/tmp/pb_shared_morphs_full52.log`); the corrected **2 save/reopen cases
  passed** separately (`/tmp/pb_shared_morphs_roundtrip52.log`).
- Installed normal-profile Blender 5.1 and 5.2: the new `shared-morphs` workflow
  passed **49/49 steps each** (`/tmp/pb-shared-morphs-installed51` and
  `/tmp/pb-shared-morphs-installed52`). It clicks Add Morph twice for one protein,
  assigns fields on live dialogs, confirms through window events, checks all
  three keyed shapes plus two intermediate frames, verifies one visible Cartoon
  object, and exercises removal and native Undo.
- Installed 5.2: the existing two-different-proteins, visibility, Undo, B-factor,
  and live style workflow passed **49/49** (`/tmp/pb-shared-morphs-regression52`).
- The example saved by installed 5.1 was reopened in a fresh normal-profile 5.2
  window: **6/6 checks passed**, including both morph definitions, one shared
  output, all three keyed shapes, and the second End model editor
  (`/tmp/pb-shared-morphs-reopen52`).

All final runs exited cleanly with no Python tracebacks or native crashes.
Normal-profile 5.2 logs include a BlenderMCP socket-closed message during its
shutdown; the Morphset checks and Blender process completed successfully.
Deployment byte-verified all 150 Python files in each installed copy. The new
local example is `tmp_tests/shared-morphs/1d3z-two-morphs.blend`; the earlier
single-morph example remains available. The full unrelated suite was not rerun.

## Morphset child color and pivot controls (2026-09-22)

`test_morph_member_controls.py` reproduces the missing child swatch and rejected pivot operation, then checks source/output colors, pivot placement without atom movement, current-frame presets, rotation, key edits, and member reordering. Four cases pass on Blender 5.0/5.1/5.2; 86 related integration checks pass on 5.2. Save/reopen covers the pivot, color, and hidden member on 5.1/5.2. The foreground `morph-outliner` scenario clicks the actual swatch and pivot button, places the helper, and verifies the rebuilt animation.

## Legacy Morphset migration (2026-09-22)

The release gate exposed a native crash while migrating the original Morphset
format. Migration retained a borrowed color array after deleting its owner.
The regression now checks both states' colors against explicit values: the
pre-fix run lost the second color, and the corrected run passes on Blender
5.0, 5.1, and 5.2. Migration copies nested properties before removing old roots.

### Morphsets as puppet components

- `test_puppet_morphsets.py`: model Morphsets before/after animation, creation and edit membership parenting, exclusivity and partial-chain protection, mixed chains/domains, two independent model tracks plus puppet transforms, geometry-preserving removal, pose keys surviving removal/reparenting and scrubbing, visibility across rebuilds, child selection/style/color/B-factor controls, and deletion of either controller.
- `puppet_morphsets` roundtrip builder: keyed puppet with a Morphset and ordinary chain, saved member pivot/visibility/color, fresh-process reopen and model-key edit.
- `--scenario puppet-morphsets`: real Create/Edit Puppet and keyframe dialogs, nested reference controls, Undo/Redo, model edits inside puppets, visibility, and pose capture/apply after rebuilding model output.

## Assembly Controls popup (2026-09-25)

Assembly rows now expose a sliders icon and **Assembly Controls** menu item.
The selection-dependent panel is removed. The popup keeps an explicit protein
ID; progress and delay update that assembly even with a different row selected.
The assembly build, bend, and realization/cutaway integration coverage comprises
86 passing cases, including explicit popup targets, saved per-assembly bend
parameters, and cutaway arguments independent of the scene's builder defaults.

`--scenario assembly-controls --normal-profile` passes **35 foreground steps**
in the installed Blender 5.2 add-on (`/tmp/pb-controls-ui-installed`). It clicks
the real icon, edits both sliders with keyboard events, dismisses and reopens
the popup through the row menu, checks native Undo/Redo, and inspects helical
bend controls. Clearing its target is safely rejected on subsequent edits.
Both installed 5.2 copies were byte-verified against all 154 source Python files;
the retired panel file was removed and preferences/startup files were unchanged.

Superseded on 2026-10-12: the progress and delay sliders and the Keyframe button described above were removed from the popup, and later the same day the popup itself was removed.
See "One dialog per assembly" below.

## One dialog per assembly (2026-10-12)

An assembly row has one way in: its pencil, or **Edit Assembly** in its menu.
The sliders icon, the **Assembly Controls** menu item, `molecule.assembly_controls` and its popup panel are gone.
Edit Assembly shows the build settings and, beneath Apply, Show Symmetry Axes, Realize Copies, and the Cutaway and Bend sections, which are folded until clicked.
Those act on the assembly as built, so they grey out once a setting is changed or previewed, and OK with nothing changed builds nothing.

- `test_symmetry_dialog.py`: OK with nothing changed keeps a cutaway and does not build over realized copies; OK with a changed setting or an outstanding preview rebuilds; a scripted call always builds.
- `--scenario assembly-edit` (`tests/ui/run_assembly_edit_scenarios.py`, replacing `assembly-controls`): clicks the row pencil, unfolds Cutaway and Bend by their headers, types a Cut Depth and clicks Cut Away, confirms 3 of 5 copies remain (hand-computed from a 20 A rise and a 50 A plane), presses OK and checks the cut survived and that one Undo restores all five.
- `--scenario filament` (`tests/ui/run_filament_scenarios.py`): finds Create New Cytoskeleton in the drawn Builders panel (no Start As field), opens it on a 50 nm microtubule and reads "13 strands of 6 - 78 copies" off the dialog, presses OK and counts 78 instanced copies, checks one Undo takes the subunit, its copies and its bend rig away and Redo brings the same rig back, then opens Edit Assembly on it (Subunits per Strand, Length, Strands, Stagger, Strand Twist and an open Bend section, all fitting the window), asks for 100 nm and confirms OK rebuilds 156 copies with the path kept.
- `--scenario filament-nodes` (`tests/ui/run_filament_nodes_scenarios.py`): builds an actin filament and then a microtubule, opens Edit Assembly on each (finding Nodes from Edit Bend, there being no shape row), types 6 into Nodes and steps it to 7 with the field's own arrow, counting the Empties hooked to the bend curve after each (and the instanced copies, which must not change), then checks OK keeps seven, Undo and Redo move one change at a time, the reopened dialog reads 7 and alters nothing, and a keyframed path shows a greyed field with its reason and ignores a click.
  Passes on Blender 5.0, 5.1 and 5.2.
  It then reopens from the row menu (which must not offer Assembly Controls), checks a cut filament reopens on its own settings, checks the tools grey out after a setting changes and that OK then rebuilds, checks a bent filament opens on its bend, clicks Realize Copies and checks the three copies arrive as protein rows with their chains and that OK builds nothing over them, and checks the deposited and nothing-built variants.
  The dialog is asserted to fit the window with every section open.
  Passes on Blender 5.0, 5.1 and 5.2.

## Real-time Edit Assembly (2026-10-19)

Requested: changes in Create/Edit Assembly apply as they are made, and the Apply button goes.
Every build setting (the numbers, the kind, the axis, the source and the deposited assembly, and the protein picked) rebuilds the assembly on screen through the same path OK uses; the scene settings' update callbacks do this only while a dialog session is open, and only when what is asked for differs from what is shown.
A rebuild of the same kind on the same objects writes the copies into the existing point clouds (`assembly.update_operator_points`, which now resizes them), so a 1 um microtubule (about 1,600 copies) keeps up at 90-150 ms a change and a keyed assemble factor survives.
`molecule.symmetry_preview` and its Apply button are gone.

- `test_symmetry_dialog.py`: the live cases listed in the integration table; the Cancel cases now cancel live changes.
- `--scenario assembly-edit`, `--scenario filament`, `--scenario assembly-conformations` and the main suite (`symmetry dialog live preview`): no Apply drawn, the live hint shown, a changed setting on screen before OK (four copies, a 156-copy tube, the deposited assembly picked from the menu), and ESC putting it back with the session closed. Pass on Blender 5.2.

## Filament ends, names and subunit colors (2026-10-26)

Requested: shrink a filament from its plus end, its minus end or both (barbed and pointed for actin); color and animate single subunits rather than the whole filament; a list of every subunit; rename `microtubule_copy_n` to `tubulin_dimer_n` and chains A and B to alpha and beta tubulin.
Each painted monomer is an entry in `Object.pb_filament.colors` named by its lattice site and chain, written into the point clouds as `pb_tint`; the assembly tree realizes only the tinted copies and mixes their `Color` toward the tint.
Realized copies of a whole-protein filament now carry their placement's site, so a painted subunit's protein keeps its color.
Pointing at a row lights its subunit: Blender reports the button under the mouse as `context.property` when read with the Properties region as context, so a timer the panel starts reads it and lays a highlight layer over the tints, stopping itself two seconds after the mouse leaves; highlights are taken off the point clouds while a file is written.
The panel shows only while a filament's own row is ticked in the PB Outliner, and lists that filament; its picker offers only the ticked filaments (`test_the_subunits_panel_shows_only_while_its_filament_is_ticked`, `test_the_subunits_list_shows_the_ticked_filament`, both red before the change: the panel showed with nothing ticked and the picker offered an unticked filament).
Above the list, Select All, None and Invert, and on a filament of more than one chain one button per chain: a microtubule's All Alpha Tubulin selects exactly its alpha monomers and lets beta go (`test_select_all_of_one_tubulin_selects_only_that_tubulin`, red before the change: the operator had no chain action).
The color and Strength fields below the list show the first selected subunit (its paint, else its chain's own color) and apply to every selected subunit as they change, with no Color Selected button; one change redraws the filament once, not once per subunit (`test_changing_the_color_paints_the_selected_subunits_at_once`, `test_the_strength_slider_fades_the_selected_subunits`, `test_the_color_field_shows_the_first_selected_subunit`, `test_the_same_color_again_paints_the_next_subunits`, all red before the change; `test_changing_the_color_with_nothing_selected_paints_nothing` guards the empty case). The bent-filament roundtrip builder now paints through these fields and snapshots both.

- `test_filament_subunits.py`, `test_filament_ends.py` and `test_filament_colors.py`, as in the integration table.
- `tests/roundtrip` `bent_filament`: a subunit painted at strength 0.6 and selected in the list; the snapshot digests the point clouds' `site` and `pb_tint` values as well as their attribute names, and `Scene.pb_subunit_color` is snapshotted.
- `--scenario filament`: the Alpha Tubulin and Beta Tubulin chain rows, Shrink's end names and 143 left after one off the minus end, then the Cytoskeleton Subunits panel not drawn while the microtubule is unticked in the PB Outliner and drawn with 312 rows once it is ticked, Select All, All Alpha Tubulin and All Beta Tubulin drawn above the list, three subunits colored by changing the color field alone; then the mouse walked down the Properties editor onto a list row (found by the button Blender says is hovered), that row's subunit lit and nothing else, and the highlight gone once the mouse is in the viewport; finally All Alpha Tubulin selecting the 143 alpha monomers left and no beta. Passes on Blender 5.2.

## Keyframing a filament (2026-10-19)

Requested: make a filament keyframe-able, with all its parameters.
A helical assembly is a row in Create Keyframe like a membrane; ticking it keys the molecule's transform, the bend curve and nodes, and the six numbers it is built from as `Object.pb_filament.*`.
A `frame_change_post` handler re-places the copies from the keys' values on every frame (read off the F-curves, and the bend off the depsgraph it is handed, so an animation render is right too), writing into the existing point clouds and creating nothing.
Keys on the filament object no longer lock its Nodes field or stop its path following a length change; only keys on the rig do (`bend_rig.has_keyframes(include_owner=False)`).

- `test_filament_animation.py`, as in the integration table.
- `--scenario filament`: opens Create Keyframe in a real window on the built microtubule, finds its row under the protein's name, ticks it and presses OK, and finds all six numbers and every bend node keyed. Passes on Blender 5.2.

## Cycling lives only in Create/Edit Keyframe (2026-10-13)

Reported: once a Morphset existed, Animate Scene grew a second **Cycle through Conformations** button under Keyframe Tools, beside Create/Edit Keyframe.
Every keyframing action goes through Create/Edit Keyframe, so that button is gone; cycling remains beside a checked Morphset inside the dialog, and `proteinblender.cycle_conformations` is unchanged.

- `--scenario model-morphsets` (`tests/ui/model_morphset_steps.py`, confirm keyframe steps): with a Morphset present, the drawn Animate Scene panel must not contain `proteinblender.cycle_conformations`, while the drawn Create/Edit Keyframe dialog with the Morphset checked must still offer Cycle through Conformations.
  Red before the fix with exactly that panel assertion, green after, on Blender 5.2.

## OK imports the id typed into Create New Assembly (2026-10-13)

Reported: on an empty scene, typing `1atn` into the dialog's own PDB ID field and pressing OK answered "Import a protein first - a symmetry repeats one".
The field is part of the form, so OK now does what Download would have done with it, then builds; a typed id that will not download is reported by name, and an empty field still gets the original message without touching the network.

- `test_symmetry_dialog.py`: OK with `1atn` typed imports it as a download would (`1atn_001`, one request for the mmCIF, answered offline from the new `tests/data/1atn.cif.gz`) and builds deposited assembly 1; an id that 404s reports "Could not import xxxx"; the empty-field case now also asserts no download is attempted.
  Both new cases were red before the fix with the reported message.
- `--scenario assembly-from-id` (`tests/ui/run_assembly_import_scenarios.py`): the real dialog through invoke on an empty scene, the property write the Info log recorded, RET to confirm, then the import and the built assembly checked.
  Red before the fix (OK made no request and imported nothing), green after, on Blender 5.2.

- **A hole could not be opened in a small vesicle, and a bigger one threw lipids off it.**
  Add Hole put the controller at the membrane's origin: on a 20 nm vesicle that is the center, where the default radius (0.39) reaches no lipid (0 of 4,408 moved), and a radius past the shell had no direction to push in, so 2,600 lipids left along rounding noise, up to a full vesicle radius away.
  A hole placed on the shell pushed its lipids along a straight line, which leaves a sphere (radius 0.9: 240 lipids off the shell, the farthest at 1.445 for a shell of 1.0).
  Node tree 40 pushes along the surface: round the arc on a curved membrane, to the edge of the cap the controller's sphere cuts, then onto the deformed surface, with the lipid facing that spot's normal.
  A new hole opens on the surface, facing the viewer and clear of the other holes.
  `test_membrane_holes.py` measures the drawn lipids against the sphere and against its own copy of the deformed mesh; 20 of its cases are red on node tree 39.
- **Stick to Membrane** (`membrane_builder/holes.py`): a Shrinkwrap constraint onto a hidden copy of the membrane's surface, since the membrane's own geometry depends on the hole.
  Dragged, a stuck hole's own location is brought back to where it is shown (`settle_moved_holes`).
  Doing that whenever the hole's shown place changed made it creep over a membrane with keyed deformation, ending wherever the order of scrubbing put it; `test_scrubbing_a_deforming_membrane_does_not_move_the_hole` was red until it was done only after the hole's own location changed.
- **Holes are rows under their membrane** in the PB Outliner, with a pencil (name, radius in nm, Stick to Membrane), trash, checkbox and eye.
  Found on the way and covered by `test_membrane_holes.py`: a hole deleted with X kept its slot, because that slot kept its data alive; a duplicated hole opened nothing; a renamed membrane lost its holes' owner; the tree rebuild did not re-push hole slots.
  `--scenario membrane-hole` clicks Add Hole in Edit Membrane, drags the hole round the vesicle and past its edge with the mouse, and clicks Stick to Membrane off and on in the hole's pencil.

- **Lipids stood in their holes when a membrane had more than one, and jumped as holes moved.**
  The pushers were combined by averaging their distances weighted by exp(-2 distance), and at that softness every hole had a say in every lipid of the membrane.
  Two holes 1.2 BU apart left 47 lipids standing in them, eight in a grid moved 4 lipids of 4,908, two at opposite poles of a vesicle left 326 inside, and a hole of no size or far out of reach still held the others' lipids back.
  A hole alone set its lipids down on its rim in a ring one lipid wide (0.0002 BU apart where they had stood 0.053).
  Node tree 41 opens all the patches together in eight steps and lets the lipids flow with them (`membrane_builder/lipid_flow.py`): spread evenly, squeezed out of closing gaps, every patch cleared.
  The lipids that no placing decided by one frame can move smoothly (under a moving hole's middle, at the seam between two holes) are found by how far three probes round each are torn from it, and shrink meanwhile; nothing in sight goes far in a frame (0.9 BU before, under 0.1 since, for a hole passing another by 0.02 a frame).
  Each lipid of a sheet measures in its own tangent plane, so a slope does not leave lipids standing in a hole, and what stands in a sphere after it is set down, or past the sheet's open edge, shrinks.
  Of the 80 cases in `test_membrane_many_holes.py`, 55 are red on node tree 40; the others hold on both, or guard against what drafts of tree 41 got wrong.
- **A hole in a slot the node tree already had did not open, or did not follow its handle.**
  Writing a datablock to a geometry-nodes input does not tell the dependency graph about it, and placing a new hole evaluates the scene before its slot is written.
  On a second membrane's vesicle nothing opened on 5.0 and 5.1 until the frame changed; after a hole was removed, the next one added opened on every version and stayed where it opened while it was moved.
  `gn_compat.write_modifier_socket` has the relations rebuilt when it puts another datablock in.
  `test_membrane_holes.py` covers a second membrane, a freed slot and a duplicate into one, `test_membrane_targets.py` a force field into one; the first is red on 5.0 and 5.1 and the second on all three without it.
- **A deleted protein's gap stayed in the membrane.**
  Its membrane's modifier holds the object, so it stays in the file, and the handler counted the objects in the file.
  It counts the scene's as well, and an emitter in no scene emits nothing.
- **A force field on an object with no geometry opened a gap at the membrane's origin**, where the bounds of nothing are.
- **Moving a protein with a force field switched on every geometry-nodes modifier of every membrane**, the user's own included.
  The three are covered in `test_membrane_targets.py`.

- **Each ligand is a child of its own, shown on import and named from the PDB** (2026-12-01).
  A protein's ligands were one object and one row, off until ticked, so one of them could not be hidden, deleted, recolored or moved without the rest.
  `hetero_groups.ligands_of` numbers them on the mesh (`pb_ligand`), one per residue or per chain of linked sugars, and each gets an object, a row under Ligands (swatch, pencil with a name, trash, checkbox, eye) and a line in Create Keyframe; the Ligands row has no object and acts on them all.
  `test_ligands.py` reads the PDB and mmCIF text (codes, chains, numbers, coordinates) against what Blender draws for 4BV3, 4HHB, 1ATN (as PDB and as mmCIF), 1AKE and 1UBQ; 32 of its first 34 cases were red on the old code, and each piece was then broken in turn to see its case fail.
  The mmCIF of 1ATN has no bonds between its sugars and the PDB file does, so both are there.
  Found on the way: a copy of an animated protein gave its groups the protein's animation as well, so they moved twice as far (`::test_a_copy_of_an_animated_protein_carries_its_ligands_once`), and a hidden subunit left its ligands drawn, in an assembly and realized (`::test_a_hidden_subunit_takes_its_ligands_with_it`).
  A protein duplicated, or realized into copies, after its file was reopened lost its ligands, ions and water: the copy's atoms were sorted again without the structure they came from, and no protein was found among them (`::test_a_copy_made_after_reopening_the_file_has_the_groups`).
  Create Keyframe drew an empty box under the ligands of a scene with nothing else to key (the `hetero-show` lane).
  A file saved with one Ligands object keeps it (`::test_a_file_with_one_ligands_object_still_works`).
  The `ligand_groups` save/load case has a ligand renamed, moved and colored, one deleted and the rest hidden, and `--scenario hetero-show` does the same in a real window.

- **A ligand follows its chain** (2026-12-01).
  Ligands were children of the protein, so moving a chain left its ligand behind and deleting one kept it.
  Each is parented to its chain's object now (`hetero_groups.follow_chains`), or to the domain it touches most while the chain is split; sugars in a chain of their own go with the protein chain they touch.
  `test_ligands_follow_chain.py` works out from the PDB text which chain and which residues each ligand of 4HHB and 1ATN touches, and looks at what Blender draws: a chain moved, keyed, in a puppet, hidden, split, merged, re-cut, deleted (its row, a piece of it, with X), copied, in a symmetry of its own and realized, a new pivot on either, the file reopened, and a file whose ligands are the protein's children.
  33 of its first 38 cases were red on the old code, and each piece was then broken in turn to see a case fail.
  `--scenario hetero-show` drags a chain with G and deletes one with X in a real window, with undo.
- **A domain made of an animated protein moved twice as far as the protein.**
  Its object was copied from the protein's with the protein's keys, so splitting or copying a chain, or copying the protein, put the new domains off their place on the next frame (`test_domains.py::test_a_domain_made_of_an_animated_protein_moves_with_it_once`).
- **A copied protein lost its chains when its file was reopened, and scattered its chain copies.**
  Its row in the molecule list had no chains and no domains to save, so reopened it listed none; a chain copy of the source became a child of the chain it copies and stood twice as far out, the pieces of a split one fell apart, and a chain turned in quaternions or carried by a puppet stood elsewhere than its source (`test_copy_chain.py::test_a_copied_protein_has_its_chain_copies_where_they_were` and `::test_a_copied_protein_has_its_turned_chains_where_they_were`).
- **A chain copy's eye did nothing, and its original's hid both** (`test_copy_chain.py::test_a_chain_and_its_copy_have_an_eye_each`).
- **A chain deleted with X was not noticed**: its protein's row holds the object, so it stays in the file, and the watcher counted the objects in the file (`test_ligands_follow_chain.py::test_a_chain_deleted_in_the_viewport_takes_its_ligand`).

- **Deleting a chain deleted its copies.**
  The chain's row now takes its domains, the copies of single domains listed among them, and its ligands; its chain copies, which are rows of their own, stay with theirs (`chain_utils.chain_row_members`).
  A domain parented to a deleted one stays where it is.
- **A chain, a domain or a protein deleted with X stayed in the outliner**, in puppets and in linkers, since its protein's row keeps the object in the file.
  Both routes go through `scene_manager.delete_domains` now, and a protein deleted with X takes its chains as its trash does.
  X is finished after its undo step, which can leave the protein's node tree and a ligand's parent as the deletion made them once it is undone, and the chain listed again one step further back: the undo handler puts the three right.
  A file saved with a deleted chain opens without it, and the chains of one saved without its protein's object stay.
- **A deleted chain or domain left its symmetry**: a row under the protein with nothing to repeat, and the point cloud of each deleted or split object (`assembly.forget_object`).
- **A chain deleted domain by domain stayed in its puppet when it had a copy.**
  All are in `test_delete_chain.py`, which deletes by trash and with X and looks at the objects in the file, the rows and what Blender draws; 23 of its first 29 cases were red on the old code, and each piece was then broken in turn to see a case fail.
  `--scenario hetero-show` presses X on two chains, a half chain and a protein in a real window, with undo and redo; each of the three undo repairs was left out to see it fail.

- **A pose's thumbnail was a small, cluttered screenshot that never reached the file** (2026-12-01).
  `capture_pose_preview` ran `bpy.ops.render.opengl(view_context=True)`: from the Properties editor that is the scene camera's view of the whole scene, headless it raised (swallowed by a bare `except`), the image had no user so it was not saved, and two poses with one name shared an image.
  `core/pose_thumbnail.py` now freezes the evaluated geometry of the pose's own parts (member chains and pieces, their ligands, the puppet's linkers, Morphset outputs) into a temporary scene, picks an orthographic view where every part shows and fills the frame, renders it with EEVEE inside `context.temp_override(scene=...)` (so neither the user's scene nor its frame handlers are touched), and keeps a fresh packed 512 px image with a 512 px UI preview per capture on `ScenePose.thumbnail`.
  `test_pose_thumbnails.py` paints the pose's chains and everything else in pure hues and reads the rendered pixels: nothing but the pose is drawn (inside a green-walled room), it spans 0.78-0.95 of the frame wherever the puppet stands and however it is turned, neither chain hides the other, viewport-hidden parts are left out and render-hidden ones kept, ligands and linkers are in, and an unkeyed move of an animated puppet, cube or filament bend survives Create Pose with no frame change on the user's scene.
  All 15 initial cases were red on the old code (no thumbnail; "Cannot use OpenGL render in background mode"), and 4 more cover failed-update preservation, puppet-delete stale/prune cleanup, asymmetric legacy migration, and active Bright Illustration shading.
  The `pose_library` save/load case makes a pose through Create Pose and checks the reopened image is packed, 512 px, with its custom 512 px preview and the same quadrant pixel means.
- **Opening a file stopped undo from bringing the outliner back in step.**
  `sync_molecule_list_after_undo` and `selection_sync.on_load_post` were not marked persistent, so Blender dropped them on File > Open; the suite stayed green because a later test registers the add-on again (`test_registration_contract.py::test_opening_a_file_keeps_every_handler`).
- **Ligands are listed under their chains, ticks carry down to children, and a puppet holds exactly what is ticked** (2026-12-02).
  Each ligand row sits under the row of the chain, piece or copy it follows, and no row stands for all of them: the protein's pencil shows and hides them together, and Create Keyframe keys them together under an id that is no outliner row (`{protein}_hetero_ligand`), which a file saved with one Ligands object still uses for that object's own row (`keyframe_operators._is_ligands_group`). Ions and water stay one row each.
  Ticking any row but a puppet ticks every row under it, hidden rows too; a hidden row keeps its own tick unless its parent's changes, since Blender cannot select what it hides (`selection_sync._keep_hidden_ticks`).
  A puppet takes ligands, ions and water as members: a ticked ligand rides its chain inside the puppet, an unticked one stays with the protein until its chain leaves, and one ticked alone moves with its own puppet (`hetero_groups._follow_puppets`).
  The first piece of a split chain's copy has the copy row's id, so child rows are walked by position (`protein_outliner_panel.rows_under`); walking by id looped without end.
  Create Keyframe lists each ligand by its own name beneath its protein's ligands; it had found that row by `has_domains` and dropped it.
  A ligand, ions or water row leaves a gap where a chain row has its copy and pivot buttons, so its swatch and pencil line up with the chains it is listed among.
  `test_ligand_rows_and_puppets.py` (32 cases) reads rows, ticks, Blender's selection and where the hemes of 4HHB are drawn; each of 24 deliberate breaks of the new code was seen to fail a case.
  `--scenario hetero-show` hides a heme, ticks its chain, makes a puppet of what is ticked and drags it in a real window.
- **The protein's pencil colors all of a kind at once** (2026-12-02).
  A swatch beside each of its Ligands, Ions and Water ticks colors every one of that kind through `hetero_groups.set_color`, as each one's own swatch does, so a ligand colored by element changes only its carbons; it opens on the color they share, or on grey with a note while they differ (`visual_edit.shared_group_color`), and is greyed while its kind is unticked.
  `test_hetero_styles.py::test_the_protein_pencil_colors_the_carbons_of_every_ligand` reads every ligand's drawn colors (carbons blue, other elements as before, ions and protein untouched, each row's swatch blue), `::test_the_protein_pencil_colors_its_ions_and_its_water` and `::test_the_protein_pencil_shows_their_color_or_says_they_differ` the rest; all four were red before the fields existed.
  `--scenario hetero-show` opens the pencil while EX-527 is magenta and the others green, sees the note, picks one color and presses OK in a real window.
- **A split, a merge or a moved cut listed a chain's heme where it had been** (2026-12-02).
  The split and merge operators and the Edit Chain layout list their new pieces inside the `restructuring()` scope, and the scope hands each ligand to the piece it touches most only as it closes, so the list left a heme under the protein (split, merge) or under the piece it had left (a moved cut) until something listed the rows again; the Ligands row had taken in the hemes left without a piece, which hid the first two.
  The scope now lists the rows again when it settled ligands after a listing made inside it (`scene_manager.outliner_listings`).
  `test_ligand_rows_and_puppets.py::test_a_heme_is_listed_where_it_went_as_soon_as_its_chain_is_cut` (split, merge, moved cut) reads the list the edit leaves, without listing it again, and was red on the old code in all three.
- **A residue the file puts in a chain's sequence is part of the chain** (2026-12-02).
  1ATN's chain A starts with ACE, an acetyl cap bonded to Asp 1 and listed in its SEQRES, before its TER and with a `label_seq_id`; it was listed as a ligand and left behind when the chain moved.
  `hetero_groups.mark_chain_residues` marks a residue that is no amino acid or nucleotide as chain when the file puts it in a chain's sequence (mmCIF `label_seq_id`, or before the chain's TER in a PDB file) and it is bonded (within 1.9 A) to a standard residue of that chain; water and single atoms never join. Across the 19 structure fixtures only the ACE caps of 1ATN and 1OUT changed.
  Domain ranges start at 1, so the piece that starts a chain draws from the chain's lowest residue, such as the cap at 0 (`chain_utils.drawn_residue_min`), in every place that sets a piece's range: making and re-ranging domains, the Split Domain popup's preview and its cancel, and Edit Chain's live preview.
  `test_chain_sequence.py` counts chain A's drawn atoms against the PDB text before its TER, checks the ligand lists of 1ATN (PDB and mmCIF) and of 1OUT's assembly, and rewrites 1ATN twice: with chain A's TER after its ATP (listed but not bonded, so still a ligand) and with the cap after the TER (bonded but not listed, as a covalent inhibitor is written, so a ligand).
  It also counts what the Split Domain preview and Edit Chain's preview draw against the same text; a cancelled preview had put back the plain start and dropped the cap (2908 atoms, not 2911).
  Of 16 deliberate breaks of this and the listing fix above, 15 failed a case; the one left, dropping the TER reader's reset at each MODEL, changes nothing in a real file, whose models repeat the same residues.
