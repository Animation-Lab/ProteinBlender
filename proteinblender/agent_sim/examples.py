"""Worked biological Agent Simulation examples built strictly through public operators.

Examples:
- ``ADK``: Adenylate Kinase (4AKE / 1AKE, offline from ``tests/data/`` when available) —
  2-state open/closed conformational switching while diffusing.
- ``EFTU``: EF-Tu / EF-Ts (1EFU / 1EFC / 1OB2) — hinged domain binding & release with
  passive partner diffusion.
- ``ECORV``: EcoRV + Duplex DNA (1RVA / 1RVC) — full enzyme turnover cycle with competing
  ES Wait race (Unbind vs. Commit) and ``React (Split)`` producing two duplex products.
"""

import logging
import math
from pathlib import Path

import bpy
from mathutils import Matrix

from . import geometry

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Structure resolution & public operator helpers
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


def _import_structure(context, pdb_id: str, identifier: str = "") -> str:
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
    return added[-1]


def _select_outliner_items(scene, predicate):
    selected = []
    for item in scene.outliner_items:
        match = bool(predicate(item))
        item.is_selected = match
        if match:
            selected.append(item)
    return selected


def _chain_rows(scene, molecule_id: str):
    return [
        it for it in scene.outliner_items
        if it.item_type == "CHAIN" and it.parent_id == molecule_id
    ]


def _split_chain_public(context, molecule_id: str, chain_row, start: int, end: int) -> bool:
    """Split a chain strictly through public ``proteinblender.split_domain_popup``."""
    scene = context.scene
    scene.selected_molecule_id = molecule_id
    _select_outliner_items(scene, lambda it: it.item_id == chain_row.item_id)
    try:
        res = bpy.ops.proteinblender.split_domain_popup(
            "EXEC_DEFAULT",
            item_id=chain_row.item_id,
            item_type=chain_row.item_type,
            split_start=int(start),
            split_end=int(end),
        )
        return "FINISHED" in res
    except Exception as exc:
        logger.warning("Public split_domain_popup failed on %s: %s", chain_row.name, exc)
        return False


def _create_puppet_public(context, name: str, item_ids) -> str:
    """Create a puppet strictly through public ``proteinblender.create_puppet``."""
    scene = context.scene
    before = {it.item_id for it in scene.outliner_items if it.item_type == "PUPPET"}
    wanted = set(item_ids)
    _select_outliner_items(scene, lambda it: it.item_id in wanted)
    res = bpy.ops.proteinblender.create_puppet("EXEC_DEFAULT", puppet_name=name)
    if "FINISHED" not in res:
        raise RuntimeError(f"Failed creating puppet '{name}'")
    after = [
        it for it in scene.outliner_items
        if it.item_type == "PUPPET" and it.item_id not in before
    ]
    if not after:
        raise RuntimeError(f"Puppet '{name}' did not appear in scene outliner.")
    return after[-1].item_id


def _create_pose_public(context, pose_name: str, puppet_ids):
    """Capture a ScenePose strictly through public ``proteinblender.create_pose``."""
    scene = context.scene
    before_len = len(scene.pose_library)
    res = bpy.ops.proteinblender.create_pose(
        "EXEC_DEFAULT",
        pose_name=pose_name,
        puppet_ids=",".join(puppet_ids),
    )
    if "FINISHED" not in res or len(scene.pose_library) <= before_len:
        raise RuntimeError(f"Failed creating pose '{pose_name}'")
    geometry.backfill_pose_uids(scene)
    return scene.pose_library[-1]


def _hinge_member_object(obj, axis_xyz=(0.0, 1.0, 0.0), angle_deg: float = 30.0):
    """Rotate a split-domain member object gently about its own split pivot."""
    if obj is None:
        return
    pivot = obj.matrix_world.to_translation().copy()
    rot = Matrix.Rotation(math.radians(angle_deg), 4, axis_xyz)
    obj.matrix_world = Matrix.Translation(pivot) @ rot @ Matrix.Translation(-pivot) @ obj.matrix_world


def _clear_brain_nodes(tree):
    for node in list(tree.nodes):
        tree.nodes.remove(node)


def _new_brain(scene, cast_item):
    from . import brain_tree

    tree = brain_tree.create_default_brain(scene, cast_item, populate_poses=False)
    _clear_brain_nodes(tree)
    return tree


def _sync_dock_tolerances_on_pose(pose, partner_puppet_id: str, offset_nm: float, rot_deg: float, two_fold: bool):
    if pose is None:
        return
    for t in pose.transforms:
        if t.puppet_id == partner_puppet_id and getattr(t, "is_controller", False):
            if hasattr(t, "capture_offset_nm"):
                t.capture_offset_nm = float(offset_nm)
            if hasattr(t, "capture_rotation_deg"):
                t.capture_rotation_deg = float(rot_deg)
            if hasattr(t, "two_fold_symmetry"):
                t.two_fold_symmetry = bool(two_fold)
            break


# ---------------------------------------------------------------------------
# Example 1: ADK (Adenylate Kinase, 4AKE / 1AKE — 2-state open/closed swap)
# ---------------------------------------------------------------------------

def build_adk_example(context) -> str:
    """Build the Adenylate Kinase (4AKE) 2-state open/closed diffusion example."""
    from ..utils.scene_manager import ProteinBlenderScene, build_outliner_hierarchy
    from . import brain_tree, props

    scene = context.scene
    mol_id = _import_structure(context, "4ake")
    build_outliner_hierarchy(context)

    chains = _chain_rows(scene, mol_id)
    if not chains:
        raise RuntimeError("4AKE imported with no chains.")
    chain_a = chains[0]

    # Split Chain A to isolate the flexible LID domain (residues 119-160 in 4AKE).
    manager = ProteinBlenderScene.get_instance()
    mol = manager.molecules.get(mol_id)
    if mol is not None and mol.chain_residue_ranges:
        first_range = next(iter(mol.chain_residue_ranges.values()))
        r_min, r_max = int(first_range[0]), int(first_range[1])
        lid_start = min(max(r_min + 10, 119), max(r_min + 1, r_max - 30))
        lid_end = min(max(lid_start + 15, 160), r_max)
        if lid_end < r_max:
            _split_chain_public(context, mol_id, chain_a, lid_start, lid_end)
            build_outliner_hierarchy(context)

    # Re-fetch Chain A row and create the ADK puppet.
    chains = _chain_rows(scene, mol_id)
    adk_pid = _create_puppet_public(context, "ADK", [chains[0].item_id])

    # Capture Open pose.
    pose_open = _create_pose_public(context, "ADK Open", [adk_pid])

    # Hinge the middle/LID domain closed by 32 deg about its split pivot and capture Closed pose.
    members, _o2m, _owners = geometry.resolve_puppet_drawables(context, adk_pid)
    if len(members) >= 2:
        _hinge_member_object(members[1], axis_xyz=(0.0, 1.0, 0.0), angle_deg=32.0)
        if len(members) >= 3:
            _hinge_member_object(members[-1], axis_xyz=(1.0, 0.0, 0.0), angle_deg=-18.0)
        context.view_layer.update()
    pose_closed = _create_pose_public(context, "ADK Closed", [adk_pid])

    # Restore Open pose as clean staging state.
    bpy.ops.proteinblender.apply_pose("EXEC_DEFAULT", pose_index=len(scene.pose_library) - 2)

    # Create Agent Simulation via public operator (select ADK puppet first).
    _select_outliner_items(scene, lambda it: it.item_id == adk_pid)
    bpy.ops.pb_sim.create_simulation("EXEC_DEFAULT", example="SCENE")

    s = props.settings(scene)
    adk_cast = next((c for c in s.cast if c.puppet_id == adk_pid), None)
    if adk_cast is None:
        raise RuntimeError("ADK puppet was not added to simulation cast.")
    adk_cast.count = 16
    s.box_size_nm = (26.0, 26.0, 26.0)
    s.frames = 200
    s.ns_per_frame = 0.5
    props.sync_box_from_props(scene)

    # Build clean 2-state Open <-> Closed brain.
    tree = _new_brain(scene, adk_cast)
    n_open = tree.nodes.new("PBNodePose")
    n_open.pose_uid = pose_open.uid
    n_open.label = "ADK Open"
    n_open.start_here = True
    n_open.blend_frames = 8
    n_open.location = (0.0, 0.0)

    n_wait_close = tree.nodes.new("PBNodeWait")
    n_wait_close.wait_mode = "HALF_LIFE"
    n_wait_close.wait_frames = 28.0
    n_wait_close.label = "Wait to Close"
    n_wait_close.location = (290.0, 0.0)

    n_closed = tree.nodes.new("PBNodePose")
    n_closed.pose_uid = pose_closed.uid
    n_closed.label = "ADK Closed"
    n_closed.start_here = False
    n_closed.blend_frames = 8
    n_closed.location = (550.0, 0.0)

    n_wait_open = tree.nodes.new("PBNodeWait")
    n_wait_open.wait_mode = "HALF_LIFE"
    n_wait_open.wait_frames = 22.0
    n_wait_open.label = "Wait to Open"
    n_wait_open.location = (840.0, 0.0)

    n_back = tree.nodes.new("PBNodeBackTo")
    n_back.target_node_id = n_open.node_id
    n_back.location = (1100.0, 0.0)

    tree.links.new(n_open.outputs["Next"], n_wait_close.inputs["In"])
    tree.links.new(n_wait_close.outputs["Then"], n_closed.inputs["In"])
    tree.links.new(n_closed.outputs["Next"], n_wait_open.inputs["In"])
    tree.links.new(n_wait_open.outputs["Then"], n_back.inputs["In"])

    if hasattr(brain_tree, "apply_node_colors"):
        brain_tree.apply_node_colors(tree)

    return "Loaded ADK (4AKE) 2-state open/closed diffusion example (16 copies). Click Simulate to bake."


# ---------------------------------------------------------------------------
# Example 2: EF-Tu / EF-Ts (1EFU / 1EFC / 1OB2 — hinged binding & release)
# ---------------------------------------------------------------------------

def build_eftu_example(context) -> str:
    """Build the EF-Tu / EF-Ts hinged domain docking & release example (1EFU)."""
    from ..utils.scene_manager import ProteinBlenderScene, build_outliner_hierarchy
    from . import brain_tree, props

    scene = context.scene
    mol_id = _import_structure(context, "1EFU")
    build_outliner_hierarchy(context)

    chains = _chain_rows(scene, mol_id)
    if len(chains) < 2:
        raise RuntimeError("EF-Tu/EF-Ts complex requires at least 2 chains (1EFU).")

    # Split Chain A (EF-Tu) into G-domain and Domains II-III so EF-Tu hinges upon binding.
    manager = ProteinBlenderScene.get_instance()
    mol = manager.molecules.get(mol_id)
    if mol is not None and mol.chain_residue_ranges:
        r_min, r_max = next(iter(mol.chain_residue_ranges.values()))
        mid = int((int(r_min) + int(r_max)) // 2)
        if mid > int(r_min) + 10 and mid < int(r_max) - 10:
            _split_chain_public(context, mol_id, chains[0], int(r_min), mid)
            build_outliner_hierarchy(context)
            chains = _chain_rows(scene, mol_id)

    eftu_pid = _create_puppet_public(context, "EF-Tu", [chains[0].item_id])
    efts_pid = _create_puppet_public(context, "EF-Ts", [chains[1].item_id])

    # Capture deposited crystal complex pose (EF-Tu anchor, EF-Ts partner).
    pose_bound = _create_pose_public(context, "EF-Tu:EF-Ts Bound", [eftu_pid, efts_pid])
    _sync_dock_tolerances_on_pose(pose_bound, efts_pid, offset_nm=0.65, rot_deg=50.0, two_fold=False)

    # Capture EF-Ts free pose.
    _create_pose_public(context, "EF-Ts Free", [efts_pid])

    # Hinge EF-Tu G-domain slightly for its unbound conformation and capture EF-Tu Free.
    eftu_members, _o2m, _owners = geometry.resolve_puppet_drawables(context, eftu_pid)
    if len(eftu_members) >= 2:
        _hinge_member_object(eftu_members[0], axis_xyz=(0.0, 0.0, 1.0), angle_deg=22.0)
        context.view_layer.update()
    pose_free = _create_pose_public(context, "EF-Tu Free", [eftu_pid])

    # Initialize simulation cast via public operator.
    _select_outliner_items(scene, lambda it: it.item_id in {eftu_pid, efts_pid})
    bpy.ops.pb_sim.create_simulation("EXEC_DEFAULT", example="SCENE")

    s = props.settings(scene)
    eftu_cast = next((c for c in s.cast if c.puppet_id == eftu_pid), None)
    efts_cast = next((c for c in s.cast if c.puppet_id == efts_pid), None)
    if eftu_cast is None or efts_cast is None:
        raise RuntimeError("EF-Tu / EF-Ts cast items were not created.")

    eftu_cast.count = 4
    efts_cast.count = 6
    # Passive diffuser: EF-Ts has no brain (automatic occupancy handles binding!).
    efts_cast.brain = None

    s.box_size_nm = (26.0, 26.0, 26.0)
    s.frames = 250
    s.ns_per_frame = 0.5
    s.skip_idle_wait = True
    props.sync_box_from_props(scene)

    # Wire EF-Tu Brain: Free -> Proximity(Bound) -> Chance(75%) -> Bind -> Bound -> Wait(35) -> Release -> Back To Free
    tree = _new_brain(scene, eftu_cast)

    n_free = tree.nodes.new("PBNodePose")
    n_free.pose_uid = pose_free.uid
    n_free.label = "EF-Tu Free"
    n_free.start_here = True
    n_free.blend_frames = 8
    n_free.location = (0.0, 0.0)

    n_prox = tree.nodes.new("PBNodeProximity")
    n_prox.dock_pose_uid = pose_bound.uid
    n_prox.partner_slot = efts_pid
    n_prox.capture_offset_nm = 0.65
    n_prox.capture_rotation_deg = 50.0
    n_prox.two_fold_symmetry = False
    n_prox.location = (280.0, 0.0)

    n_chance = tree.nodes.new("PBNodeChance")
    n_chance.chance_pct = 75.0
    n_chance.location = (560.0, 0.0)

    n_bind = tree.nodes.new("PBNodeBind")
    n_bind.settle_mode = "AUTO"
    n_bind.location = (800.0, 0.0)

    n_bound = tree.nodes.new("PBNodePose")
    n_bound.pose_uid = pose_bound.uid
    n_bound.label = "EF-Tu:EF-Ts Bound"
    n_bound.start_here = False
    n_bound.blend_frames = 8
    n_bound.location = (1040.0, 0.0)

    n_wait = tree.nodes.new("PBNodeWait")
    n_wait.wait_mode = "HALF_LIFE"
    n_wait.wait_frames = 35.0
    n_wait.label = "Residence Time"
    n_wait.location = (1320.0, 0.0)

    n_rel = tree.nodes.new("PBNodeRelease")
    n_rel.location = (1580.0, 0.0)

    n_back = tree.nodes.new("PBNodeBackTo")
    n_back.target_node_id = n_free.node_id
    n_back.location = (1820.0, 0.0)

    tree.links.new(n_free.outputs["Next"], n_prox.inputs["In"])
    tree.links.new(n_prox.outputs["Pass"], n_chance.inputs["In"])
    tree.links.new(n_chance.outputs["Pass"], n_bind.inputs["In"])
    tree.links.new(n_bind.outputs["Then"], n_bound.inputs["In"])
    tree.links.new(n_bound.outputs["Next"], n_wait.inputs["In"])
    tree.links.new(n_wait.outputs["Then"], n_rel.inputs["In"])
    tree.links.new(n_rel.outputs["Then"], n_back.inputs["In"])

    if hasattr(brain_tree, "apply_node_colors"):
        brain_tree.apply_node_colors(tree)

    return "Loaded EF-Tu / EF-Ts (1EFU) docking & release example. Click Simulate to bake."


# ---------------------------------------------------------------------------
# Example 3: EcoRV + Duplex DNA (1RVA — full cleavage cycle with React Split)
# ---------------------------------------------------------------------------

def build_ecorv_example(context) -> str:
    """Build the EcoRV + Duplex DNA cleavage example with competing ES waits & React (Split)."""
    from ..utils.scene_manager import ProteinBlenderScene, build_outliner_hierarchy
    from . import brain_tree, props

    scene = context.scene
    mol_id = _import_structure(context, "1RVA")
    build_outliner_hierarchy(context)

    chains = _chain_rows(scene, mol_id)
    if len(chains) < 3:
        raise RuntimeError("EcoRV + Duplex DNA (1RVA) requires protein dimer + duplex DNA chains.")

    # Identify protein vs DNA chains by residue count (EcoRV dimer chains ~245 aa, DNA strands ~11 nt).
    manager = ProteinBlenderScene.get_instance()
    mol = manager.molecules.get(mol_id)
    ranges = getattr(mol, "chain_residue_ranges", {}) if mol is not None else {}

    def _chain_span(ch_row):
        key = ch_row.chain_id
        if key in ranges:
            lo, hi = ranges[key]
            return int(lo), int(hi), int(hi) - int(lo) + 1
        # Try stripping 'Chain ' prefix from name
        short = ch_row.name.replace("Chain ", "").strip()
        if short in ranges:
            lo, hi = ranges[short]
            return int(lo), int(hi), int(hi) - int(lo) + 1
        return 1, 100, 100

    ranked = sorted(chains, key=lambda c: _chain_span(c)[2], reverse=True)
    enzyme_chains = ranked[:2]
    dna_chains = ranked[2:4] if len(ranked) >= 4 else ranked[2:]

    # Split each DNA strand at its midpoint (cleavage site) via public split_domain_popup!
    for dna_ch in dna_chains:
        lo, hi, length = _chain_span(dna_ch)
        if length >= 4:
            mid = lo + (length // 2) - 1
            _split_chain_public(context, mol_id, dna_ch, lo, mid)
    build_outliner_hierarchy(context)

    # Re-resolve chain rows after splitting DNA strands.
    chains_after = _chain_rows(scene, mol_id)
    enz_ids = {c.item_id for c in enzyme_chains}
    dna_ids = {c.item_id for c in dna_chains}
    enz_rows = [c for c in chains_after if c.item_id in enz_ids]
    dna_rows = [c for c in chains_after if c.item_id in dna_ids]

    ecorv_pid = _create_puppet_public(context, "EcoRV", [c.item_id for c in enz_rows])
    dna_pid = _create_puppet_public(context, "DNA", [c.item_id for c in dna_rows])

    # Capture ES complex pose (exact deposited crystal placement; 2-fold palindromic DNA).
    pose_es = _create_pose_public(context, "ES", [ecorv_pid, dna_pid])
    _sync_dock_tolerances_on_pose(pose_es, dna_pid, offset_nm=0.60, rot_deg=48.0, two_fold=True)

    # Capture DNA Free pose.
    _create_pose_public(context, "DNA Free", [dna_pid])

    # Capture TS (clamped) complex pose: gently close EcoRV dimer jaws inward by 8 deg.
    enz_members, _o2m, _owners = geometry.resolve_puppet_drawables(context, ecorv_pid)
    if len(enz_members) >= 2:
        _hinge_member_object(enz_members[0], axis_xyz=(0.0, 1.0, 0.0), angle_deg=8.0)
        _hinge_member_object(enz_members[1], axis_xyz=(0.0, 1.0, 0.0), angle_deg=-8.0)
        context.view_layer.update()
    pose_ts = _create_pose_public(context, "TS (Clamped)", [ecorv_pid, dna_pid])

    # Capture EP (cleaved, opening jaws slightly) complex pose.
    if len(enz_members) >= 2:
        _hinge_member_object(enz_members[0], axis_xyz=(0.0, 1.0, 0.0), angle_deg=-16.0)
        _hinge_member_object(enz_members[1], axis_xyz=(0.0, 1.0, 0.0), angle_deg=16.0)
        context.view_layer.update()
    pose_ep = _create_pose_public(context, "EP (Cleaved)", [ecorv_pid, dna_pid])

    # Capture EcoRV Open free pose (jaws open).
    pose_open = _create_pose_public(context, "EcoRV Open", [ecorv_pid])

    # Initialize simulation cast via public operator.
    _select_outliner_items(scene, lambda it: it.item_id in {ecorv_pid, dna_pid})
    bpy.ops.pb_sim.create_simulation("EXEC_DEFAULT", example="SCENE")

    s = props.settings(scene)
    enz_cast = next((c for c in s.cast if c.puppet_id == ecorv_pid), None)
    dna_cast = next((c for c in s.cast if c.puppet_id == dna_pid), None)
    if enz_cast is None or dna_cast is None:
        raise RuntimeError("EcoRV / DNA cast items were not created.")

    enz_cast.count = 3
    dna_cast.count = 6
    dna_cast.brain = None  # Passive duplex substrate

    s.box_size_nm = (28.0, 28.0, 28.0)
    s.frames = 300
    s.ns_per_frame = 0.5
    s.skip_idle_wait = True
    props.sync_box_from_props(scene)

    # Wire full EcoRV enzymatic cleavage cycle:
    # Open -> Proximity(ES, 2-fold) -> Chance(80%) -> Bind -> ES
    #   ES -> Wait(Unbind, 45) -> Release -> Back To Open
    #   ES -> Wait(Commit, 25) -> TS -> Wait(Fixed 12) -> Chance(75%)
    #         Fail -> Release -> Back To Open
    #         Pass -> React(SPLIT DNA -> P1 + P2) -> EP -> Wait(Fixed 10) -> Release -> Back To Open
    tree = _new_brain(scene, enz_cast)

    n_open = tree.nodes.new("PBNodePose")
    n_open.pose_uid = pose_open.uid
    n_open.label = "EcoRV Open"
    n_open.start_here = True
    n_open.blend_frames = 8
    n_open.location = (0.0, 0.0)

    n_prox = tree.nodes.new("PBNodeProximity")
    n_prox.dock_pose_uid = pose_es.uid
    n_prox.partner_slot = dna_pid
    n_prox.capture_offset_nm = 0.60
    n_prox.capture_rotation_deg = 48.0
    n_prox.two_fold_symmetry = True
    n_prox.location = (270.0, 0.0)

    n_bind_chance = tree.nodes.new("PBNodeChance")
    n_bind_chance.chance_pct = 80.0
    n_bind_chance.label = "Capture Chance"
    n_bind_chance.location = (540.0, 0.0)

    n_bind = tree.nodes.new("PBNodeBind")
    n_bind.settle_mode = "AUTO"
    n_bind.location = (780.0, 0.0)

    n_es = tree.nodes.new("PBNodePose")
    n_es.pose_uid = pose_es.uid
    n_es.label = "ES"
    n_es.start_here = False
    n_es.blend_frames = 8
    n_es.location = (1020.0, 0.0)

    # Competing branch 1: Unbind
    n_wait_unbind = tree.nodes.new("PBNodeWait")
    n_wait_unbind.wait_mode = "HALF_LIFE"
    n_wait_unbind.wait_frames = 45.0
    n_wait_unbind.label = "Unbind Wait"
    n_wait_unbind.location = (1300.0, 220.0)

    n_rel_unbind = tree.nodes.new("PBNodeRelease")
    n_rel_unbind.label = "Unbind"
    n_rel_unbind.location = (1560.0, 220.0)

    n_back_unbind = tree.nodes.new("PBNodeBackTo")
    n_back_unbind.target_node_id = n_open.node_id
    n_back_unbind.location = (1800.0, 220.0)

    # Competing branch 2: Commit -> TS -> Check Yield -> React (Split) -> EP -> Release
    n_wait_commit = tree.nodes.new("PBNodeWait")
    n_wait_commit.wait_mode = "HALF_LIFE"
    n_wait_commit.wait_frames = 25.0
    n_wait_commit.label = "Commit Wait"
    n_wait_commit.location = (1300.0, -80.0)

    n_ts = tree.nodes.new("PBNodePose")
    n_ts.pose_uid = pose_ts.uid
    n_ts.label = "TS (Clamped)"
    n_ts.start_here = False
    n_ts.blend_frames = 8
    n_ts.location = (1560.0, -80.0)

    n_wait_ts = tree.nodes.new("PBNodeWait")
    n_wait_ts.wait_mode = "FIXED"
    n_wait_ts.wait_frames = 12.0
    n_wait_ts.label = "Catalysis"
    n_wait_ts.location = (1840.0, -80.0)

    n_yield = tree.nodes.new("PBNodeChance")
    n_yield.chance_pct = 75.0
    n_yield.label = "Cleavage Yield"
    n_yield.location = (2090.0, -80.0)

    n_rel_fail = tree.nodes.new("PBNodeRelease")
    n_rel_fail.label = "Release Intact"
    n_rel_fail.location = (2340.0, 120.0)

    n_back_fail = tree.nodes.new("PBNodeBackTo")
    n_back_fail.target_node_id = n_open.node_id
    n_back_fail.location = (2580.0, 120.0)

    n_react = tree.nodes.new("PBNodeReact")
    n_react.react_mode = "SPLIT"
    n_react.input_cast_uids = str(int(dna_cast.uid))
    n_react.label = "Cleave DNA"
    n_react.location = (2340.0, -140.0)

    n_ep = tree.nodes.new("PBNodePose")
    n_ep.pose_uid = pose_ep.uid
    n_ep.label = "EP (Cleaved)"
    n_ep.start_here = False
    n_ep.blend_frames = 6
    n_ep.location = (2600.0, -140.0)

    n_wait_ep = tree.nodes.new("PBNodeWait")
    n_wait_ep.wait_mode = "FIXED"
    n_wait_ep.wait_frames = 10.0
    n_wait_ep.label = "Product Hold"
    n_wait_ep.location = (2880.0, -140.0)

    n_rel_prod = tree.nodes.new("PBNodeRelease")
    n_rel_prod.label = "Release P1+P2"
    n_rel_prod.location = (3140.0, -140.0)

    n_back_done = tree.nodes.new("PBNodeBackTo")
    n_back_done.target_node_id = n_open.node_id
    n_back_done.location = (3380.0, -140.0)

    # Wire links
    tree.links.new(n_open.outputs["Next"], n_prox.inputs["In"])
    tree.links.new(n_prox.outputs["Pass"], n_bind_chance.inputs["In"])
    tree.links.new(n_bind_chance.outputs["Pass"], n_bind.inputs["In"])
    tree.links.new(n_bind.outputs["Then"], n_es.inputs["In"])

    tree.links.new(n_es.outputs["Next"], n_wait_unbind.inputs["In"])
    tree.links.new(n_wait_unbind.outputs["Then"], n_rel_unbind.inputs["In"])
    tree.links.new(n_rel_unbind.outputs["Then"], n_back_unbind.inputs["In"])

    tree.links.new(n_es.outputs["Next"], n_wait_commit.inputs["In"])
    tree.links.new(n_wait_commit.outputs["Then"], n_ts.inputs["In"])
    tree.links.new(n_ts.outputs["Next"], n_wait_ts.inputs["In"])
    tree.links.new(n_wait_ts.outputs["Then"], n_yield.inputs["In"])

    tree.links.new(n_yield.outputs["Fail"], n_rel_fail.inputs["In"])
    tree.links.new(n_rel_fail.outputs["Then"], n_back_fail.inputs["In"])

    tree.links.new(n_yield.outputs["Pass"], n_react.inputs["In"])
    tree.links.new(n_react.outputs["Then"], n_ep.inputs["In"])
    tree.links.new(n_ep.outputs["Next"], n_wait_ep.inputs["In"])
    tree.links.new(n_wait_ep.outputs["Then"], n_rel_prod.inputs["In"])
    tree.links.new(n_rel_prod.outputs["Then"], n_back_done.inputs["In"])

    # Partition duplex DNA into P1 & P2 via public pb_sim.react_cut_partition operator!
    bpy.ops.pb_sim.react_cut_partition(
        "EXEC_DEFAULT",
        tree_name=tree.name,
        node_name=n_react.name,
        p1_name="DNA_P1",
        p2_name="DNA_P2",
    )

    if hasattr(brain_tree, "apply_node_colors"):
        brain_tree.apply_node_colors(tree)

    return "Loaded EcoRV + Duplex DNA (1RVA) cleavage example with React (Split). Click Simulate to bake."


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
