"""Bending controls for DNA/RNA molecules.

The rig itself - a Bezier curve, control-node Empties, and the hooks tying
them together - lives in :mod:`proteinblender.core.bend_rig`, shared with the
Symmetry panel's helical filament bend. This module is the DNA-specific half:
what the curve is *for*.

The difference is the whole reason they are separate modules. DNA hands its
curve to a Blender **Curve modifier** and deforms the strand, which is right
for a continuous double helix - it genuinely bends. A filament of rigid
protein subunits instead *samples* the curve and re-places each subunit, which
is why ``core/symmetry_bend.py`` exists rather than reusing this.

Operators here:

  * `dna_add_bend`         – shifts the molecule's pivot to its bottom (so all
    vertices live in +Z object-space), creates a Bezier curve along the
    helix axis, and attaches a Blender Curve modifier on the DNA mesh so
    the helix follows the curve in real time.
  * `dna_edit_bend`        – places N Empty objects evenly along the curve's
    arc length and hooks each one to a Bezier point via a Hook modifier on
    the curve. Selects all of them so the user can grab them with Blender's
    standard transform gizmo (click / shift-click for multi-select).
  * `dna_set_bend_resolution` – changes N (number of control nodes),
    resampling the existing curve shape so the user's bend is preserved.
  * `dna_finish_bend_edit` – deselects nodes and re-activates the parent
    DNA. Empties stay in the scene so the bend persists.
  * `dna_toggle_bend_curve` – shows / hides the guide curve.
  * `dna_remove_bend`      – removes the modifier, deletes the curve and
    all bend nodes, restores the (vertically) flat helix.

The DNA stores:
  * `pb_bend_curve_name`   – the bend Bezier curve object's name.
  * `pb_bend_node_names`   – JSON list of the control-node Empty names.
"""

import bpy
from bpy.app.handlers import persistent
from bpy.props import IntProperty
from bpy.types import Operator
from mathutils import Vector

from ..core import bend_rig, domain_space


# Custom property keys on the DNA object
BEND_CURVE_PROP = "pb_bend_curve_name"
BEND_NODES_PROP = "pb_bend_node_names"
PIVOT_SHIFTED_PROP = "pb_bend_pivot_shifted"

# Modifier names
_CURVE_MOD = "DNA Bend"
_HOOK_PREFIX = "Hook_BP"

# Resolution range for the control-node count. Re-exported from the shared rig
# so the DNA dialog and the Symmetry panel cannot drift apart on what counts as
# a usable number of handles.
RES_MIN = bend_rig.RES_MIN
RES_MAX = bend_rig.RES_MAX
RES_DEFAULT = bend_rig.RES_DEFAULT

#: How the shared rig identifies DNA's curves and nodes. ``curve_suffix`` and
#: ``node_label`` must stay distinct from the filament rig's, or one feature's
#: orphan sweep would delete the other's objects.
SPEC = bend_rig.BendRigSpec(
    kind="dna",
    curve_prop=BEND_CURVE_PROP,
    nodes_prop=BEND_NODES_PROP,
    curve_suffix="_BendCurve",
    node_label="Bend Node",
    hook_prefix=_HOOK_PREFIX,
    curve_bevel=0.005,
    node_display_size=0.04,
    node_display_type="SPHERE",
    owner_test=lambda obj: bool(obj.get("pb_is_nucleic_acid", False)),
)


# ---------------------------------------------------------------------------
# Origin helpers
# ---------------------------------------------------------------------------
#
# A molecule's origin is not its *mesh* origin. MolecularNodes' modifier
# translates every atom by ``-Pivot``, so the strand the user sees sits at
# ``matrix_world @ (co - pivot)`` (see core/domain_space). The whole bend rig
# lives downstream of that modifier - the Curve modifier deforms the geometry
# the node tree emits - so every coordinate here is in *pivot-applied* object
# space, and the origin is moved by moving the pivot, never the mesh.
#
# Reading raw ``mesh.vertices`` z values as if they were object space is what
# put the control nodes half a helix above the strand.


def _strand_z_extent(obj):
    """Object-space Z extent of the rendered strand (pivot applied)."""
    mesh = obj.data
    if not mesh or not mesh.vertices:
        return None
    pivot_z = domain_space.get_pivot(obj).z
    z_vals = [v.co.z - pivot_z for v in mesh.vertices]
    return min(z_vals), max(z_vals)


def _move_origin_to(obj, z_local) -> bool:
    """Move the origin to object-space height *z_local* along the strand's
    axis. The atoms stay exactly where they are - only the origin (and with
    it the object's location) moves. Returns True if it moved."""
    if abs(z_local) < 1e-6:
        return False
    return domain_space.set_pivot_world(
        obj, obj.matrix_world @ Vector((0.0, 0.0, z_local)))


def shift_origin_to_bottom(obj) -> None:
    """Put the origin on the strand's lowest atom, so the whole strand lives
    in +Z of the origin - the space the bend curve is built in."""
    extent = _strand_z_extent(obj)
    if extent is None:
        return
    if _move_origin_to(obj, extent[0]):
        obj[PIVOT_SHIFTED_PROP] = True


def restore_origin_to_centre(obj) -> None:
    extent = _strand_z_extent(obj)
    if extent is None:
        return
    _move_origin_to(obj, 0.5 * (extent[0] + extent[1]))
    obj.pop(PIVOT_SHIFTED_PROP, None)


# ---------------------------------------------------------------------------
# Lookups
# ---------------------------------------------------------------------------


def get_bend_curve(dna_obj):
    return bend_rig.get_curve(SPEC, dna_obj)


def get_bend_nodes(dna_obj):
    """Return list of control-node Empty objects (in order). Filters dangling
    references."""
    return bend_rig.get_nodes(SPEC, dna_obj)


def dna_has_keyframes(dna_obj):
    """True iff the DNA mesh, its bend curve, or any of its bend control nodes
    has at least one transform F-curve key.

    Used by the Builders panel to lock structural changes (add/remove bend,
    change node count) once the strand is animated — those operations rebuild
    the rig from scratch, which orphans the F-curves keyed against the old
    nodes/curve/origin and silently corrupts the animation.
    """
    return bend_rig.has_keyframes(SPEC, dna_obj)


def get_dna_for_curve(curve_obj):
    """Reverse lookup: which DNA molecule owns this bend curve?"""
    return bend_rig.owner_of_curve(SPEC, curve_obj)


def get_dna_for_node(node_obj):
    """Reverse lookup: which DNA molecule owns this bend node?"""
    return bend_rig.owner_of_node(SPEC, node_obj)


def _resolve_dna(obj):
    """Return the DNA molecule for *obj*: either *obj* itself if it's a DNA
    mesh, or the DNA that owns *obj* as a bend node. Returns None otherwise.

    Operators that accept either the DNA mesh or one of its bend control
    nodes as the active object use this to find the underlying molecule.
    """
    return bend_rig.resolve_owner(SPEC, obj)


# ---------------------------------------------------------------------------
# Curve construction & resampling
# ---------------------------------------------------------------------------


def _create_bend_curve(name, dna_obj, height, n_points=RES_DEFAULT):
    """The guide curve, straight up the strand's own +Z."""
    return bend_rig.create_curve(
        SPEC, dna_obj, name,
        bend_rig.straight_points(height, n=n_points, direction=(0.0, 0.0, 1.0)))


def _add_curve_modifier(dna_obj, curve_obj):
    existing = dna_obj.modifiers.get(_CURVE_MOD)
    if existing is not None:
        dna_obj.modifiers.remove(existing)
    mod = dna_obj.modifiers.new(_CURVE_MOD, "CURVE")
    mod.object = curve_obj
    mod.deform_axis = "POS_Z"
    return mod


def _set_aligned_handles_along_path(spline, factor=0.3):
    bend_rig.set_aligned_handles_along_path(spline, factor)


def _resample_curve_arc_length(curve_obj, n_points):
    bend_rig.resample_curve_arc_length(curve_obj, n_points)


# ---------------------------------------------------------------------------
# Control-node (Empty) management
# ---------------------------------------------------------------------------


def _remove_hook_modifiers(curve_obj):
    bend_rig.remove_hook_modifiers(SPEC, curve_obj)


def _remove_bend_nodes(dna_obj):
    """Delete all control-node empties referenced by the DNA, plus their
    hook modifiers on the bend curve."""
    bend_rig.remove_nodes(SPEC, dna_obj)


def _create_bend_nodes(dna_obj, curve_obj, n_points):
    """Create n_points control-node empties along the curve, hook each one
    to the corresponding bezier point. Assumes the curve already has
    n_points bezier points (call _resample_curve_arc_length first)."""
    bend_rig.create_nodes(SPEC, dna_obj, curve_obj, n_points)


def bake_evaluated_curve_shape(curve_obj):
    """Write the user's hook-deformed bend back into the curve's static
    ``bezier_points``. See ``core.bend_rig.bake_evaluated_curve_shape`` for why
    the obvious evaluated-curve read is a silent no-op.

    Bug this exists for (tester report, Windows): adding a 4th bend node
    after one of the original 3 had been moved made the DNA snap back to
    origin, because the rebuild resampled a curve that still described a
    straight line.
    """
    bend_rig.bake_evaluated_curve_shape(curve_obj)


def _rebuild_bend_nodes(dna_obj, n_points):
    """Tear down & recreate the bend node system at a new resolution while
    preserving the curve's current shape via arc-length resampling."""
    bend_rig.rebuild_nodes(SPEC, dna_obj, n_points)


# ---------------------------------------------------------------------------
# Public API used by other modules (e.g. update_dna)
# ---------------------------------------------------------------------------


def capture_bend_animation(dna_obj):
    """Take custody of the animation on a strand and its bend control nodes,
    so :func:`restore_bend_animation` can put it back after a rebuild.

    ``update_dna`` deletes the molecule object and ``reattach_after_rebuild``
    recreates the control-node Empties from scratch. Both carry the F-curves
    that make a bend *animate*, so without this every keyframe the user set was
    silently discarded the next time they opened the strand's edit dialog and
    pressed OK. The bend CURVE survives the rebuild as the same object, so its
    keys need no handling here - which is exactly why the Animate panel kept
    listing the frames while nothing moved.
    """
    stash = bend_rig.capture_animation(SPEC, dna_obj)
    # Keyed by "dna" historically; kept so a stash captured by an older build
    # still restores.
    return {"dna": stash.get("owner"), "nodes": stash.get("nodes", [])}


def restore_bend_animation(new_dna_obj, stash):
    """Re-bind the actions captured by :func:`capture_bend_animation`."""
    if not stash:
        return
    bend_rig.restore_animation(
        SPEC, new_dna_obj,
        {"owner": stash.get("dna"), "nodes": stash.get("nodes") or []})


def reattach_after_rebuild(new_dna_obj, curve_obj):
    """Re-establish the bend after `update_dna` rebuilds the DNA mesh.

    The curve survives the rebuild because we held a separate reference
    to it before deleting the old molecule. The control-node Empties do
    NOT — they were linked to the old DNA's collection, which was purged
    with the molecule, and their hook modifiers on the curve are now
    pointing at deleted data. We rebuild them from the curve's bezier
    points (the canonical source of the bend shape).
    """
    if curve_obj is None:
        return
    shift_origin_to_bottom(new_dna_obj)
    _add_curve_modifier(new_dna_obj, curve_obj)
    new_dna_obj[BEND_CURVE_PROP] = curve_obj.name

    # Re-parent the curve to the new DNA object AND snap its local transform
    # to identity. This makes the curve sit exactly at the DNA's pivot —
    # which, after shift_origin_to_bottom, is the bottom of the strand.
    # Without this, the curve retains its OLD world position and floats
    # below the new (longer) strand once the bbox-centre correction shifts
    # the new DNA into place.
    import mathutils
    curve_obj.parent = new_dna_obj
    curve_obj.matrix_parent_inverse = mathutils.Matrix.Identity(4)
    curve_obj.location = (0.0, 0.0, 0.0)
    curve_obj.rotation_euler = (0.0, 0.0, 0.0)
    curve_obj.scale = (1.0, 1.0, 1.0)

    splines = curve_obj.data.splines if curve_obj.data else None
    if not splines or len(splines) == 0:
        return
    spline = splines[0]
    n_points = len(spline.bezier_points)
    if n_points < RES_MIN:
        return

    # Resize the curve along Z to span the new DNA's height. The curve's
    # bezier points were sized to the OLD DNA's height; without this
    # rescale, a longer/shorter sequence leaves the curve floating off
    # the strand. X/Y deformation (the user's bend) is preserved.
    #
    # We rescale only the *control point* Z values, then regenerate the
    # bezier handles from scratch via _set_aligned_handles_along_path —
    # blindly rescaling the existing handles can leave them overshooting
    # adjacent control points, which makes the Curve modifier compress or
    # loop the strand even though the control points are correctly placed.
    extent = _strand_z_extent(new_dna_obj)
    if extent is not None:
        new_height = extent[1] - extent[0]
        old_z_max = max(bp.co.z for bp in spline.bezier_points)
        if old_z_max > 1e-6 and new_height > 1e-6 and abs(new_height - old_z_max) > 1e-4:
            scale_z = new_height / old_z_max
            for bp in spline.bezier_points:
                bp.co.z *= scale_z
            _set_aligned_handles_along_path(spline)
            curve_obj.data.update_tag()

    # Sweep up any stale node Empties still parented to the curve. These
    # may exist as orphans (their old collection was deleted) or have been
    # re-homed to another collection — either way they're broken handles.
    # Match both the old "_BendNode00" naming and the new "Bend Node 1"
    # so legacy .blend files still get cleaned up.
    for ob in list(bpy.data.objects):
        if (ob.type == "EMPTY"
                and ob.parent == curve_obj
                and ("_BendNode" in ob.name or "Bend Node " in ob.name)):
            try:
                bpy.data.objects.remove(ob, do_unlink=True)
            except Exception:
                pass

    # Drop the curve's now-stale hook modifiers; _create_bend_nodes will
    # rebuild a fresh set keyed to the new Empties.
    _remove_hook_modifiers(curve_obj)

    _create_bend_nodes(new_dna_obj, curve_obj, n_points)


def cleanup_bend_curve(dna_obj):
    """Full teardown: remove modifier, delete nodes, delete curve."""
    # The Curve modifier is the DNA-specific half of the rig, so it comes off
    # here rather than in the shared teardown. Taking it off first means the
    # strand is never left deforming along a curve that has just been deleted.
    modifier = dna_obj.modifiers.get(_CURVE_MOD)
    if modifier is not None:
        dna_obj.modifiers.remove(modifier)

    bend_rig.remove_rig(SPEC, dna_obj)


# ---------------------------------------------------------------------------
# Pose capture & restore (spline bending)
# ---------------------------------------------------------------------------


def dna_molecules_drawn_by(objects):
    """Return ``[(molecule_id, dna_obj), ...]`` for DNA/RNA builder strands
    present among ``objects``."""
    from ..utils.scene_manager import ProteinBlenderScene

    names = {obj.name for obj in objects if obj is not None}
    if not names:
        return []
    found = []
    seen = set()
    for molecule_id, molecule in ProteinBlenderScene.get_instance().molecules.items():
        try:
            obj = molecule.object
        except ReferenceError:
            continue
        if (obj is None or obj.name not in names
                or not obj.get("pb_is_nucleic_acid", False)
                or molecule_id in seen):
            continue
        seen.add(molecule_id)
        found.append((molecule_id, obj))
    return found


def _curve_hooks_by_point(curve_obj):
    """Return ``{point_index: hook_modifier}`` for Hook modifiers on ``curve_obj``."""
    if curve_obj is None:
        return {}
    by_point = {}
    for mod in curve_obj.modifiers:
        if mod.type != "HOOK" or mod.object is None:
            continue
        indices = list(mod.vertex_indices)
        if not indices:
            continue
        by_point[indices[0] // 3] = mod
    return by_point


def _get_hook_node_delta(curve_obj, hook):
    """Curve-local deformation matrix applied by ``hook`` to its Bezier point.

    When ``hook.object`` is parented to ``curve_obj`` (the standard bend rig),
    ``curve_obj.matrix_world`` cancels out algebraically so moving or rotating a
    parent puppet controller introduces zero floating-point roundtrip noise
    (which would otherwise flip a straight +Z curve's Frenet normal by 180°).
    """
    node = hook.object
    if node.parent == curve_obj:
        return node.matrix_parent_inverse @ node.matrix_basis @ hook.matrix_inverse
    return curve_obj.matrix_world.inverted() @ node.matrix_world @ hook.matrix_inverse


def _set_hook_node_delta(curve_obj, hook, h_mat):
    """Set ``hook.object``'s transform so ``hook`` applies curve-local matrix ``h_mat``."""
    node = hook.object
    if node.parent == curve_obj:
        node.matrix_basis = (
            node.matrix_parent_inverse.inverted() @ h_mat @ hook.matrix_inverse.inverted()
        )
    else:
        node.matrix_world = curve_obj.matrix_world @ h_mat @ hook.matrix_inverse.inverted()


def _matrix_to_list(mat):
    return [[float(v) for v in row] for row in mat]


def _matrices_close(mat_a, mat_b, tol=1e-4):
    for r in range(4):
        for c in range(4):
            if abs(float(mat_a[r][c]) - float(mat_b[r][c])) > tol:
                return False
    return True


def _base_points_of_curve(curve_obj):
    if curve_obj is None or curve_obj.data is None or not curve_obj.data.splines:
        return []
    spline = curve_obj.data.splines[0]
    if spline.type != "BEZIER":
        return []
    return [
        {
            "co": [float(v) for v in bp.co],
            "hl": [float(v) for v in bp.handle_left],
            "hr": [float(v) for v in bp.handle_right],
        }
        for bp in spline.bezier_points
    ]


def _points_match(pts_a, pts_b, tol=1e-4):
    if len(pts_a) != len(pts_b):
        return False
    for a, b in zip(pts_a, pts_b):
        for key in ("co", "hl", "hr"):
            va, vb = a.get(key), b.get(key)
            if not va or not vb or len(va) != 3 or len(vb) != 3:
                return False
            if any(abs(float(x) - float(y)) > tol for x, y in zip(va, vb)):
                return False
    return True


def _base_points_are_straight(base_points, tol=1e-4):
    """True if every Bezier point and handle lies on the +Z axis (X == Y == 0)."""
    if len(base_points) < 2:
        return True
    for pt in base_points:
        for key in ("co", "hl", "hr"):
            v = pt.get(key)
            if not v or len(v) != 3:
                return False
            if abs(float(v[0])) > tol or abs(float(v[1])) > tol:
                return False
    return True


def capture_pose_state(dna_obj):
    """Capture a DNA/RNA strand's pivot and spline bend state as plain JSON-able data.

    Returns a dict for every valid nucleic-acid object (even when unbent), so
    applying an unbent pose to a strand that later gained a bend rig straightens
    the curve and compensates for the bottom-pivot shift.
    """
    if dna_obj is None or not dna_obj.get("pb_is_nucleic_acid", False):
        return None
    bpy.context.view_layer.update()
    pivot = domain_space.get_pivot(dna_obj)
    curve_obj = get_bend_curve(dna_obj)
    has_bend = (
        curve_obj is not None
        and _CURVE_MOD in dna_obj.modifiers
        and curve_obj.data is not None
        and len(curve_obj.data.splines) > 0
        and curve_obj.data.splines[0].type == "BEZIER"
        and len(curve_obj.data.splines[0].bezier_points) >= 2
    )
    state = {
        "pivot": [float(pivot.x), float(pivot.y), float(pivot.z)],
        "has_bend": bool(has_bend),
    }
    if not has_bend:
        return state

    spline = curve_obj.data.splines[0]
    base_points = _base_points_of_curve(curve_obj)
    effective = bend_rig.effective_bezier_points(curve_obj)
    bezier_points = []
    for idx, (co, hl, hr) in enumerate(effective):
        bp = spline.bezier_points[idx]
        bezier_points.append({
            "co": [float(v) for v in co],
            "hl": [float(v) for v in hl],
            "hr": [float(v) for v in hr],
            "hl_type": str(bp.handle_left_type),
            "hr_type": str(bp.handle_right_type),
            "tilt": float(bp.tilt),
        })

    hooks_by_pt = _curve_hooks_by_point(curve_obj)
    nodes = []
    for idx, node in enumerate(get_bend_nodes(dna_obj)):
        hook = hooks_by_pt.get(idx)
        if hook is not None and hook.object == node:
            hook_delta = _get_hook_node_delta(curve_obj, hook)
        else:
            hook_delta = None
        nodes.append({
            "name": node.name,
            "matrix_basis": _matrix_to_list(node.matrix_basis),
            "hook_delta": _matrix_to_list(hook_delta) if hook_delta is not None else None,
        })

    state.update({
        "curve_name": curve_obj.name,
        "base_points": base_points,
        "bezier_points": bezier_points,
        "nodes": nodes,
    })
    return state


def bend_state_differs(state_a, state_b, tol=1e-4) -> bool:
    """True when two captured DNA/RNA bend states produce different strand shapes."""
    from mathutils import Matrix

    a = state_a or {}
    b = state_b or {}
    a_bent = bool(a.get("has_bend", False))
    b_bent = bool(b.get("has_bend", False))
    if not a_bent and not b_bent:
        return False

    ident = Matrix.Identity(4)

    def _is_nontrivially_bent(st):
        if not st.get("has_bend", False):
            return False
        pts = st.get("bezier_points") or []
        if not _base_points_are_straight(pts, tol=tol):
            return True
        for pt in pts:
            if abs(float(pt.get("tilt", 0.0))) > tol:
                return True
        for nd in st.get("nodes") or ():
            hd = nd.get("hook_delta")
            if hd is not None and not _matrices_close(Matrix(hd), ident, tol=tol):
                return True
        return False

    if a_bent != b_bent:
        return _is_nontrivially_bent(a if a_bent else b)

    pts_a = a.get("bezier_points") or []
    pts_b = b.get("bezier_points") or []
    if not _points_match(pts_a, pts_b, tol=tol):
        return True
    for pa, pb in zip(pts_a, pts_b):
        if abs(float(pa.get("tilt", 0.0)) - float(pb.get("tilt", 0.0))) > tol:
            return True

    nodes_a = a.get("nodes") or []
    nodes_b = b.get("nodes") or []
    if len(nodes_a) != len(nodes_b):
        return True
    for na, nb in zip(nodes_a, nodes_b):
        hda, hdb = na.get("hook_delta"), nb.get("hook_delta")
        if hda is not None and hdb is not None:
            if not _matrices_close(Matrix(hda), Matrix(hdb), tol=tol):
                return True
        elif (hda is None) != (hdb is None):
            return True
    return False


def _replace_curve_spline_points(curve_obj, bezier_points):
    """Overwrite ``curve_obj``'s first Bezier spline from serialized point dicts."""
    curve_data = curve_obj.data
    if curve_data is None or not bezier_points:
        return
    if curve_data.splines:
        curve_data.splines.remove(curve_data.splines[0])
    spline = curve_data.splines.new("BEZIER")
    triples = [
        (Vector(p["co"]), Vector(p["hl"]), Vector(p["hr"]))
        for p in bezier_points
    ]
    bend_rig.set_bezier_points(spline, triples)
    for bp, p in zip(spline.bezier_points, bezier_points):
        hl_type = p.get("hl_type")
        hr_type = p.get("hr_type")
        if hl_type:
            bp.handle_left_type = hl_type
        if hr_type:
            bp.handle_right_type = hr_type
        bp.tilt = float(p.get("tilt", 0.0))
    curve_data.update_tag()


def _apply_node_twist_deltas(curve_obj, saved_nodes, saved_bezier_points):
    """Apply residual rotational/scale twist from ``saved_nodes`` onto freshly
    created hook nodes (whose rest positions already match ``saved_bezier_points``)."""
    from mathutils import Matrix

    hooks_by_pt = _curve_hooks_by_point(curve_obj)
    for idx, node_rec in enumerate(saved_nodes or ()):
        hd = node_rec.get("hook_delta")
        if hd is None or idx >= len(saved_bezier_points):
            continue
        hook = hooks_by_pt.get(idx)
        if hook is None or hook.object is None:
            continue
        h_mat = Matrix(hd)
        lin = h_mat.to_3x3().to_4x4()
        if _matrices_close(lin, Matrix.Identity(4), tol=1e-4):
            continue
        co_eff = Vector(saved_bezier_points[idx]["co"])
        h_twist = Matrix.Translation(co_eff) @ lin @ Matrix.Translation(-co_eff)
        _set_hook_node_delta(curve_obj, hook, h_twist)


def apply_pose_state(dna_obj, state, *, compensate_pivot: bool = True) -> bool:
    """Restore a captured DNA/RNA spline bend state onto ``dna_obj``.

    Handles:
    - Same bend rig (fast path: updates hook node transforms directly via exact
      curve-local hook deformation matrices — works at any puppet location/rotation
      and preserves node twist/scale without rebuilding hooks or breaking F-curves).
    - Pose captured before Add Bend applied to a strand that now has a bend rig
      (straightens hooks to zero deformation and compensates for bottom-pivot shift).
    - Pose captured at a different bend-node resolution or after rig rebuild
      (restores saved Bezier points and rebuilds hook nodes to match).
    - Bent pose applied after Remove Bend (re-creates the bend rig from saved points).
    """
    from mathutils import Matrix

    if not state or dna_obj is None or not dna_obj.get("pb_is_nucleic_acid", False):
        return False

    bpy.context.view_layer.update()

    # 1. Compensate for any pivot shift between capture time and current live
    #    pivot (e.g. Pose 1 captured before Add Bend, Pose 2 after Add Bend).
    #    Done BEFORE any rig rebuild so shift_origin_to_bottom preserves atoms.
    saved_pivot_raw = state.get("pivot")
    if compensate_pivot and saved_pivot_raw and len(saved_pivot_raw) == 3:
        saved_pivot = Vector(saved_pivot_raw)
        current_pivot = domain_space.get_pivot(dna_obj)
        delta_pivot = current_pivot - saved_pivot
        if delta_pivot.length > 1e-6:
            dna_obj.matrix_world = dna_obj.matrix_world @ Matrix.Translation(delta_pivot)
            bpy.context.view_layer.update()

    want_bend = bool(state.get("has_bend", False))
    curve_obj = get_bend_curve(dna_obj)
    has_live_bend = (
        curve_obj is not None
        and _CURVE_MOD in dna_obj.modifiers
        and curve_obj.data is not None
        and len(curve_obj.data.splines) > 0
        and curve_obj.data.splines[0].type == "BEZIER"
        and len(curve_obj.data.splines[0].bezier_points) >= 2
    )

    # 2. Target pose is UNBENT.
    if not want_bend:
        if not has_live_bend:
            return True
        live_base = _base_points_of_curve(curve_obj)
        hooks_by_pt = _curve_hooks_by_point(curve_obj)
        n_pts = len(live_base)
        if _base_points_are_straight(live_base) and len(hooks_by_pt) == n_pts:
            # Fast path: zero every hook's deformation without rebuilding the rig.
            ident = Matrix.Identity(4)
            for idx in range(n_pts):
                _set_hook_node_delta(curve_obj, hooks_by_pt[idx], ident)
            for bp in curve_obj.data.splines[0].bezier_points:
                bp.tilt = 0.0
            curve_obj.data.update_tag()
            bpy.context.view_layer.update()
            return True
        # Fallback: underlying spline points were baked bent — straighten & rebuild.
        extent = _strand_z_extent(dna_obj)
        height = (extent[1] - extent[0]) if extent is not None else 1.0
        straight = [
            {"co": list(co), "hl": list(hl), "hr": list(hr)}
            for co, hl, hr in bend_rig.straight_points(max(height, 1e-4), n=max(n_pts, RES_MIN))
        ]
        _remove_bend_nodes(dna_obj)
        _replace_curve_spline_points(curve_obj, straight)
        _create_bend_nodes(dna_obj, curve_obj, len(straight))
        bpy.context.view_layer.update()
        return True

    # 3. Target pose is BENT.
    saved_bezier = state.get("bezier_points") or []
    saved_base = state.get("base_points") or []
    saved_nodes = state.get("nodes") or []
    if len(saved_bezier) < 2:
        return False

    # 3a. Strand currently has no bend rig — re-create it from the saved spline.
    if not has_live_bend:
        shift_origin_to_bottom(dna_obj)
        bpy.context.view_layer.update()
        triples = [
            (Vector(p["co"]), Vector(p["hl"]), Vector(p["hr"]))
            for p in saved_bezier
        ]
        curve_obj = bend_rig.create_curve(
            SPEC, dna_obj, f"{dna_obj.name}{SPEC.curve_suffix}", triples
        )
        for bp, p in zip(curve_obj.data.splines[0].bezier_points, saved_bezier):
            bp.tilt = float(p.get("tilt", 0.0))
        _add_curve_modifier(dna_obj, curve_obj)
        dna_obj[BEND_CURVE_PROP] = curve_obj.name
        _create_bend_nodes(dna_obj, curve_obj, len(triples))
        _apply_node_twist_deltas(curve_obj, saved_nodes, saved_bezier)
        bpy.context.view_layer.update()
        return True

    # 3b. Strand already has a bend rig — check if underlying base_points & hooks match.
    live_base = _base_points_of_curve(curve_obj)
    hooks_by_pt = _curve_hooks_by_point(curve_obj)
    can_fast_apply = (
        len(saved_base) == len(live_base)
        and len(saved_nodes) == len(live_base)
        and len(hooks_by_pt) == len(live_base)
        and _points_match(live_base, saved_base)
        and all(nd.get("hook_delta") is not None for nd in saved_nodes)
    )
    if can_fast_apply:
        spline = curve_obj.data.splines[0]
        for idx, node_rec in enumerate(saved_nodes):
            hook = hooks_by_pt[idx]
            h_mat = Matrix(node_rec["hook_delta"])
            _set_hook_node_delta(curve_obj, hook, h_mat)
            if idx < len(saved_bezier):
                spline.bezier_points[idx].tilt = float(saved_bezier[idx].get("tilt", 0.0))
        curve_obj.data.update_tag()
        bpy.context.view_layer.update()
        return True

    # 3c. Fallback: resolution or baked base_points changed — restore spline & rebuild nodes.
    _remove_bend_nodes(dna_obj)
    _replace_curve_spline_points(curve_obj, saved_bezier)
    _create_bend_nodes(dna_obj, curve_obj, len(saved_bezier))
    _apply_node_twist_deltas(curve_obj, saved_nodes, saved_bezier)
    bpy.context.view_layer.update()
    return True


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------


class PROTEINBLENDER_OT_dna_add_bend(Operator):
    """Add a Bezier curve bend control to the selected DNA/RNA molecule."""

    bl_idname = "proteinblender.dna_add_bend"
    bl_label = "Add Bend Control"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None
                and obj.get("pb_is_nucleic_acid", False)
                and not obj.get(BEND_CURVE_PROP))

    def execute(self, context):
        dna = context.active_object
        if dna is None or not dna.get("pb_is_nucleic_acid", False):
            self.report({"ERROR"}, "No DNA/RNA molecule selected.")
            return {"CANCELLED"}

        # Sweep up any orphaned bend curves/nodes left behind by previously
        # deleted DNA molecules — safe to do here at well-defined moments
        # (not from a depsgraph handler, which would re-enter and freeze).
        cleanup_orphaned_bend_objects()

        shift_origin_to_bottom(dna)

        extent = _strand_z_extent(dna)
        if extent is None:
            self.report({"ERROR"}, "DNA mesh has no vertices.")
            return {"CANCELLED"}
        z_min, z_max = extent
        height = z_max - z_min
        if height <= 0:
            self.report({"ERROR"}, "DNA helix has zero height — nothing to bend.")
            return {"CANCELLED"}

        curve_obj = _create_bend_curve(
            f"{dna.name}_BendCurve", dna, height, n_points=RES_DEFAULT,
        )
        _add_curve_modifier(dna, curve_obj)
        dna[BEND_CURVE_PROP] = curve_obj.name

        # Place the control nodes immediately — there's no useful state
        # between "curve added" and "nodes placed", so combining the two
        # makes the workflow one click instead of two.
        _create_bend_nodes(dna, curve_obj, RES_DEFAULT)
        nodes = get_bend_nodes(dna)

        # Select the nodes so the user can start dragging immediately.
        try:
            if context.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
            bpy.ops.object.select_all(action="DESELECT")
        except Exception:
            pass
        for n in nodes:
            n.select_set(True)
        if nodes:
            context.view_layer.objects.active = nodes[0]

        self.report(
            {"INFO"},
            "Bend rig added — drag the control nodes to bend the strand.",
        )
        return {"FINISHED"}


class PROTEINBLENDER_OT_dna_edit_bend(Operator):
    """Place / select control nodes along the bend curve so you can drag
    them with the standard transform gizmo. Click to select, Shift-click
    to multi-select."""

    bl_idname = "proteinblender.dna_edit_bend"
    bl_label = "Edit Bend"
    bl_options = {"REGISTER", "UNDO"}

    n_points: IntProperty(
        name="Nodes",
        description="Number of control nodes (only used when first creating them)",
        default=RES_DEFAULT, min=RES_MIN, max=RES_MAX,
    )

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj is None:
            return False
        if obj.get("pb_is_nucleic_acid", False) and obj.get(BEND_CURVE_PROP):
            return True
        # Allow when a control node is active (re-select after just placing).
        if get_dna_for_node(obj) is not None:
            return True
        return False

    def execute(self, context):
        dna = _resolve_dna(context.active_object)
        if dna is None:
            self.report({"ERROR"}, "Could not resolve DNA molecule.")
            return {"CANCELLED"}
        curve_obj = get_bend_curve(dna)
        if curve_obj is None:
            self.report({"ERROR"}, "Bend curve not found.")
            return {"CANCELLED"}

        # Ensure Object Mode (subsequent ops need it)
        try:
            if context.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:
            pass

        # Create nodes if they don't exist yet
        existing_nodes = get_bend_nodes(dna)
        if not existing_nodes:
            _resample_curve_arc_length(curve_obj, self.n_points)
            _create_bend_nodes(dna, curve_obj, self.n_points)
            existing_nodes = get_bend_nodes(dna)

        # Select all nodes (active = first one, so the gizmo anchors there).
        try:
            bpy.ops.object.select_all(action="DESELECT")
        except Exception:
            pass
        for n in existing_nodes:
            n.select_set(True)
        if existing_nodes:
            context.view_layer.objects.active = existing_nodes[0]

        return {"FINISHED"}


class PROTEINBLENDER_OT_dna_set_bend_resolution(Operator):
    """Change the number of control nodes along the bend curve. Resamples
    the curve so the user's bend is preserved as faithfully as possible."""

    bl_idname = "proteinblender.dna_set_bend_resolution"
    bl_label = "Set Bend Resolution"
    bl_options = {"REGISTER", "UNDO"}

    n_points: IntProperty(
        name="Nodes",
        description="Number of control nodes",
        default=RES_DEFAULT, min=RES_MIN, max=RES_MAX,
    )

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj is None:
            return False
        if obj.get("pb_is_nucleic_acid", False) and obj.get(BEND_CURVE_PROP):
            return True
        # Allow when a control node is active
        if get_dna_for_node(obj) is not None:
            return True
        return False

    def execute(self, context):
        dna = _resolve_dna(context.active_object)
        if dna is None:
            return {"CANCELLED"}

        try:
            if context.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:
            pass

        _rebuild_bend_nodes(dna, self.n_points)

        # Re-select the new nodes so the user can keep editing.
        nodes = get_bend_nodes(dna)
        try:
            bpy.ops.object.select_all(action="DESELECT")
        except Exception:
            pass
        for n in nodes:
            n.select_set(True)
        if nodes:
            context.view_layer.objects.active = nodes[0]
        return {"FINISHED"}


class PROTEINBLENDER_OT_dna_finish_bend_edit(Operator):
    """Deselect bend nodes and re-activate the parent DNA molecule."""

    bl_idname = "proteinblender.dna_finish_bend_edit"
    bl_label = "Done Editing Bend"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj is None:
            return False
        # Active obj is a bend node, OR any selected obj is a bend node.
        if get_dna_for_node(obj) is not None:
            return True
        for o in context.selected_objects:
            if get_dna_for_node(o) is not None:
                return True
        return False

    def execute(self, context):
        dna = get_dna_for_node(context.active_object)
        if dna is None:
            for o in context.selected_objects:
                dna = get_dna_for_node(o)
                if dna is not None:
                    break
        if dna is None:
            return {"CANCELLED"}

        try:
            if context.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:
            pass

        try:
            bpy.ops.object.select_all(action="DESELECT")
        except Exception:
            pass


        dna.select_set(True)
        context.view_layer.objects.active = dna
        return {"FINISHED"}


class PROTEINBLENDER_OT_dna_toggle_bend_curve(Operator):
    """Show / hide the bend curve guide in the viewport.

    Toggles the curve's *eye* visibility (``hide_set``) — NOT its
    "disable in viewport" flag (``hide_viewport``). The bend curve is the
    target of the DNA's Curve modifier and the anchor for the hook rig;
    ``hide_viewport`` removes it from depsgraph evaluation, which on some
    Blender versions drops the Curve deformation and makes the strand snap
    back to its object-space rest position (tester report: "the DNA
    jumps down so that end is sitting at the origin"). Eye visibility keeps
    the curve fully evaluated, so hiding the guide never moves the strand.
    The curve is already ``hide_render=True`` / ``hide_select=True``, so this
    is purely a viewport-guide toggle.
    """

    bl_idname = "proteinblender.dna_toggle_bend_curve"
    bl_label = "Toggle Bend Curve"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj is None:
            return False
        if obj.get("pb_is_nucleic_acid", False) and obj.get(BEND_CURVE_PROP):
            return True
        return get_dna_for_node(obj) is not None

    def execute(self, context):
        dna = _resolve_dna(context.active_object)
        if dna is None:
            return {"CANCELLED"}
        curve_obj = get_bend_curve(dna)
        if curve_obj is None:
            self.report({"ERROR"}, "Bend curve not found.")
            return {"CANCELLED"}
        curve_obj.hide_set(not curve_obj.hide_get())
        return {"FINISHED"}


class PROTEINBLENDER_OT_dna_remove_bend(Operator):
    """Remove the bend modifier and delete the bend curve and all nodes."""

    bl_idname = "proteinblender.dna_remove_bend"
    bl_label = "Remove Bend"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj is None:
            return False
        if obj.get("pb_is_nucleic_acid", False) and obj.get(BEND_CURVE_PROP):
            return True
        if get_dna_for_node(obj) is not None:
            return True
        return False

    def execute(self, context):
        dna = _resolve_dna(context.active_object)
        if dna is None:
            return {"CANCELLED"}

        try:
            if context.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:
            pass

        cleanup_bend_curve(dna)
        restore_origin_to_centre(dna)

        try:
            bpy.ops.object.select_all(action="DESELECT")
        except Exception:
            pass
        dna.select_set(True)
        context.view_layer.objects.active = dna

        self.report({"INFO"}, "Bend removed.")
        return {"FINISHED"}


CLASSES = (
    PROTEINBLENDER_OT_dna_add_bend,
    PROTEINBLENDER_OT_dna_edit_bend,
    PROTEINBLENDER_OT_dna_set_bend_resolution,
    PROTEINBLENDER_OT_dna_finish_bend_edit,
    PROTEINBLENDER_OT_dna_toggle_bend_curve,
    PROTEINBLENDER_OT_dna_remove_bend,
)


# ---------------------------------------------------------------------------
# Orphan cleanup
# ---------------------------------------------------------------------------
#
# When the user deletes a DNA molecule the bend curve and bend-node empties
# can survive as orphans. We don't use a depsgraph handler for cleanup
# (that triggers a re-entrancy loop because removing objects from inside a
# depsgraph_update_post callback mutates the depsgraph). Instead, cleanup
# runs at deterministic moments:
#   * file load (load_post)
#   * just before creating a new bend
#   * the user's manual "Add Bend Control" / "Place Control Nodes" actions
# ---------------------------------------------------------------------------


def cleanup_orphaned_bend_objects():
    """Delete bend curves and bend nodes whose owning DNA molecule has been
    removed from `bpy.data.objects`. Safe to call from operators.

    ``_BendNode`` is the pre-rename node naming; legacy .blend files still
    contain Empties called that, and they need sweeping up too.
    """
    bend_rig.cleanup_orphans(SPEC, extra_node_patterns=("_BendNode",))


# Tracks the set of DNA-molecule names seen on the previous depsgraph
# update tick. When a name disappears (i.e., the DNA was deleted), we
# schedule a deferred cleanup via a timer to avoid mutating the depsgraph
# from inside its own update callback (which would re-enter and freeze).
_last_dna_names = None
_cleanup_pending = False


def _deferred_cleanup():
    global _cleanup_pending
    _cleanup_pending = False
    try:
        cleanup_orphaned_bend_objects()
    except Exception:
        pass
    return None  # don't re-fire


@persistent
def _on_depsgraph_update(_scene, _depsgraph):
    global _last_dna_names, _cleanup_pending
    try:
        current = {
            o.name for o in bpy.data.objects
            if o.get("pb_is_nucleic_acid", False)
        }
    except Exception:
        return

    if _last_dna_names is not None:
        deleted = _last_dna_names - current
        if deleted and not _cleanup_pending:
            _cleanup_pending = True
            try:
                # Run cleanup on a timer so we're outside the depsgraph
                # update cycle when objects get removed.
                bpy.app.timers.register(_deferred_cleanup, first_interval=0.05)
            except Exception:
                _cleanup_pending = False
    _last_dna_names = current


@persistent
def _load_post_cleanup(_dummy):
    global _last_dna_names
    _last_dna_names = None  # reset on file load
    try:
        cleanup_orphaned_bend_objects()
    except Exception:
        pass
    # Migration: older bend curves were created without hide_render=True,
    # so they would render as a thin tube in saved images. Force the flag
    # here once per file load. New curves get hide_render=True at creation
    # in _create_bend_curve, so this only matters for legacy files.
    try:
        for o in bpy.data.objects:
            if o.type == "CURVE" and o.name.endswith("_BendCurve"):
                if not o.hide_render:
                    o.hide_render = True
    except Exception:
        pass


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    if _load_post_cleanup not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_load_post_cleanup)
    if _on_depsgraph_update not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph_update)


def unregister():
    if _on_depsgraph_update in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_on_depsgraph_update)
    if _load_post_cleanup in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_load_post_cleanup)
    for cls in reversed(CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
