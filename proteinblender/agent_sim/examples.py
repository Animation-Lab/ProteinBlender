"""Worked biological Agent Simulation examples built strictly through public operators.

Examples:
- ``ADK``: Adenylate Kinase (4AKE / 1AKE) — 2-state open/closed conformational
  switching while diffusing (with genuine crystallographic 1AKE LID closure when
  the bundled structure is present).
- ``EFTU``: EF-Tu / EF-Ts (1EFU / 1EFC) — hinged domain binding & release with
  passive partner diffusion (using deposited 1EFU complex + crystallographic 1EFC
  free G-domain conformation).
- ``ECORV``: EcoRV + Duplex DNA (1RVA / 1RVC) — full enzyme turnover cycle with
  competing ES Wait race (Unbind vs. Commit), genuine 1RVC cleaved product complex,
  and ``React (Split)`` producing two complementary duplex halves (DNA_P1 + DNA_P2).

All CollectionProperty rows (outliner items, poses, cast rows, brain nodes) are
addressed strictly via cached plain Python IDs / UIDs / names — never held across
operators or collection additions.
"""

import logging
import math
from pathlib import Path

import bpy
from mathutils import Matrix, Vector

from . import bake, docking, geometry

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Structure resolution & public operator helpers (zero stale RNA refs)
# ---------------------------------------------------------------------------

def _find_local_structure(stem: str) -> str:
    """Search repository ``tests/data/`` (and add-on data dirs) for ``<stem>.pdb/.cif``."""
    here = Path(__file__).resolve()
    candidates = [
        here.parents[2] / "tests" / "data",
        here.parents[1] / "data",
        Path.cwd() / "tests" / "data",
    ]
    names = (
        f"{stem.lower()}.pdb",
        f"{stem.upper()}.pdb",
        f"{stem.lower()}.cif",
        f"{stem.upper()}.cif",
        f"{stem.lower()}.pdb.gz",
        f"{stem.lower()}.cif.gz",
    )
    for root in candidates:
        if not root.is_dir():
            continue
        for fname in names:
            path = root / fname
            if path.is_file():
                return str(path)
    return ""


def _import_structure(context, pdb_id: str, identifier: str = "", local_only: bool = False) -> str:
    """Import ``pdb_id`` via public ``molecule.import_local`` (if cached) or ``molecule.import_protein``."""
    from ..utils.scene_manager import ProteinBlenderScene

    manager = ProteinBlenderScene.get_instance()
    before = set(manager.molecules.keys())

    local_path = _find_local_structure(pdb_id)
    if local_path:
        kwargs = {"filepath": local_path}
        if identifier:
            kwargs["identifier_override"] = identifier
        res = bpy.ops.molecule.import_local("EXEC_DEFAULT", **kwargs)
        if "FINISHED" not in res:
            raise RuntimeError(f"Failed importing local structure '{local_path}'")
    elif local_only:
        return ""
    else:
        props = context.scene.protein_props
        props.import_method = "PDB"
        props.pdb_id = pdb_id.upper()
        res = bpy.ops.molecule.import_protein("EXEC_DEFAULT")
        if "FINISHED" not in res:
            raise RuntimeError(
                f"Could not download PDB '{pdb_id.upper()}' (network required if not in tests/data/)."
            )

    after = set(manager.molecules.keys())
    added = sorted(after - before)
    if not added:
        if identifier and identifier in manager.molecules:
            return identifier
        raise RuntimeError(f"Structure '{pdb_id}' did not register a molecule in scene_manager.")
    return str(added[-1])


def _delete_molecule_public(context, mol_id: str) -> None:
    """Remove a temporary reference molecule via public ``molecule.delete``."""
    from ..utils.scene_manager import ProteinBlenderScene, build_outliner_hierarchy

    if not mol_id:
        return
    try:
        bpy.ops.molecule.delete("EXEC_DEFAULT", molecule_id=mol_id)
    except Exception:
        mgr = ProteinBlenderScene.get_instance()
        if mol_id in mgr.molecules:
            mgr.delete_molecule(mol_id)
    build_outliner_hierarchy(context)


def _select_outliner_ids(scene, wanted_ids) -> int:
    wanted = set(wanted_ids)
    count = 0
    for item in scene.outliner_items:
        match = item.item_id in wanted
        item.is_selected = match
        if match:
            count += 1
    return count


def _chain_specs(scene, molecule_id: str):
    """Snapshot ``[(item_id, chain_id, name, start, end)]`` as plain Python values."""
    from ..utils.scene_manager import ProteinBlenderScene

    mgr = ProteinBlenderScene.get_instance()
    mol = mgr.molecules.get(molecule_id)
    ranges = getattr(mol, "chain_residue_ranges", {}) if mol is not None else {}
    mapping = getattr(mol, "chain_mapping", {}) if mol is not None else {}

    specs = []
    for it in scene.outliner_items:
        if it.item_type != "CHAIN" or it.parent_id != molecule_id:
            continue
        item_id = str(it.item_id)
        raw_cid = str(it.chain_id)
        name = str(it.name)
        lo, hi = int(it.chain_start), int(it.chain_end)
        # Resolve canonical author chain letter from chain_mapping / ranges when available.
        author_cid = raw_cid
        if raw_cid.isdigit() and int(raw_cid) in mapping:
            author_cid = str(mapping[int(raw_cid)])
        elif raw_cid in mapping:
            author_cid = str(mapping[raw_cid])
        elif name.startswith("Chain "):
            cand = name.replace("Chain ", "", 1).strip()
            if cand in ranges:
                author_cid = cand
        if author_cid in ranges:
            lo, hi = int(ranges[author_cid][0]), int(ranges[author_cid][1])
        elif raw_cid in ranges:
            lo, hi = int(ranges[raw_cid][0]), int(ranges[raw_cid][1])
        specs.append({
            "item_id": item_id,
            "raw_chain_id": raw_cid,
            "chain_id": author_cid,
            "name": name,
            "start": lo,
            "end": hi,
            "length": max(1, hi - lo + 1),
        })
    return specs


def _split_chain_public(context, molecule_id: str, item_id: str, item_type: str, start: int, end: int) -> None:
    """Split a chain/domain strictly through public ``proteinblender.split_domain_popup``.

    Raises ``RuntimeError`` if the split fails or the target row is missing.
    """
    from ..utils.scene_manager import build_outliner_hierarchy

    scene = context.scene
    scene.selected_molecule_id = molecule_id
    if _select_outliner_ids(scene, [item_id]) == 0:
        raise RuntimeError(f"Outliner item '{item_id}' not found for split ({start}-{end}).")
    res = bpy.ops.proteinblender.split_domain_popup(
        "EXEC_DEFAULT",
        item_id=str(item_id),
        item_type=str(item_type),
        split_start=int(start),
        split_end=int(end),
    )
    if "FINISHED" not in res:
        raise RuntimeError(
            f"Public split_domain_popup failed on '{item_id}' range {start}-{end} (returned {res})."
        )
    build_outliner_hierarchy(context)


def _create_puppet_public(context, name: str, item_ids) -> str:
    """Create a puppet strictly through public ``proteinblender.create_puppet``."""
    scene = context.scene
    before = {str(it.item_id) for it in scene.outliner_items if it.item_type == "PUPPET"}
    wanted = [str(i) for i in item_ids]
    if _select_outliner_ids(scene, wanted) != len(set(wanted)):
        raise RuntimeError(f"Not all requested member items {wanted} were found for puppet '{name}'.")
    res = bpy.ops.proteinblender.create_puppet("EXEC_DEFAULT", puppet_name=name)
    if "FINISHED" not in res:
        raise RuntimeError(f"Failed creating puppet '{name}'")
    after = [
        str(it.item_id) for it in scene.outliner_items
        if it.item_type == "PUPPET" and str(it.item_id) not in before
    ]
    if not after:
        raise RuntimeError(f"Puppet '{name}' did not appear in scene outliner.")
    return after[-1]


def _create_pose_public(context, pose_name: str, puppet_ids) -> str:
    """Capture a ScenePose through public ``proteinblender.create_pose`` and return its UID string."""
    scene = context.scene
    before_len = len(scene.pose_library)
    res = bpy.ops.proteinblender.create_pose(
        "EXEC_DEFAULT",
        pose_name=pose_name,
        puppet_ids=",".join(str(p) for p in puppet_ids),
    )
    if "FINISHED" not in res or len(scene.pose_library) <= before_len:
        raise RuntimeError(f"Failed creating pose '{pose_name}'")
    geometry.backfill_pose_uids(scene)
    uid = str(scene.pose_library[len(scene.pose_library) - 1].uid)
    if not uid:
        raise RuntimeError(f"Pose '{pose_name}' was created with an empty UID.")
    return uid


def _capture_reference_pose(context, puppet_ids, ref_pdb: str, pose_name: str) -> str:
    """Import local ``ref_pdb``, capture aligned pose via ``pb_sim.pose_from_structure``,
    delete the temporary reference, and return the new pose UID (or ``""`` if file absent).
    """
    scene = context.scene
    ref_id = _import_structure(context, ref_pdb, identifier=f"_pb_ref_{ref_pdb.lower()}", local_only=True)
    if not ref_id:
        return ""
    try:
        before_len = len(scene.pose_library)
        res = bpy.ops.pb_sim.pose_from_structure(
            "EXEC_DEFAULT",
            puppet_ids=",".join(str(p) for p in puppet_ids),
            reference_mol_id=ref_id,
            pose_name=pose_name,
            restore_templates=True,
        )
        if "FINISHED" not in res or len(scene.pose_library) <= before_len:
            raise RuntimeError(f"pose_from_structure failed aligning to '{ref_pdb}' for '{pose_name}'.")
        geometry.backfill_pose_uids(scene)
        uid = str(scene.pose_library[len(scene.pose_library) - 1].uid)
        if not uid:
            raise RuntimeError(f"Aligned pose '{pose_name}' received an empty UID.")
        return uid
    finally:
        _delete_molecule_public(context, ref_id)


def _snapshot_member_transforms(objects):
    return [
        (obj.name, obj.matrix_basis.copy(), obj.matrix_parent_inverse.copy())
        for obj in objects if obj is not None
    ]


def _restore_member_transforms(context, snap):
    for name, mb, mpi in snap:
        obj = bpy.data.objects.get(name)
        if obj is not None:
            obj.matrix_parent_inverse = mpi.copy()
            obj.matrix_basis = mb.copy()
    context.view_layer.update()


def _hinge_member_object(obj, axis_xyz=(0.0, 1.0, 0.0), angle_deg: float = 30.0, pivot_world=None):
    """Rotate a member object about ``pivot_world`` (or its own origin)."""
    if obj is None:
        return
    pivot = Vector(pivot_world) if pivot_world is not None else obj.matrix_world.to_translation().copy()
    rot = Matrix.Rotation(math.radians(angle_deg), 4, axis_xyz)
    obj.matrix_world = Matrix.Translation(pivot) @ rot @ Matrix.Translation(-pivot) @ obj.matrix_world


def _clear_brain_nodes(tree):
    for node in list(tree.nodes):
        tree.nodes.remove(node)


def _new_brain(scene, cast_uid: int):
    from . import brain_tree, props

    cast_item = props.cast_by_uid(scene, cast_uid)
    if cast_item is None:
        raise RuntimeError(f"Cast item uid={cast_uid} not found when creating brain.")
    tree = brain_tree.create_default_brain(scene, cast_item, populate_poses=False)
    _clear_brain_nodes(tree)
    return tree


def _add_node(tree, bl_idname: str, location=(0.0, 0.0), **attrs):
    """Add a brain node and return plain ``(node_name, node_id)`` (no held RNA ref)."""
    node = tree.nodes.new(bl_idname)
    node.location = location
    for key, value in attrs.items():
        setattr(node, key, value)
    return str(node.name), str(getattr(node, "node_id", ""))


def _link(tree, from_name: str, from_socket: str, to_name: str, to_socket: str = "In"):
    src = tree.nodes[from_name]
    dst = tree.nodes[to_name]
    tree.links.new(src.outputs[from_socket], dst.inputs[to_socket])


def _sync_dock_tolerances_on_pose(scene, pose_uid: str, partner_puppet_id: str,
                                  offset_nm: float, rot_deg: float, two_fold: bool):
    pose = geometry.find_pose_by_uid(scene, pose_uid)
    if pose is None:
        raise RuntimeError(f"Pose UID '{pose_uid}' not found when syncing dock tolerances.")
    for t in pose.transforms:
        if t.puppet_id == partner_puppet_id and getattr(t, "is_controller", False):
            if hasattr(t, "capture_offset_nm"):
                t.capture_offset_nm = float(offset_nm)
            if hasattr(t, "capture_rotation_deg"):
                t.capture_rotation_deg = float(rot_deg)
            if hasattr(t, "two_fold_symmetry"):
                t.two_fold_symmetry = bool(two_fold)
            return


def _validate_example_ready(context) -> None:
    """Validate simulation readiness at the end of every example builder."""
    validate_fn = getattr(bake, "validate_ready", None)
    if validate_fn is not None:
        problems = list(validate_fn(context) or ())
    else:
        problems = list(bake.readiness_problems(context.scene) or ())
    if problems:
        raise RuntimeError("Example failed readiness validation: " + "; ".join(problems))


# ---------------------------------------------------------------------------
# Example 1: ADK (Adenylate Kinase, 4AKE / 1AKE — 2-state open/closed swap)
# ---------------------------------------------------------------------------

def build_adk_example(context) -> str:
    """Build the Adenylate Kinase (4AKE / 1AKE) 2-state open/closed diffusion example."""
    from ..utils.scene_manager import ProteinBlenderScene, build_outliner_hierarchy
    from . import brain_tree, props

    scene = context.scene
    mol_id = _import_structure(context, "4ake")
    build_outliner_hierarchy(context)

    specs = _chain_specs(scene, mol_id)
    if not specs:
        raise RuntimeError("4AKE imported with no chains.")
    chain_a = specs[0]
    r_min, r_max = chain_a["start"], chain_a["end"]
    lid_start = min(max(r_min + 10, 119), max(r_min + 1, r_max - 30))
    lid_end = min(max(lid_start + 15, 160), r_max - 1)
    if lid_end <= lid_start:
        raise RuntimeError(f"Unexpected 4AKE Chain A residue range {r_min}-{r_max}.")

    # Split Chain A to isolate the flexible LID domain (residues 119-160 in 4AKE).
    _split_chain_public(context, mol_id, chain_a["item_id"], "CHAIN", lid_start, lid_end)

    # Verify the split actually produced multiple domains on Chain A.
    mgr = ProteinBlenderScene.get_instance()
    mol = mgr.molecules.get(mol_id)
    a_domains = [d for d in mol.domains.values() if str(d.chain_id) == chain_a["chain_id"]]
    if len(a_domains) < 2:
        raise RuntimeError(f"Expected >= 2 split domains on 4AKE Chain {chain_a['chain_id']}, got {len(a_domains)}.")

    # Re-resolve Chain A item_id and create the ADK puppet.
    specs_after = _chain_specs(scene, mol_id)
    adk_pid = _create_puppet_public(context, "ADK", [specs_after[0]["item_id"]])

    # Capture crystallographic Open pose (4AKE).
    open_uid = _create_pose_public(context, "ADK Open", [adk_pid])

    # Capture crystallographic Closed pose aligned to 1AKE (fallback cleanly if 1AKE absent).
    closed_uid = _capture_reference_pose(context, [adk_pid], "1ake", "ADK Closed")
    used_1ake = bool(closed_uid)
    if not closed_uid:
        members, _o2m, _owners = geometry.resolve_puppet_drawables(context, adk_pid)
        snap = _snapshot_member_transforms(members)
        try:
            if len(members) >= 2:
                _hinge_member_object(members[1], axis_xyz=(0.0, 1.0, 0.0), angle_deg=32.0)
                if len(members) >= 3:
                    _hinge_member_object(members[-1], axis_xyz=(1.0, 0.0, 0.0), angle_deg=-18.0)
                context.view_layer.update()
            closed_uid = _create_pose_public(context, "ADK Closed (Illustrative)", [adk_pid])
        finally:
            _restore_member_transforms(context, snap)

    # Create Agent Simulation via public operator (select ADK puppet first).
    _select_outliner_ids(scene, [adk_pid])
    res = bpy.ops.pb_sim.create_simulation("EXEC_DEFAULT", example="SCENE")
    if "FINISHED" not in res:
        raise RuntimeError("pb_sim.create_simulation failed for ADK example.")

    s = props.settings(scene)
    adk_cast = next((c for c in s.cast if c.puppet_id == adk_pid), None)
    if adk_cast is None:
        raise RuntimeError("ADK puppet was not added to simulation cast.")
    adk_cast.count = 16
    adk_cast_uid = int(adk_cast.uid)
    adk_cast = None

    s.box_size_nm = (26.0, 26.0, 26.0)
    s.frames = 200
    s.ns_per_frame = 0.5
    props.sync_box_from_props(scene)

    # Build clean 2-state Open <-> Closed brain (zero held node refs).
    tree = _new_brain(scene, adk_cast_uid)
    closed_label = "ADK Closed" if used_1ake else "ADK Closed (Illustrative)"
    open_name, open_nid = _add_node(
        tree, "PBNodePose", (0.0, 0.0),
        pose_uid=open_uid, label="ADK Open", start_here=True, blend_frames=8,
    )
    # Let each eight-frame blend finish before the next change can begin.
    wait_close_name, _ = _add_node(
        tree, "PBNodeWait", (290.0, 0.0),
        wait_mode="RANDOM", wait_min_frames=20, wait_max_frames=36, label="Wait to Close",
    )
    closed_name, _ = _add_node(
        tree, "PBNodePose", (550.0, 0.0),
        pose_uid=closed_uid, label=closed_label, start_here=False, blend_frames=8,
    )
    wait_open_name, _ = _add_node(
        tree, "PBNodeWait", (840.0, 0.0),
        wait_mode="RANDOM", wait_min_frames=14, wait_max_frames=30, label="Wait to Open",
    )
    back_name, _ = _add_node(
        tree, "PBNodeBackTo", (1100.0, 0.0),
        target_node_id=open_nid,
    )

    _link(tree, open_name, "Next", wait_close_name)
    _link(tree, wait_close_name, "Then", closed_name)
    _link(tree, closed_name, "Next", wait_open_name)
    _link(tree, wait_open_name, "Then", back_name)

    if hasattr(brain_tree, "apply_node_colors"):
        brain_tree.apply_node_colors(tree)

    _validate_example_ready(context)
    src_note = "4AKE/1AKE" if used_1ake else "4AKE, illustrative closure"
    return f"Loaded ADK ({src_note}) 2-state open/closed diffusion example (16 copies). Click Simulate to bake."


# ---------------------------------------------------------------------------
# Example 2: EF-Tu / EF-Ts (1EFU / 1EFC — hinged binding & release)
# ---------------------------------------------------------------------------

def build_eftu_example(context) -> str:
    """Build the EF-Tu / EF-Ts hinged domain docking & release example (1EFU / 1EFC)."""
    from ..utils.scene_manager import ProteinBlenderScene, build_outliner_hierarchy
    from . import brain_tree, props

    scene = context.scene
    mol_id = _import_structure(context, "1efu")
    build_outliner_hierarchy(context)

    specs = _chain_specs(scene, mol_id)
    if len(specs) < 2:
        raise RuntimeError("EF-Tu/EF-Ts complex requires at least 2 chains (1EFU).")

    # Chain A = EF-Tu (~9..393), Chain B = EF-Ts (~1..282).
    eftu_chain = next((c for c in specs if c["chain_id"] == "A"), specs[0])
    efts_chain = next((c for c in specs if c["chain_id"] == "B" and c["item_id"] != eftu_chain["item_id"]), specs[1])
    eftu_item_id = eftu_chain["item_id"]
    efts_item_id = efts_chain["item_id"]
    r_min, r_max = eftu_chain["start"], eftu_chain["end"]

    # Split EF-Tu into G-domain (residues r_min..200) and Domains II-III (201..r_max).
    g_end = min(max(r_min + 20, 200), r_max - 20)
    if g_end <= r_min or g_end >= r_max:
        g_end = (r_min + r_max) // 2
    _split_chain_public(context, mol_id, eftu_item_id, "CHAIN", r_min, g_end)

    mgr = ProteinBlenderScene.get_instance()
    mol = mgr.molecules.get(mol_id)
    tu_domains = [d for d in mol.domains.values() if str(d.chain_id) == eftu_chain["chain_id"]]
    if len(tu_domains) < 2:
        raise RuntimeError(f"Expected 2 domains on EF-Tu Chain {eftu_chain['chain_id']}, got {len(tu_domains)}.")

    eftu_pid = _create_puppet_public(context, "EF-Tu", [eftu_item_id])
    efts_pid = _create_puppet_public(context, "EF-Ts", [efts_item_id])

    # Capture deposited crystal complex pose (EF-Tu anchor, EF-Ts partner).
    bound_uid = _create_pose_public(context, "EF-Tu:EF-Ts Bound", [eftu_pid, efts_pid])
    _sync_dock_tolerances_on_pose(scene, bound_uid, efts_pid, offset_nm=0.85, rot_deg=58.0, two_fold=False)

    # Capture EF-Ts free pose.
    _create_pose_public(context, "EF-Ts Free", [efts_pid])

    # Capture crystallographic EF-Tu Free pose aligned to 1EFC (GDP-bound unbound EF-Tu).
    free_uid = _capture_reference_pose(context, [eftu_pid], "1efc", "EF-Tu Free")
    used_1efc = bool(free_uid)
    if not free_uid:
        eftu_members, _o2m, _owners = geometry.resolve_puppet_drawables(context, eftu_pid)
        snap = _snapshot_member_transforms(eftu_members)
        try:
            if len(eftu_members) >= 2:
                _hinge_member_object(eftu_members[0], axis_xyz=(0.0, 0.0, 1.0), angle_deg=22.0)
                context.view_layer.update()
            free_uid = _create_pose_public(context, "EF-Tu Free (Illustrative)", [eftu_pid])
        finally:
            _restore_member_transforms(context, snap)

    # Initialize simulation cast via public operator.
    _select_outliner_ids(scene, [eftu_pid, efts_pid])
    res = bpy.ops.pb_sim.create_simulation("EXEC_DEFAULT", example="SCENE")
    if "FINISHED" not in res:
        raise RuntimeError("pb_sim.create_simulation failed for EF-Tu/EF-Ts example.")

    s = props.settings(scene)
    eftu_cast = next((c for c in s.cast if c.puppet_id == eftu_pid), None)
    efts_cast = next((c for c in s.cast if c.puppet_id == efts_pid), None)
    if eftu_cast is None or efts_cast is None:
        raise RuntimeError("EF-Tu / EF-Ts cast items were not created.")

    eftu_cast.count = 4
    eftu_cast.mobility = 1.5
    eftu_cast.tumbling = 1.5
    efts_cast.count = 6
    efts_cast.mobility = 1.5
    efts_cast.tumbling = 1.5
    efts_cast.brain = None  # Passive diffuser: automatic occupancy handles binding
    eftu_cast_uid = int(eftu_cast.uid)
    eftu_cast = efts_cast = None

    s.box_size_nm = (18.0, 18.0, 18.0)
    s.frames = 200
    s.ns_per_frame = 0.8
    s.skip_idle_wait = True
    props.sync_box_from_props(scene)

    # Wire EF-Tu Brain: Free -> Proximity(Bound) -> Chance(85%) -> Bind -> Bound -> Wait(30) -> Release -> Back To Free
    tree = _new_brain(scene, eftu_cast_uid)
    free_label = "EF-Tu Free" if used_1efc else "EF-Tu Free (Illustrative)"

    n_free, free_nid = _add_node(
        tree, "PBNodePose", (0.0, 0.0),
        pose_uid=free_uid, label=free_label, start_here=True, blend_frames=8,
    )
    n_prox, _ = _add_node(
        tree, "PBNodeProximity", (280.0, 0.0),
        dock_pose_uid=bound_uid, partner_slot=efts_pid,
        capture_offset_nm=0.85, capture_rotation_deg=58.0, two_fold_symmetry=False,
    )
    n_chance, _ = _add_node(tree, "PBNodeChance", (560.0, 0.0), chance_pct=85.0)
    n_bind, _ = _add_node(tree, "PBNodeBind", (800.0, 0.0), settle_mode="AUTO")
    n_bound, _ = _add_node(
        tree, "PBNodePose", (1040.0, 0.0),
        pose_uid=bound_uid, label="EF-Tu:EF-Ts Bound", start_here=False, blend_frames=8,
    )
    n_wait, _ = _add_node(
        tree, "PBNodeWait", (1320.0, 0.0),
        wait_mode="HALF_LIFE", wait_frames=30.0, label="Residence Time",
    )
    n_rel, _ = _add_node(tree, "PBNodeRelease", (1580.0, 0.0))
    n_back, _ = _add_node(tree, "PBNodeBackTo", (1820.0, 0.0), target_node_id=free_nid)

    _link(tree, n_free, "Next", n_prox)
    _link(tree, n_prox, "Pass", n_chance)
    _link(tree, n_chance, "Pass", n_bind)
    _link(tree, n_bind, "Then", n_bound)
    _link(tree, n_bound, "Next", n_wait)
    _link(tree, n_wait, "Then", n_rel)
    _link(tree, n_rel, "Then", n_back)

    if hasattr(brain_tree, "apply_node_colors"):
        brain_tree.apply_node_colors(tree)

    _validate_example_ready(context)
    src_note = "1EFU/1EFC" if used_1efc else "1EFU, illustrative free state"
    return f"Loaded EF-Tu / EF-Ts ({src_note}) docking & release example. Click Simulate to bake."


# ---------------------------------------------------------------------------
# Example 3: EcoRV + Duplex DNA (1RVA / 1RVC — full cleavage cycle)
# ---------------------------------------------------------------------------

def _clamp_dimer_members(context, enz_members, dna_members, angle_deg: float):
    """Gently rotate EcoRV dimer monomers relative to the DNA cleft (positive=clamp, negative=open)."""
    from ..core import evaluated_bounds as ev_bounds

    if len(enz_members) < 2:
        return
    c0 = ev_bounds.evaluated_center(context, {enz_members[0].name}) or enz_members[0].matrix_world.translation
    c1 = ev_bounds.evaluated_center(context, {enz_members[1].name}) or enz_members[1].matrix_world.translation
    c_dna = (
        ev_bounds.evaluated_center(context, {m.name for m in dna_members})
        if dna_members else 0.5 * (c0 + c1)
    ) or 0.5 * (c0 + c1)

    dimer_axis = (c1 - c0)
    if dimer_axis.length < 1e-6:
        dimer_axis = Vector((1.0, 0.0, 0.0))
    else:
        dimer_axis.normalize()
    mid_enz = 0.5 * (c0 + c1)
    to_dna = c_dna - mid_enz
    to_dna = to_dna - dimer_axis * to_dna.dot(dimer_axis)
    if to_dna.length < 1e-6:
        ref = Vector((0.0, 0.0, 1.0)) if abs(dimer_axis.z) < 0.9 else Vector((0.0, 1.0, 0.0))
        hinge_axis = dimer_axis.cross(ref).normalized()
    else:
        hinge_axis = dimer_axis.cross(to_dna.normalized()).normalized()

    # Pivot each monomer near the dimer base (opposite the DNA cleft) so jaws clamp/open smoothly.
    base_pivot = mid_enz - (to_dna.normalized() * 0.15 if to_dna.length > 1e-6 else Vector())
    _hinge_member_object(enz_members[0], axis_xyz=tuple(hinge_axis), angle_deg=angle_deg, pivot_world=base_pivot)
    _hinge_member_object(enz_members[1], axis_xyz=tuple(hinge_axis), angle_deg=-angle_deg, pivot_world=base_pivot)
    context.view_layer.update()


def _duplex_split_groups(context, dna_pid: str, dna_specs):
    """Partition the 4 split DNA fragments into complementary blunt duplex halves:
    ``P1`` = (strand 0 5' half + strand 1 3' half), ``P2`` = (strand 0 3' half + strand 1 5' half).
    """
    members, _o2m, _owners = geometry.resolve_puppet_drawables(context, dna_pid)
    if len(members) != 4:
        raise RuntimeError(f"Expected 4 split DNA fragments in DNA puppet, got {len(members)}.")

    strand_ids = [s["chain_id"] for s in dna_specs[:2]]
    mids = {s["chain_id"]: (s["start"] + s["end"]) // 2 for s in dna_specs[:2]}

    group_a, group_b = [], []
    for idx, obj in enumerate(members):
        info = docking.member_info(obj)
        if info is None:
            raise RuntimeError(f"Could not resolve chain/residue range for DNA member '{obj.name}'.")
        _mol, chain, start, _end = info
        mid = mids.get(chain, 6)
        is_five_prime = int(start) <= int(mid)
        if chain == strand_ids[0]:
            (group_a if is_five_prime else group_b).append(idx)
        elif chain == strand_ids[1]:
            (group_b if is_five_prime else group_a).append(idx)
        else:
            raise RuntimeError(f"Unexpected DNA chain '{chain}' (expected {strand_ids}).")

    if len(group_a) != 2 or len(group_b) != 2 or set(group_a) | set(group_b) != {0, 1, 2, 3}:
        raise RuntimeError(f"Duplex partition invalid: P1={group_a}, P2={group_b}.")
    return sorted(group_a), sorted(group_b)


def build_ecorv_example(context) -> str:
    """Build the EcoRV + Duplex DNA cleavage example (1RVA / 1RVC) with React (Split)."""
    from ..utils.scene_manager import ProteinBlenderScene, build_outliner_hierarchy
    from . import brain_tree, props

    scene = context.scene
    mol_id = _import_structure(context, "1rva")
    build_outliner_hierarchy(context)

    specs = _chain_specs(scene, mol_id)
    if len(specs) < 4:
        raise RuntimeError(f"EcoRV + Duplex DNA (1RVA) requires 4 chains (2 protein + 2 DNA), got {len(specs)}.")

    # Identify EcoRV dimer (2 long chains ~244 aa) vs DNA duplex (2 short strands ~11 nt).
    ranked = sorted(specs, key=lambda c: c["length"], reverse=True)
    enzyme_specs = sorted(ranked[:2], key=lambda c: c["chain_id"])
    dna_specs = sorted(ranked[2:4], key=lambda c: c["chain_id"])

    # Split BOTH DNA strands sequentially at the EcoRV blunt cleavage midpoint (res 1..6 | 7..11).
    for dna_sp in dna_specs:
        lo, hi, length = dna_sp["start"], dna_sp["end"], dna_sp["length"]
        if length < 4:
            raise RuntimeError(f"DNA strand {dna_sp['chain_id']} is too short to split ({lo}-{hi}).")
        mid = (lo + hi) // 2
        # Re-resolve fresh outliner row after every previous split!
        cur_specs = _chain_specs(scene, mol_id)
        match = next((c for c in cur_specs if c["item_id"] == dna_sp["item_id"]), None)
        if match is None:
            match = next((c for c in cur_specs if c["chain_id"] == dna_sp["chain_id"]), None)
        if match is None:
            raise RuntimeError(f"Could not re-resolve DNA strand {dna_sp['chain_id']} before split.")
        _split_chain_public(context, mol_id, match["item_id"], "CHAIN", lo, mid)

    # Confirm BOTH DNA strands actually split into 2 fragments each (4 fragments total).
    mgr = ProteinBlenderScene.get_instance()
    mol = mgr.molecules.get(mol_id)
    for dna_sp in dna_specs:
        frags = [d for d in mol.domains.values() if str(d.chain_id) == dna_sp["chain_id"]]
        if len(frags) < 2:
            raise RuntimeError(
                f"DNA strand {dna_sp['chain_id']} failed to split into 2 fragments (found {len(frags)})."
            )

    # Re-resolve chain item IDs as plain strings after all splits.
    final_specs = _chain_specs(scene, mol_id)
    enz_cids = {c["chain_id"] for c in enzyme_specs}
    dna_cids = {c["chain_id"] for c in dna_specs}
    enz_item_ids = [c["item_id"] for c in final_specs if c["chain_id"] in enz_cids]
    dna_item_ids = [c["item_id"] for c in final_specs if c["chain_id"] in dna_cids]
    if len(enz_item_ids) != 2 or len(dna_item_ids) != 2:
        raise RuntimeError(
            f"Expected 2 enzyme chains and 2 DNA strands, got {len(enz_item_ids)} and {len(dna_item_ids)}."
        )

    ecorv_pid = _create_puppet_public(context, "EcoRV", enz_item_ids)
    dna_pid = _create_puppet_public(context, "DNA", dna_item_ids)

    enz_members, _o2m_e, _oe = geometry.resolve_puppet_drawables(context, ecorv_pid)
    dna_members, _o2m_d, _od = geometry.resolve_puppet_drawables(context, dna_pid)
    if len(enz_members) != 2:
        raise RuntimeError(f"EcoRV puppet expected 2 dimer chains, got {len(enz_members)}.")
    if len(dna_members) != 4:
        raise RuntimeError(f"DNA puppet expected 4 split duplex fragments, got {len(dna_members)}.")

    # 1. ES complex pose (exact deposited 1RVA crystal placement; 2-fold palindromic DNA).
    es_uid = _create_pose_public(context, "ES", [ecorv_pid, dna_pid])
    _sync_dock_tolerances_on_pose(scene, es_uid, dna_pid, offset_nm=0.85, rot_deg=58.0, two_fold=True)

    # 2. DNA Free pose.
    _create_pose_public(context, "DNA Free", [dna_pid])

    # 3. TS (Clamped) complex pose: subtle 3 deg inward clamp (cleanly transitions without excessive clash).
    enz_snap = _snapshot_member_transforms(enz_members)
    try:
        _clamp_dimer_members(context, enz_members, dna_members, angle_deg=3.0)
        ts_uid = _create_pose_public(context, "TS (Clamped)", [ecorv_pid, dna_pid])
    finally:
        _restore_member_transforms(context, enz_snap)

    # 4. EP (Cleaved) complex pose: genuine 1RVC cleaved product complex when available.
    ep_uid = _capture_reference_pose(context, [ecorv_pid, dna_pid], "1rvc", "EP (Cleaved)")
    used_1rvc = bool(ep_uid)
    if not ep_uid:
        enz_members, _, _ = geometry.resolve_puppet_drawables(context, ecorv_pid)
        dna_members, _, _ = geometry.resolve_puppet_drawables(context, dna_pid)
        enz_snap = _snapshot_member_transforms(enz_members)
        try:
            _clamp_dimer_members(context, enz_members, dna_members, angle_deg=-6.0)
            ep_uid = _create_pose_public(context, "EP (Cleaved - Illustrative)", [ecorv_pid, dna_pid])
        finally:
            _restore_member_transforms(context, enz_snap)

    # 5. EcoRV Open free pose (jaws opened gently outward from cleft, then restore ES staging).
    enz_members, _, _ = geometry.resolve_puppet_drawables(context, ecorv_pid)
    dna_members, _, _ = geometry.resolve_puppet_drawables(context, dna_pid)
    enz_snap = _snapshot_member_transforms(enz_members)
    try:
        _clamp_dimer_members(context, enz_members, dna_members, angle_deg=-6.0)
        open_uid = _create_pose_public(context, "EcoRV Open", [ecorv_pid])
    finally:
        _restore_member_transforms(context, enz_snap)

    # Initialize simulation cast via public operator.
    _select_outliner_ids(scene, [ecorv_pid, dna_pid])
    res = bpy.ops.pb_sim.create_simulation("EXEC_DEFAULT", example="SCENE")
    if "FINISHED" not in res:
        raise RuntimeError("pb_sim.create_simulation failed for EcoRV example.")

    s = props.settings(scene)
    enz_cast = next((c for c in s.cast if c.puppet_id == ecorv_pid), None)
    dna_cast = next((c for c in s.cast if c.puppet_id == dna_pid), None)
    if enz_cast is None or dna_cast is None:
        raise RuntimeError("EcoRV / DNA cast items were not created.")

    enz_cast.count = 3
    enz_cast.mobility = 1.5
    enz_cast.tumbling = 1.5
    dna_cast.count = 6
    dna_cast.mobility = 1.5
    dna_cast.tumbling = 1.5
    dna_cast.brain = None  # Passive duplex substrate
    enz_cast_uid = int(enz_cast.uid)
    dna_cast_uid = int(dna_cast.uid)
    enz_cast = dna_cast = None

    s.box_size_nm = (19.0, 19.0, 19.0)
    s.frames = 250
    s.ns_per_frame = 0.8
    s.skip_idle_wait = True
    props.sync_box_from_props(scene)

    # Wire full EcoRV enzymatic cleavage cycle (zero held node refs across nodes.new()):
    # Open -> Proximity(ES, 2-fold) -> Chance(90%) -> Bind -> ES
    #   ES -> Wait(Unbind, 50) -> Release -> Back To Open
    #   ES -> Wait(Commit, 18) -> TS -> Wait(Fixed 10) -> Chance(80%)
    #         Fail -> Release -> Back To Open
    #         Pass -> React(SPLIT DNA -> DNA_P1 + DNA_P2) -> EP -> Wait(Fixed 10) -> Release -> Back To Open
    tree = _new_brain(scene, enz_cast_uid)
    ep_label = "EP (Cleaved)" if used_1rvc else "EP (Cleaved - Illustrative)"

    n_open, open_nid = _add_node(
        tree, "PBNodePose", (0.0, 0.0),
        pose_uid=open_uid, label="EcoRV Open", start_here=True, blend_frames=8,
    )
    n_prox, _ = _add_node(
        tree, "PBNodeProximity", (270.0, 0.0),
        dock_pose_uid=es_uid, partner_slot=dna_pid,
        capture_offset_nm=0.85, capture_rotation_deg=58.0, two_fold_symmetry=True,
    )
    n_bind_chance, _ = _add_node(
        tree, "PBNodeChance", (540.0, 0.0), chance_pct=90.0, label="Capture Chance",
    )
    n_bind, _ = _add_node(tree, "PBNodeBind", (780.0, 0.0), settle_mode="AUTO")
    n_es, _ = _add_node(
        tree, "PBNodePose", (1020.0, 0.0),
        pose_uid=es_uid, label="ES", start_here=False, blend_frames=8,
    )

    # Competing branch 1: Unbind
    n_wait_unbind, _ = _add_node(
        tree, "PBNodeWait", (1300.0, 220.0),
        wait_mode="HALF_LIFE", wait_frames=50.0, label="Unbind Wait",
    )
    n_rel_unbind, _ = _add_node(tree, "PBNodeRelease", (1560.0, 220.0), label="Unbind")
    n_back_unbind, _ = _add_node(tree, "PBNodeBackTo", (1800.0, 220.0), target_node_id=open_nid)

    # Competing branch 2: Commit -> TS -> Check Yield -> React (Split) -> EP -> Release
    n_wait_commit, _ = _add_node(
        tree, "PBNodeWait", (1300.0, -80.0),
        wait_mode="HALF_LIFE", wait_frames=18.0, label="Commit Wait",
    )
    n_ts, _ = _add_node(
        tree, "PBNodePose", (1560.0, -80.0),
        pose_uid=ts_uid, label="TS (Clamped)", start_here=False, blend_frames=8,
    )
    n_wait_ts, _ = _add_node(
        tree, "PBNodeWait", (1840.0, -80.0),
        wait_mode="FIXED", wait_frames=10.0, label="Catalysis",
    )
    n_yield, _ = _add_node(
        tree, "PBNodeChance", (2090.0, -80.0), chance_pct=80.0, label="Cleavage Yield",
    )
    n_rel_fail, _ = _add_node(tree, "PBNodeRelease", (2340.0, 120.0), label="Release Intact")
    n_back_fail, _ = _add_node(tree, "PBNodeBackTo", (2580.0, 120.0), target_node_id=open_nid)

    n_react, _ = _add_node(
        tree, "PBNodeReact", (2340.0, -140.0),
        react_mode="SPLIT", input_cast_uids=str(dna_cast_uid), label="Cleave DNA",
    )
    n_ep, _ = _add_node(
        tree, "PBNodePose", (2600.0, -140.0),
        pose_uid=ep_uid, label=ep_label, start_here=False, blend_frames=6,
    )
    n_wait_ep, _ = _add_node(
        tree, "PBNodeWait", (2880.0, -140.0),
        wait_mode="FIXED", wait_frames=10.0, label="Product Hold",
    )
    n_rel_prod, _ = _add_node(tree, "PBNodeRelease", (3140.0, -140.0), label="Release P1+P2")
    n_back_done, _ = _add_node(tree, "PBNodeBackTo", (3380.0, -140.0), target_node_id=open_nid)

    # Wire links
    _link(tree, n_open, "Next", n_prox)
    _link(tree, n_prox, "Pass", n_bind_chance)
    _link(tree, n_bind_chance, "Pass", n_bind)
    _link(tree, n_bind, "Then", n_es)

    _link(tree, n_es, "Next", n_wait_unbind)
    _link(tree, n_wait_unbind, "Then", n_rel_unbind)
    _link(tree, n_rel_unbind, "Then", n_back_unbind)

    _link(tree, n_es, "Next", n_wait_commit)
    _link(tree, n_wait_commit, "Then", n_ts)
    _link(tree, n_ts, "Next", n_wait_ts)
    _link(tree, n_wait_ts, "Then", n_yield)

    _link(tree, n_yield, "Fail", n_rel_fail)
    _link(tree, n_rel_fail, "Then", n_back_fail)

    _link(tree, n_yield, "Pass", n_react)
    _link(tree, n_react, "Then", n_ep)
    _link(tree, n_ep, "Next", n_wait_ep)
    _link(tree, n_wait_ep, "Then", n_rel_prod)
    _link(tree, n_rel_prod, "Then", n_back_done)

    # Partition duplex DNA into complementary halves (P1 = C 5' + D 3', P2 = C 3' + D 5').
    group_a, group_b = _duplex_split_groups(context, dna_pid, dna_specs)
    part_res = bpy.ops.pb_sim.react_cut_partition(
        "EXEC_DEFAULT",
        tree_name=tree.name,
        node_name=n_react,
        group_a_csv=",".join(str(i) for i in group_a),
        group_b_csv=",".join(str(i) for i in group_b),
        p1_name="DNA_P1",
        p2_name="DNA_P2",
    )
    if "FINISHED" not in part_res:
        raise RuntimeError(f"pb_sim.react_cut_partition failed for EcoRV DNA (returned {part_res}).")

    if hasattr(brain_tree, "apply_node_colors"):
        brain_tree.apply_node_colors(tree)

    _validate_example_ready(context)
    src_note = "1RVA/1RVC" if used_1rvc else "1RVA, illustrative EP"
    return f"Loaded EcoRV + Duplex DNA ({src_note}) cleavage example with React (Split). Click Simulate to bake."


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------

def load_example(context, example_key: str) -> str:
    """Dispatch ``ADK``, ``EFTU``, or ``ECORV`` worked example builders."""
    key = (example_key or "").strip().upper()
    if key == "ADK":
        return build_adk_example(context)
    if key == "EFTU":
        return build_eftu_example(context)
    if key == "ECORV":
        return build_ecorv_example(context)
    raise ValueError(f"Unknown worked example '{example_key}'. Expected ADK, EFTU, or ECORV.")
