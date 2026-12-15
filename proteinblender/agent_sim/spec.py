"""Shared bpy-free data contracts for ProteinBlender Agent Simulation.

Pure Python + NumPy only. Imported by ``engine.py`` (simulation core),
``brain_tree.py`` (NodeTree compiler), ``geometry.py`` (evaluated snapshots &
beads), and ``bake.py`` (Blender 5.0+ slotted Action baker).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np


# ---------------------------------------------------------------------------
# Node kinds inside a compiled PBBrainTree
# ---------------------------------------------------------------------------
NODE_POSE = "POSE"
NODE_WAIT = "WAIT"
NODE_PROXIMITY = "PROXIMITY"
NODE_CHANCE = "CHANCE"
NODE_BIND = "BIND"
NODE_REACT = "REACT"
NODE_RELEASE = "RELEASE"
NODE_BACK_TO = "BACK_TO"

WAIT_FIXED = "FIXED"
WAIT_RANDOM = "RANDOM"
WAIT_HALF_LIFE = "HALF_LIFE"

SETTLE_AUTO = "AUTO"
SETTLE_FRAMES = "FRAMES"
SETTLE_HOLD = "HOLD"

REACT_SPLIT = "SPLIT"
REACT_SWAP = "SWAP"

WALL_BOUNCE = "BOUNCE"
WALL_WRAP = "WRAP"


@dataclass(frozen=True)
class DockSpec:
    """Authoritative docking geometry derived from a multi-puppet ScenePose."""

    pose_uid: str
    anchor_type: int                  # index into SimConfig.cast
    partner_type: int                 # index into SimConfig.cast
    partner_slot: str                 # stable slot/puppet_id of partner in pose
    # Partner root transform in anchor root's local frame (nm, quat wxyz)
    rel_pos_nm: Tuple[float, float, float]
    rel_quat_wxyz: Tuple[float, float, float, float]
    # Interface patch centers & outward normals in each agent's local frame (nm)
    patch_anchor_nm: Tuple[float, float, float]
    patch_partner_nm: Tuple[float, float, float]
    # Acceptance tolerances
    capture_offset_nm: float = 0.55
    capture_rotation_deg: float = 45.0
    two_fold_symmetry: bool = False
    # Reference contact time (ns) for substep-invariant CheckChance hazard
    ref_contact_ns: float = 1.0
    # Cached baseline overlap (nm) between anchor and partner beads at the saved dock
    baseline_overlap_nm: float = 0.0
    # Optional per-pair max crystal overlap matrix shape (M_anchor, M_partner) in nm
    baseline_pair_overlap: Optional[np.ndarray] = None
    # Partner-local 2-fold symmetry flip quaternion (wxyz) computed from partner geometry/dyad
    flip_quat_wxyz: Tuple[float, float, float, float] = (1.0, 0.0, 0.0, 0.0)
    has_flip_quat: bool = False
    # Partner's saved conformation index in the dock pose (-1 = keep current)
    partner_pose_index: int = -1


@dataclass(frozen=True)
class ReactSpec:
    """Chemical transformation specification (Split or Swap, 1->1 / 1->2 / 2->1)."""

    mode: str                         # REACT_SPLIT or REACT_SWAP
    input_types: Tuple[int, ...]      # held partner type indices consumed (usually 1, or 2 for synthesis)
    output_types: Tuple[int, ...]     # product type indices created (1 for 1->1, 2 for cleavage, 1 for 2->1)
    # Relative transforms of each output product in anchor's local frame (nm, wxyz)
    # Taken from the destination EP complex pose (or inherited from split member groups).
    output_rel_pos_nm: Tuple[Tuple[float, float, float], ...] = ()
    output_rel_quat_wxyz: Tuple[Tuple[float, float, float, float], ...] = ()
    # For REACT_SPLIT: maps each output index -> tuple of member indices in the input substrate
    split_member_groups: Tuple[Tuple[int, ...], ...] = ()
    # For REACT_SPLIT: each output product root transform in the consumed substrate's local frame
    # (composed with the live held substrate root at cleavage for zero-jump continuity).
    output_sub_rel_pos_nm: Tuple[Tuple[float, float, float], ...] = ()
    output_sub_rel_quat_wxyz: Tuple[Tuple[float, float, float, float], ...] = ()


@dataclass(frozen=True)
class NodeSpec:
    """One compiled node in an agent's decision tree."""

    node_id: str                      # stable unique ID within BrainSpec
    kind: str                         # NODE_* constant
    label: str = ""
    # Outgoing edges:
    #   POSE: tuple of child node_ids (fan-out races in parallel; first event wins)
    #   WAIT / BIND / REACT / RELEASE: (next_node_id,) or ()
    #   PROXIMITY / CHANCE: (pass_node_id_or_empty, fail_node_id_or_empty)
    #   BACK_TO: () (uses target_node_id instead)
    outputs: Tuple[str, ...] = ()

    # POSE parameters
    pose_index: int = -1              # index into CastSpec.pose_uids
    pose_uid: str = ""
    blend_frames: int = 10
    is_start: bool = False
    # Optional frame group ID for committed sequences (e.g., TS1->TS2->TS3 shared duration)
    sequence_group: str = ""
    sequence_total_frames: int = 0
    # Partner relative transforms while in this complex pose:
    # partner_type -> (rel_pos_nm, rel_quat_wxyz)
    complex_partners: Tuple[Tuple[int, Tuple[float, float, float], Tuple[float, float, float, float]], ...] = ()
    # Partner conformation index while in this complex pose: (partner_type, partner_pose_index)
    complex_partner_poses: Tuple[Tuple[int, int], ...] = ()
    # Per-partner baseline crystal overlap (nm) at this complex pose: (partner_type, overlap_nm)
    complex_pair_baselines_nm: Tuple[Tuple[int, float], ...] = ()

    # WAIT parameters
    wait_mode: str = WAIT_HALF_LIFE
    wait_frames: float = 40.0         # Fixed duration or Exponential median
    wait_physical_ns: Optional[float] = None  # optional explicit physical clock override

    # PROXIMITY parameters
    dock_id: str = ""                 # key into SimConfig.docks

    # CHANCE parameters
    chance: float = 0.5               # probability in [0, 1]
    use_contact_hazard: bool = False  # True when directly downstream of PROXIMITY before BIND

    # BIND parameters
    settle_mode: str = SETTLE_AUTO
    settle_frames: int = 6
    max_settle_nm: float = 1.0
    max_settle_deg: float = 65.0

    # REACT parameters
    react: Optional[ReactSpec] = None

    # RELEASE parameters
    release_all: bool = True

    # BACK_TO parameters
    target_node_id: str = ""          # stable node_id of a POSE node

    # Optional POSE appearance. Appended to keep positional specs compatible.
    color_uid: str = ""               # empty = keep the current appearance
    color_frames: int = 0             # independent of conformation blend time

    # RANDOM waits sample once per visit, including both endpoints.
    wait_min_frames: int = 1
    wait_max_frames: int = 40


@dataclass(frozen=True)
class BrainSpec:
    """Compiled decision tree for one agent type."""

    name: str
    start_node_id: str                # empty string -> passive diffuser (stays in pose 0)
    nodes: Dict[str, NodeSpec] = field(default_factory=dict)

    def node(self, node_id: str) -> Optional[NodeSpec]:
        return self.nodes.get(node_id)


@dataclass(frozen=True)
class CastSpec:
    """One agent type in a simulation box."""

    name: str
    puppet_id: str
    count: int                        # initial active copies in the box
    max_instances: int                # pre-allocated copies (count + max React outputs)
    pose_uids: Tuple[str, ...]        # pose index -> ScenePose.uid
    # Per pose index: (M, 3) float64 bead centers in agent root frame (nm)
    beads_per_pose: Tuple[np.ndarray, ...]
    bead_radius_nm: float
    # Hydrodynamic radius in nm (computed from start pose evaluated geometry)
    hydro_radius_nm: float
    mobility: float = 1.0             # 1.0 = Stokes-Einstein natural; 0.0 = anchored
    tumbling: float = 1.0             # rotational scale multiplier
    brain: Optional[BrainSpec] = None
    is_derived_product: bool = False  # True for virtual P1/P2 cast items created by React(Split)
    source_type: int = -1             # for derived split products: parent substrate type index
    source_member_indices: Tuple[int, ...] = ()
    cast_uid: int = 0                 # stable PB_AgentCastItem.uid
    # Optional articulated rigid-member bead data so engine steric sweeps follow exact
    # quaternion slerp arcs matching Blender's baked member F-curves.
    bead_member_index: Optional[np.ndarray] = None        # (M,) int32
    member_local_beads: Optional[np.ndarray] = None       # (M, 3) float64, nm
    member_pose_loc_nm: Tuple[np.ndarray, ...] = ()       # per pose: (K, 3) float64, nm
    member_pose_quat_wxyz: Tuple[np.ndarray, ...] = ()    # per pose: (K, 4) float64, wxyz


@dataclass(frozen=True)
class BoxSpec:
    """Non-uniform 3D bounding box in box-local nm coordinates (centered at origin)."""

    size_nm: Tuple[float, float, float] = (24.0, 24.0, 24.0)
    wall_mode: str = WALL_BOUNCE


@dataclass(frozen=True)
class SimConfig:
    """Complete bpy-free specification handed to ``engine.Simulation``."""

    cast: Tuple[CastSpec, ...]
    box: BoxSpec
    docks: Dict[str, DockSpec] = field(default_factory=dict)
    frames: int = 250
    ns_per_frame: float = 0.5
    seed: int = 1
    skip_idle_wait: bool = False
    max_skip_frames: int = 2000
    skip_lead_fraction: float = 0.30
    max_substep_budget: int = 200     # explicit budget (never silently truncates without warning)


# ---------------------------------------------------------------------------
# Simulation outputs (single unified event record + baked trajectory arrays)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class EventRecord:
    """Unified simulation event log powering wire counts, funnels, Follow Agent & Next Event."""

    frame: int
    substep_t: float                  # continuous time within frame [0, 1)
    kind: str                         # POSE, CONTACT, NEAR_MISS, CHANCE_FAIL, BIND,
                                      # SETTLE_BLOCKED, RELEASE, REACT, WAIT_WIN
    agent: int                        # instance index
    node_id: str = ""
    partner: int = -1
    pose_index: int = -1
    offset_nm: float = 0.0
    rotation_deg: float = 0.0
    limit_offset_nm: float = 0.0
    limit_rotation_deg: float = 0.0
    reason: str = ""                  # e.g., "DNA #4 missed: rotation 73 deg > 45 deg"
    created_agents: Tuple[int, ...] = ()
    consumed_agents: Tuple[int, ...] = ()


@dataclass(frozen=True)
class ColorChange:
    """A committed pose entry. Negative frames carry fades across Skip Idle Wait."""
    frame: int
    pose_uid: str
    color_uid: str
    duration: int


@dataclass
class SimResult:
    """Deterministic output of ``engine.Simulation.run()``."""

    # Per-frame arrays: shape (frames, total_instances, ...)
    position_nm: np.ndarray           # (F, N, 3) float64, box-local nm
    rotation_wxyz: np.ndarray         # (F, N, 4) float64, unit quaternions
    active: np.ndarray                # (F, N) bool — False for uncreated / consumed React copies
    pose_index: np.ndarray            # (F, N) int32
    pose_blend_from: np.ndarray       # (F, N) int32 (-1 when resting)
    pose_blend_u: np.ndarray          # (F, N) float32 in [0, 1]
    partner_of: np.ndarray            # (F, N) int32 (-1 if free, else anchor/partner instance idx)
    node_ids: List[List[str]]         # [frame][instance] -> active node_id for Follow Agent
    agent_types: np.ndarray           # (N,) int32 -> index into SimConfig.cast
    events: List[EventRecord] = field(default_factory=list)
    skipped_frames: int = 0
    encounter_found: bool = True
    warnings: List[str] = field(default_factory=list)
    substeps_per_frame: int = 1
    # Funnel counts keyed by proximity/chance node_id:
    # {node_id: {"contacts": int, "oriented": int, "bound": int, "blocked": int, "failed_chance": int}}
    funnel: Dict[str, Dict[str, int]] = field(default_factory=dict)
    color_changes: Dict[int, List[ColorChange]] = field(default_factory=dict)
