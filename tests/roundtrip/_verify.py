"""Subprocess verifier for save/load round-trip tests.

Launched as::

    blender <file.blend> --background --factory-startup \
        --python tests/roundtrip/_verify.py \
        -- <repo_root> <out_json> [--resave <path>] [--render]

CRITICAL ordering: the .blend is passed on the command line so Blender opens it
*before* this script runs. Registering the add-on and THEN calling
``wm.open_mainfile`` in-process is not viable - it raises
EXCEPTION_STACK_OVERFLOW on Blender 5.0/5.1 and hangs indefinitely on 5.2
(measured: killed after 9 minutes on an otherwise idle machine).

That ordering has a consequence this file exists to correct. Because the file
was already open before the add-on registered, ``load_post`` never fired, so
none of the ten handlers a real File > Open runs had executed. The previous
version of this verifier papered over that by calling
``sync_molecule_list_after_undo`` - which is registered on ``undo_post`` /
``redo_post`` and *only* there. It is not a load handler. The lane was
therefore testing the undo path and reporting on the load path.

``simulate_file_load`` below runs the real thing:

  1. every registered ``load_post`` handler, in registration order, which is
     the order Blender itself uses; then
  2. the deferred bodies those handlers schedule on ``bpy.app.timers``.

Step 2 matters because ``bpy.app.timers`` never ticks in ``--background``.
Three of the load handlers do their actual work in a deferred pass - the
molecule registry rebuild, the linker rebuild and the force-field re-apply -
so without pumping them a headless test can never observe the state a user
gets. They are pumped in the order their timers were registered (linkers,
force fields, then the registry rebuild), which reproduces the real firing
order including its quirk that linkers rebuild before the registry exists.

Everything the run learns is reported in the JSON payload - which handlers
ran, which raised, which deferred bodies were pumped - so a failure can be
attributed to a specific stage rather than to "reload broke something".
"""

import json
import os
import sys
import traceback

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []

# This module is both Blender's ``--python`` target and an ordinary import (the
# contract test reads SKIPPED_HANDLERS from it). The discriminator MUST be
# ``__name__``, not the shape of argv: the test suite itself runs as
# ``blender --background --python run_blender.py -- <pytest args>``, so argv
# after ``--`` is populated during a normal test run too. Treating that as
# script mode made an import of this module run main() and write its JSON
# payload over ``argv[1]`` - a path that, in that context, is one of the test
# files.
RUNNING_AS_SCRIPT = __name__ == "__main__" and len(argv) >= 2
REPO_ROOT = argv[0] if RUNNING_AS_SCRIPT else ""
OUT_JSON = argv[1] if RUNNING_AS_SCRIPT else ""
FLAGS = argv[2:] if RUNNING_AS_SCRIPT else []

RESAVE_PATH = None
if "--resave" in FLAGS:
    RESAVE_PATH = FLAGS[FLAGS.index("--resave") + 1]
WANT_RENDER = "--render" in FLAGS


# ---------------------------------------------------------------------------
# The real file-load lifecycle
# ---------------------------------------------------------------------------

# Load handlers deliberately not run here, each with the reason. Everything not
# listed IS run - a new handler is exercised by default rather than by
# opt-in. test_persistence_contract.py asserts each entry carries a reason.
SKIPPED_HANDLERS = {
    "create_workspace_on_load": (
        "Builds the Protein Blender workspace: duplicates a screen, closes "
        "editors and rebinds areas. It does not terminate in --background "
        "(measured: still running after 180s with --factory-startup), because "
        "the window/screen it manipulates does not exist there. It creates no "
        "persisted model state - only UI layout - and the workspace itself is "
        "covered by the foreground-ui lane, which runs under a real X display "
        "with an event loop."),
}


def _deferred_bodies():
    """The timer callbacks the load handlers schedule, in the order their
    timers are registered during a real load.

    Resolved by import rather than by inspecting ``bpy.app.timers`` because
    Blender exposes no way to enumerate registered timer functions.
    """
    bodies = []
    try:
        from proteinblender.linkers import linker_handlers
        bodies.append(("linker_rebuild", linker_handlers._deferred_linker_rebuild))
    except Exception:
        pass
    try:
        from proteinblender.membrane_builder import force_fields
        bodies.append(("force_field_reapply", force_fields._deferred_ff_reapply))
    except Exception:
        pass
    try:
        from proteinblender.utils import scene_manager
        bodies.append(("registry_reconstruct",
                       scene_manager._deferred_reconstruct_on_load))
    except Exception:
        pass
    try:
        from proteinblender.handlers import selection_sync
        bodies.append(("selection_sync_init", selection_sync._delayed_init))
    except Exception:
        pass
    return bodies


def simulate_file_load(report):
    """Run the lifecycle a real File > Open triggers, and record what happened."""
    import bpy

    handlers_run, handler_errors, skipped = [], {}, []
    for handler in list(bpy.app.handlers.load_post):
        name = getattr(handler, "__name__", repr(handler))
        if name in SKIPPED_HANDLERS:
            skipped.append(name)
            continue
        print(f"[verify] load_post -> {name}", file=sys.stderr, flush=True)
        try:
            # Blender calls load_post handlers with one argument, but hands
            # some of them a second; the embedded MolecularNodes handler
            # declares two. Match whatever the handler accepts rather than
            # recording an arity mismatch as a load failure.
            try:
                handler(None)
            except TypeError as arity:
                if "positional argument" not in str(arity):
                    raise
                handler(None, None)
            handlers_run.append(name)
        except Exception as exc:
            handler_errors[name] = f"{type(exc).__name__}: {exc}"
    report["load_post_handlers_run"] = handlers_run
    report["load_post_handler_errors"] = handler_errors
    report["load_post_handlers_skipped"] = skipped

    deferred_run, deferred_errors = [], {}
    for label, body in _deferred_bodies():
        print(f"[verify] deferred -> {label}", file=sys.stderr, flush=True)
        try:
            body()
            deferred_run.append(label)
        except Exception as exc:
            deferred_errors[label] = f"{type(exc).__name__}: {exc}"
    report["deferred_bodies_run"] = deferred_run
    report["deferred_body_errors"] = deferred_errors

    # Let the depsgraph settle so evaluated geometry and parenting are current
    # before anything is measured.
    try:
        bpy.context.view_layer.update()
    except Exception:
        pass


def _render_coverage():
    """Covered pixel count of a Cycles render of the reopened file.

    The only assertion in this lane that observes what the *user* sees rather
    than what the data claims. A file whose node trees reloaded subtly wrong
    reports full state and renders nothing.
    """
    import bpy
    import numpy as np

    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.samples = 1
    scene.cycles.device = "CPU"
    scene.render.resolution_x = scene.render.resolution_y = 96
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    out = os.path.join(os.path.dirname(OUT_JSON), "verify_render.png")
    scene.render.filepath = out

    cam_data = bpy.data.cameras.new("verify_cam")
    cam = bpy.data.objects.new("verify_cam", cam_data)
    scene.collection.objects.link(cam)
    cam.location = (0, -12, 0)
    cam.rotation_euler = (1.5707963, 0, 0)
    scene.camera = cam
    try:
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(out)
        try:
            pixels = np.array(image.pixels[:], dtype=np.float32).reshape(-1, 4)
            return int((pixels[:, 3] > 0.01).sum())
        finally:
            bpy.data.images.remove(image)
    finally:
        bpy.data.objects.remove(cam, do_unlink=True)
        bpy.data.cameras.remove(cam_data)


def main():
    out = {"ok": False, "stage": "start"}

    def checkpoint(stage):
        """Write the payload after every stage.

        A verifier that hangs or is killed still leaves a file naming the last
        stage it completed, so a stall is diagnosable instead of being an empty
        directory and a timeout.
        """
        out["stage"] = stage
        with open(OUT_JSON, "w") as handle:
            json.dump(out, handle, indent=2, default=str)
        print(f"[verify] {stage}", file=sys.stderr, flush=True)

    try:
        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)
        for extra in (os.path.join(REPO_ROOT, "tests"),
                      os.path.join(REPO_ROOT, "tests", "roundtrip")):
            if extra not in sys.path:
                sys.path.insert(0, extra)

        import bpy

        import proteinblender
        proteinblender._test_register()
        out["blender"] = bpy.app.version_string
        checkpoint("registered")

        simulate_file_load(out)
        checkpoint("load_lifecycle_simulated")

        from _snapshot import scene_snapshot
        out["snapshot"] = scene_snapshot()
        checkpoint("snapshotted")

        scene = bpy.context.scene
        if scene.get("pb_rt_pose_colors"):
            import numpy as np
            sim = scene.pb_agent_sim
            waits = [n for n in sim.cast[0].brain.nodes if n.bl_idname == "PBNodeWait"]
            assert sorted(n.wait_mode for n in waits) == ["FIXED", "RANDOM"]
            random_wait = next(n for n in waits if n.wait_mode == "RANDOM")
            assert (random_wait.wait_min_frames, random_wait.wait_max_frames) == (20, 30)
            nodes = [n for n in sim.cast[0].brain.nodes if n.bl_idname == "PBNodePose"]
            assert len(nodes) == 2
            for node in nodes:
                pose = next(p for p in scene.pose_library if p.uid == node.pose_uid)
                assert node.color_choice == pose.color_choice == pose.color_variants[0].uid
                assert pose.color_variants[0].name == ("Inactive" if node.start_here else "Active")
                assert node.color_transition == ("INSTANT" if node.start_here else "GRADUAL")
                assert node.color_frames == 6
            copies = [o for o in sim.output_collection.all_objects if o.type == 'POINTCLOUD']
            assert len(copies) == 2
            obj = bpy.data.objects[scene["pb_rt_pose_colors"]]
            color = obj.modifiers["DomainNodes"].node_group.nodes["Custom Combine Color"]
            for frame, rgb in [(10, (1, 0, 0)), (7, (.5, 0, .5)), (1, (0, 0, 1))]:
                scene.frame_set(frame)
                assert all(np.allclose(o.color[:3], rgb) for o in copies)
                assert np.allclose([color.inputs[c].default_value for c in ("Red", "Green", "Blue")], rgb)
            out["pose_colors_checked"] = True

        # Saved Morphsets must remain editable through the same Keyframes UI.
        from proteinblender.core import morphsets
        keys = morphsets.keyframes(bpy.context.scene)
        if keys and not any(r.get('pb_model_morphset') for r in morphsets.sets(bpy.context.scene)):
            edited = next(m for m in morphsets.morphs(bpy.context.scene) if m.name == 'Closing')
            end = morphsets.states(edited)[-1]
            assert end['name'] == 'Final' and end['model_name'] == 'Model 8'
            source = end['members'][0]['source']
            assert end['model_uid'] == source.pb_conformations.states[7].uid
            shared = next(m for m in morphsets.morphs(bpy.context.scene) if m.name == 'Later transition')
            assert morphsets.records(edited)[0]['object'] == morphsets.records(shared)[0]['object']
            assert morphsets.outputs(bpy.context.scene, edited[morphsets.MORPH]) == morphsets.outputs(
                bpy.context.scene, shared[morphsets.MORPH])
            frame, rows = next(iter(keys.items()))
            expected = {(m[morphsets.MORPH], slot): member['style']
                        for m in morphsets.morphs(bpy.context.scene)
                        for slot, member in enumerate(morphsets.records(m))}
            assert bpy.ops.proteinblender.create_keyframe(frame_number=int(frame), morph_items=[
                dict(visible=True, show_visibility=False, set_name='', name=uid, morph_id=uid, use_morph=True, state=value['state'],
                     members=[dict(name=str(i), visible=v) for i, v in enumerate(value['visible'])]) for uid, value in rows.items()
            ]) == {'FINISHED'}
            assert len(morphsets.outputs(bpy.context.scene)) == 2
            from proteinblender.core.visual_style import get_object_style
            for obj in morphsets.outputs(bpy.context.scene):
                assert get_object_style(obj) == expected[(obj['pb_morph_uid'], obj['pb_slot'])]

        from proteinblender.core import model_morphsets as M
        saved_models = next((r for r in morphsets.sets(bpy.context.scene)
                             if r.get(M.MANAGED) and M.source_id(r) == 'saved_models'), None)
        if saved_models is not None:
            root = saved_models
            morph = M.subject(root)
            puppet = next((r for r in bpy.context.scene.outliner_items
                           if r.item_type == 'PUPPET'
                           and root[morphsets.TAG] in r.puppet_memberships.split(',')), None)
            if puppet:
                assert root.parent == bpy.data.objects[puppet.controller_object_name]
                assert root['pb_puppet_previous_parent'] == root['pb_model_source']
            else:
                assert root.parent == root['pb_model_source']
            assert len(morphsets.states(morph)) == 10
            row = next(r for r in bpy.context.scene.outliner_items if r.item_id == root[morphsets.TAG])
            assert row.parent_id == 'saved_models' and row.indent_level == 1
            assert bpy.ops.proteinblender.create_keyframe(frame_number=75, morph_items=[dict(
                visible=True, show_visibility=False, set_name=root.name, name=morph.name,
                morph_id=morph[morphsets.MORPH], use_morph=True,
                state=morphsets.states(morph)[7]['uid'], members=[])]) == {'FINISHED'}
            assert len(morphsets.outputs(bpy.context.scene)) == 1

            from proteinblender.core.visual_style import get_object_style, get_object_color
            member_id = morph[morphsets.MORPH] + ':0'
            member_row = next(r for r in bpy.context.scene.outliner_items if r.item_id == member_id)
            assert member_row.name == 'Saved chain'
            output = morphsets.outputs(bpy.context.scene)[0]
            assert output.hide_render and output.hide_viewport
            assert get_object_style(output) == 'cartoon'
            assert max(abs(a-b) for a,b in zip(get_object_color(output), (.2,.6,.1,1))) < 1e-6
            assert not morphsets.member_visible(bpy.context.scene, member_id)
            assert bpy.ops.proteinblender.toggle_visibility(item_id=member_id) == {'FINISHED'}
            assert not output.hide_render and not output.hide_viewport
            from mathutils import Vector
            expected_pivot = root.matrix_world @ Vector((.12, .24, .36))
            assert max(abs(a-b) for a,b in zip(output.matrix_world.translation, expected_pivot)) < 1e-6, tuple(output.matrix_world.translation)
            assert bpy.ops.proteinblender.toggle_visibility(item_id=member_id) == {'FINISHED'}

        morph_ab = next((r for r in morphsets.sets(bpy.context.scene)
                         if r.get(M.MANAGED) and M.source_id(r) == 'saved_morph_ab'), None)
        if morph_ab is not None:
            # The reopened linker must still ride the morph: at frames other
            # than the saved one, each end sits on the CA Blender draws.
            import numpy as np
            import helpers as H
            scene = bpy.context.scene
            assert len(scene.pb2_linkers) == 1, "the morph linker did not survive"
            linker = scene.pb2_linkers[0]
            names = {r.item_id: r.name for r in scene.outliner_items}
            curve = bpy.data.objects[linker.curve_object_name]
            for frame in (50, 10):
                scene.frame_set(frame)
                points = curve.data.splines[0].bezier_points
                ends = (np.array(curve.matrix_world @ points[0].co),
                        np.array(curve.matrix_world @ points[-1].co))
                for end, item_id, residue in (
                        (ends[0], linker.endpoint_a_item_id, linker.endpoint_a_residue),
                        (ends[1], linker.endpoint_b_item_id, linker.endpoint_b_residue)):
                    visible = H.visible_alpha_carbon(
                        [H.morph_output_named(names[item_id])], residue)
                    assert np.allclose(end, visible, atol=1e-4), (
                        f"frame {frame}: {names[item_id]} end {end} is off its CA {visible}")
            out["morph_linker_frames_checked"] = [50, 10]

            # Take the morph away: the source chains are revealed and must be
            # drawn where the puppet carried them, measured before the save
            # from Blender's evaluated atoms (not from any add-on helper).
            expected = dict(scene['pb_rt_source_centroids'])
            assert bpy.ops.proteinblender.delete_morphset(
                morphset_id=morph_ab[morphsets.TAG]) == {'FINISHED'}
            bpy.context.view_layer.update()
            for name, centroid in expected.items():
                obj = bpy.data.objects[name]
                assert not obj.hide_viewport and not obj.hide_get(), (
                    f"{name} stayed hidden after its Morphset was deleted")
                drawn = H.evaluated_atom_positions([obj]).mean(axis=0)
                assert np.allclose(drawn, list(centroid), atol=1e-4), (
                    f"{name} came back at {drawn}, expected {list(centroid)}")
            out["morph_sources_restored"] = sorted(expected)

            # The linker stays, now joining the revealed chains: each end on an
            # atom Blender draws for its chain.
            assert len(scene.pb2_linkers) == 1, "the linker went with the Morphset"
            linker = scene.pb2_linkers[0]
            scene.frame_set(30)
            rows = {r.item_id: r for r in scene.outliner_items}
            curve = bpy.data.objects[linker.curve_object_name]
            points = curve.data.splines[0].bezier_points
            ends = (np.array(curve.matrix_world @ points[0].co),
                    np.array(curve.matrix_world @ points[-1].co))
            for end, item_id in zip(ends, (linker.endpoint_a_item_id,
                                           linker.endpoint_b_item_id)):
                row = rows.get(item_id)
                assert row is not None and row.object_name in expected, (
                    f"linker end {item_id!r} does not name a revealed chain")
                atoms = H.evaluated_atom_positions([bpy.data.objects[row.object_name]])
                gap = np.linalg.norm(atoms - end, axis=1).min()
                assert gap < 1e-4, f"linker end is {gap} off {row.object_name}'s atoms"
            out["morph_linker_kept_on_chains"] = True

        hidden_subunit = bpy.context.scene.get("pb_rt_hidden_subunit")
        if hidden_subunit is not None:
            # The reopened filament must still leave its hidden subunit out,
            # and show it where it stood once its eye is clicked again.
            import numpy as np
            import helpers as H
            from proteinblender.core import subunit_colors
            record = hidden_subunit.to_dict()
            filament = H.sm().molecules.get(record["molecule"])
            assert filament is not None, (
                f"pb_rt_hidden_subunit names {record['molecule']!r}, which this file "
                "does not have: the marker leaked in from another builder's scene")
            assert len(filament.object.pb_filament.hidden), (
                "the filament came back with no hidden subunits")
            chain = next(d.object for d in filament.domains.values()
                         if str(d.chain_id) == "A")
            spot = np.array(record["centre"])

            def near(centres):
                return any(np.linalg.norm(c - spot) < 1e-3 for c in centres)

            drawn = H.drawn_copy_centres(chain)
            assert len(drawn) == record["shown"], (len(drawn), record)
            assert not near(drawn), "the hidden subunit is drawn after reopening"
            subunit_colors.sync_roster(filament)
            row = filament.object.pb_filament.subunits[record["key"]]
            assert row.hide
            row.hide = False
            drawn = H.drawn_copy_centres(chain)
            assert len(drawn) == record["shown"] + 1 and near(drawn), (
                "showing the hidden subunit did not bring it back where it stood")
            # Put back as saved, for the resave generation.
            row.hide = True
            out["filament_hidden_checked"] = record["key"]

        restyled_subunit = bpy.context.scene.get("pb_rt_restyled_subunit")
        if restyled_subunit is not None:
            # The reopened filament must still draw its restyled subunit in
            # its own style - the one mesh among spheres - where it stood.
            import numpy as np
            import helpers as H
            record = restyled_subunit.to_dict()
            filament = H.sm().molecules.get(record["molecule"])
            assert filament is not None, (
                f"pb_rt_restyled_subunit names {record['molecule']!r}, which this "
                "file does not have")
            styles = filament.object.pb_filament.styles
            assert record["key"] in styles and styles[record["key"]].style == "cartoon", (
                f"the filament came back with styles {[(s.name, s.style) for s in styles]}")
            chain = next(d.object for d in filament.domains.values()
                         if str(d.chain_id) == "A")
            meshes = H.drawn_copy_centres(chain, kind="MESH")
            assert len(meshes) == 1, f"{len(meshes)} copies drawn as meshes after reopening"
            gap = float(np.linalg.norm(meshes[0] - np.array(record["centre"])))
            assert gap < 1e-3, f"the restyled subunit is drawn {gap} off where it stood"
            out["filament_restyled_checked"] = record["key"]

        pose_thumbnail = bpy.context.scene.get("pb_rt_pose_thumbnail")
        if pose_thumbnail is not None:
            # A pose's picture must come back with the file: packed, at full
            # size, its UI preview still the full-size one written at capture
            # (Blender's own preview would be 256 px), and the same pixels.
            import numpy as np
            record = pose_thumbnail.to_dict()
            pose = next((p for p in bpy.context.scene.pose_library
                         if p.uid == record["uid"]), None)
            assert pose is not None, (
                f"no pose with uid {record['uid']!r} after reopening")
            image = pose.thumbnail
            assert image is not None, "the pose came back without its thumbnail"
            assert image.name == record["image"], (image.name, record["image"])
            assert image.packed_file is not None, "the thumbnail is no longer packed"
            assert tuple(image.size) == (512, 512), tuple(image.size)
            preview = image.preview
            assert preview is not None and tuple(preview.image_size) == (512, 512), (
                f"the UI preview came back at "
                f"{tuple(preview.image_size) if preview else None}")
            assert preview.is_image_custom, "the full-size preview was regenerated"
            pixels = np.empty(512 * 512 * 4, dtype=np.float32)
            image.pixels.foreach_get(pixels)
            grid = pixels.reshape(512, 512, 4)
            mean = grid.reshape(-1, 4).mean(axis=0)
            assert np.allclose(mean, record["mean"], atol=0.01), (
                f"thumbnail pixels changed: mean {mean.tolist()} vs {record['mean']}")
            if "quads" in record:
                quads = [
                    float(grid[:256, :256, :3].mean()),
                    float(grid[:256, 256:, :3].mean()),
                    float(grid[256:, :256, :3].mean()),
                    float(grid[256:, 256:, :3].mean()),
                ]
                assert np.allclose(quads, list(record["quads"]), atol=0.01), (
                    f"thumbnail quadrant means changed: {quads} vs {list(record['quads'])}")
            out["pose_thumbnail_checked"] = record["image"]

        if WANT_RENDER:
            try:
                out["render_covered_pixels"] = _render_coverage()
            except Exception as exc:
                out["render_error"] = f"{type(exc).__name__}: {exc}"

        if RESAVE_PATH:
            # Generation 2: save the reopened file straight back out. The
            # original data-loss bug degraded state *on load* and then
            # persisted the degradation on the next save, which one
            # save/load cycle structurally cannot detect.
            bpy.ops.wm.save_as_mainfile(filepath=RESAVE_PATH)
            out["resaved"] = RESAVE_PATH
            checkpoint("resaved")

        out["ok"] = True
    except Exception as exc:
        out["error"] = str(exc)
        out["traceback"] = traceback.format_exc()

    out["stage"] = "done" if out["ok"] else out.get("stage", "failed")
    with open(OUT_JSON, "w") as handle:
        json.dump(out, handle, indent=2, default=str)


if RUNNING_AS_SCRIPT:
    main()
