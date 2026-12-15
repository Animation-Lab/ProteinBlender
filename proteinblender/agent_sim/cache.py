"""Compressed trajectory cache and frame-change playback for Agent Simulation.

Replaces dense per-frame Blender F-curve Actions during ``Simulate`` with a
single zlib-compressed binary blob stored directly on the ``PB Simulation``
collection (``output_collection["pb_sim_cache"]``).

Why:
- Keeps the Dope Sheet and Graph Editor completely clean (zero Actions by
  default).
- Cuts ``.blend`` size dramatically (float32 trajectory arrays + sparse pose,
  shape-key, visibility, and color event tracks compressed with zlib).
- Preserves exact integer-frame and subframe playback parity across scrubbing,
  reverse playback, ``WALL_WRAP`` jumps, Cycles/EEVEE animation rendering, and
  ``.blend`` save/reload.
- Allows one-click conversion to native Blender 5.0+ slotted Actions via
  :func:`bake_keyframes` (and one-click return to cached playback via
  :func:`unbake_keyframes`) without re-running the physics engine.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
import json
import logging
import math
import struct
import uuid
import zlib
from typing import Dict, List, Optional, Sequence, Tuple

import bpy
import numpy as np

logger = logging.getLogger(__name__)

CACHE_BLOB_PROP = "pb_sim_cache"
CACHE_TOKEN_PROP = "pb_sim_cache_token"
BAKED_KEYS_PROP = "pb_sim_baked_keyframes"

_MAGIC = b"PBC1"
_FORMAT_VERSION = 1

# Decoded in-memory cache keyed by scene name -> (token, DecodedSimCache).
_MEMORY_CACHE: Dict[str, Tuple[str, "DecodedSimCache"]] = {}


# ---------------------------------------------------------------------------
# In-memory track structures
# ---------------------------------------------------------------------------

@dataclass
class MemberTrack:
    obj_name: str
    frames: np.ndarray          # (K,) float64 0-based frame indices
    locs: np.ndarray            # (K, 3) float32
    quats: np.ndarray           # (K, 4) float32 hemisphere-continuous wxyz
    scales: Optional[np.ndarray] = None  # (K, 3) float32 or None when unit scale


@dataclass
class ShapeKeyTrack:
    obj_name: str
    block_name: str
    frames: np.ndarray          # (K,) float64 0-based frame indices
    values: np.ndarray          # (K,) float32


@dataclass
class SwapVisTrack:
    obj_names: Tuple[str, ...]
    frames: np.ndarray          # (K,) float64 0-based change-point indices
    shown: np.ndarray           # (K,) bool


@dataclass
class ColorTrack:
    obj_name: str
    retain: bool
    frames: np.ndarray          # (K,) float64 0-based frame indices
    holds: np.ndarray           # (K,) bool (True = CONSTANT, False = LINEAR)
    values: np.ndarray          # (K, 4 or 5) float32


@dataclass
class InstanceCache:
    root_name: str
    cast_uid: int
    type_name: str
    wrap_crossings: Tuple[int, ...] = ()
    vis_obj_names: Tuple[str, ...] = ()
    vis_always_active: bool = True
    members: List[MemberTrack] = field(default_factory=list)
    shape_keys: List[ShapeKeyTrack] = field(default_factory=list)
    swap_vis: List[SwapVisTrack] = field(default_factory=list)
    colors: List[ColorTrack] = field(default_factory=list)
    # Fast lookup set derived from wrap_crossings at decode time.
    _wrap_set: frozenset = field(default_factory=frozenset, repr=False)

    def __post_init__(self):
        if self.wrap_crossings and not self._wrap_set:
            self._wrap_set = frozenset(int(i) for i in self.wrap_crossings)


@dataclass
class DecodedSimCache:
    frame_start: int
    n_frames: int
    root_pos: np.ndarray        # (F, N, 3) float32 world BU
    root_quat: np.ndarray       # (F, N, 4) float32 hemisphere-continuous wxyz
    active: np.ndarray          # (F, N) uint8 (0 or 1)
    instances: List[InstanceCache]


# ---------------------------------------------------------------------------
# Builder (accumulates live bpy.types.Object refs before Phase-2 renames)
# ---------------------------------------------------------------------------

class CacheBuilder:
    """Collects per-instance tracks during Phase 1 staging in ``bake.simulate``."""

    def __init__(self, frame_start: int, n_frames: int, n_inst: int):
        self.frame_start = int(frame_start)
        self.n_frames = int(n_frames)
        self.root_pos = np.zeros((n_frames, n_inst, 3), dtype=np.float32)
        self.root_quat = np.zeros((n_frames, n_inst, 4), dtype=np.float32)
        self.root_quat[:, :, 0] = 1.0
        self.active = np.ones((n_frames, n_inst), dtype=np.uint8)
        self._entries: List[dict] = []

    def add_instance(
        self,
        inst_idx: int,
        root_obj,
        cast_uid: int,
        type_name: str,
        pos_world_bu: np.ndarray,
        quat_world: np.ndarray,
        active_col: np.ndarray,
        vis_objs: Sequence[object],
        wrap_crossings: Optional[Sequence[int]] = None,
    ) -> dict:
        self.root_pos[:, inst_idx, :] = np.asarray(pos_world_bu, dtype=np.float32)
        self.root_quat[:, inst_idx, :] = np.asarray(quat_world, dtype=np.float32)
        act_bool = np.asarray(active_col, dtype=bool)
        self.active[:, inst_idx] = act_bool.astype(np.uint8)
        always_active = bool(np.all(act_bool)) if len(act_bool) else True
        entry = {
            "root_obj": root_obj,
            "cast_uid": int(cast_uid),
            "type_name": str(type_name),
            "wrap_crossings": tuple(int(i) for i in (wrap_crossings or ())),
            "vis_objs": tuple(vis_objs) if not always_active else (),
            "vis_always_active": always_active,
            "members": [],
            "shape_keys": [],
            "swap_vis": [],
            "colors": [],
        }
        self._entries.append(entry)
        return entry

    @staticmethod
    def add_member(entry: dict, obj, frame_indices: Sequence[int],
                   locs: np.ndarray, quats: np.ndarray,
                   scales: Optional[np.ndarray] = None) -> None:
        entry["members"].append((
            obj,
            np.asarray(frame_indices, dtype=np.float64),
            np.asarray(locs, dtype=np.float32),
            np.asarray(quats, dtype=np.float32),
            None if scales is None else np.asarray(scales, dtype=np.float32),
        ))

    @staticmethod
    def add_shape_key(entry: dict, obj, block_name: str,
                      frame_indices: Sequence[int], values: np.ndarray) -> None:
        entry["shape_keys"].append((
            obj,
            str(block_name),
            np.asarray(frame_indices, dtype=np.float64),
            np.asarray(values, dtype=np.float32),
        ))

    @staticmethod
    def add_swap_vis(entry: dict, objs: Sequence[object], shown_col: np.ndarray) -> None:
        n = len(shown_col)
        if n == 0 or not objs:
            return
        keys = [0]
        for f in range(1, n):
            if bool(shown_col[f]) != bool(shown_col[f - 1]):
                keys.append(f)
        entry["swap_vis"].append((
            tuple(objs),
            np.asarray(keys, dtype=np.float64),
            np.asarray([bool(shown_col[i]) for i in keys], dtype=bool),
        ))

    @staticmethod
    def add_color(entry: dict, obj, retain: bool,
                  frame_indices: Sequence[int], holds: Sequence[bool],
                  values: np.ndarray) -> None:
        entry["colors"].append((
            obj,
            bool(retain),
            np.asarray(frame_indices, dtype=np.float64),
            np.asarray(holds, dtype=bool),
            np.asarray(values, dtype=np.float32),
        ))

    def finalize(self) -> DecodedSimCache:
        """Resolve final Blender object names (call AFTER Phase-2 renames)."""
        instances: List[InstanceCache] = []
        for entry in self._entries:
            members = [
                MemberTrack(
                    obj_name=obj.name,
                    frames=frames,
                    locs=locs,
                    quats=quats,
                    scales=scales,
                )
                for obj, frames, locs, quats, scales in entry["members"]
                if obj is not None
            ]
            shape_keys = [
                ShapeKeyTrack(
                    obj_name=obj.name,
                    block_name=block_name,
                    frames=frames,
                    values=vals,
                )
                for obj, block_name, frames, vals in entry["shape_keys"]
                if obj is not None
            ]
            swap_vis = [
                SwapVisTrack(
                    obj_names=tuple(o.name for o in objs if o is not None),
                    frames=frames,
                    shown=shown,
                )
                for objs, frames, shown in entry["swap_vis"]
            ]
            color_tracks = [
                ColorTrack(
                    obj_name=obj.name,
                    retain=retain,
                    frames=frames,
                    holds=holds,
                    values=vals,
                )
                for obj, retain, frames, holds, vals in entry["colors"]
                if obj is not None
            ]
            instances.append(InstanceCache(
                root_name=entry["root_obj"].name,
                cast_uid=entry["cast_uid"],
                type_name=entry["type_name"],
                wrap_crossings=entry["wrap_crossings"],
                vis_obj_names=tuple(o.name for o in entry["vis_objs"] if o is not None),
                vis_always_active=entry["vis_always_active"],
                members=members,
                shape_keys=shape_keys,
                swap_vis=swap_vis,
                colors=color_tracks,
            ))
        return DecodedSimCache(
            frame_start=self.frame_start,
            n_frames=self.n_frames,
            root_pos=np.ascontiguousarray(self.root_pos, dtype=np.float32),
            root_quat=np.ascontiguousarray(self.root_quat, dtype=np.float32),
            active=np.ascontiguousarray(self.active, dtype=np.uint8),
            instances=instances,
        )


# ---------------------------------------------------------------------------
# Binary zlib serialization / deserialization
# ---------------------------------------------------------------------------

def encode_cache(cache: DecodedSimCache) -> bytes:
    """Serialize ``DecodedSimCache`` into a compact zlib-compressed bytes blob."""
    vec3_chunks: List[np.ndarray] = []
    vec3_count = 0
    vec4_chunks: List[np.ndarray] = []
    vec4_count = 0
    vec5_chunks: List[np.ndarray] = []
    vec5_count = 0
    f1_chunks: List[np.ndarray] = []
    f1_count = 0

    def push_v3(arr: np.ndarray) -> List[int]:
        nonlocal vec3_count
        a = np.ascontiguousarray(arr, dtype=np.float32).reshape(-1, 3)
        start = vec3_count
        vec3_chunks.append(a)
        vec3_count += len(a)
        return [start, len(a)]

    def push_v4(arr: np.ndarray) -> List[int]:
        nonlocal vec4_count
        a = np.ascontiguousarray(arr, dtype=np.float32).reshape(-1, 4)
        start = vec4_count
        vec4_chunks.append(a)
        vec4_count += len(a)
        return [start, len(a)]

    def push_v5(arr: np.ndarray) -> List[int]:
        nonlocal vec5_count
        a = np.ascontiguousarray(arr, dtype=np.float32).reshape(-1, 5)
        start = vec5_count
        vec5_chunks.append(a)
        vec5_count += len(a)
        return [start, len(a)]

    def push_f1(arr: np.ndarray) -> List[int]:
        nonlocal f1_count
        a = np.ascontiguousarray(arr, dtype=np.float32).ravel()
        start = f1_count
        f1_chunks.append(a)
        f1_count += len(a)
        return [start, len(a)]

    inst_meta = []
    for inst in cache.instances:
        m_meta = []
        for m in inst.members:
            entry = {
                "o": m.obj_name,
                "f": [int(x) for x in m.frames],
                "l": push_v3(m.locs),
                "q": push_v4(m.quats),
            }
            if m.scales is not None:
                entry["s"] = push_v3(m.scales)
            m_meta.append(entry)

        sk_meta = [
            {
                "o": sk.obj_name,
                "b": sk.block_name,
                "f": [int(x) for x in sk.frames],
                "v": push_f1(sk.values),
            }
            for sk in inst.shape_keys
        ]

        sv_meta = [
            {
                "o": list(sv.obj_names),
                "f": [int(x) for x in sv.frames],
                "s": [1 if bool(v) else 0 for v in sv.shown],
            }
            for sv in inst.swap_vis
        ]

        c_meta = []
        for c in inst.colors:
            width = int(c.values.shape[1]) if c.values.ndim == 2 else 4
            sl = push_v5(c.values) if width == 5 else push_v4(c.values)
            c_meta.append({
                "o": c.obj_name,
                "r": 1 if c.retain else 0,
                "w": width,
                "f": [int(x) for x in c.frames],
                "h": [1 if bool(h) else 0 for h in c.holds],
                "v": sl,
            })

        inst_meta.append({
            "r": inst.root_name,
            "u": int(inst.cast_uid),
            "t": inst.type_name,
            "w": list(inst.wrap_crossings),
            "vo": list(inst.vis_obj_names),
            "va": 1 if inst.vis_always_active else 0,
            "m": m_meta,
            "sk": sk_meta,
            "sv": sv_meta,
            "c": c_meta,
        })

    n_inst = len(cache.instances)
    meta = {
        "v": _FORMAT_VERSION,
        "fs": int(cache.frame_start),
        "nf": int(cache.n_frames),
        "ni": n_inst,
        "n3": vec3_count,
        "n4": vec4_count,
        "n5": vec5_count,
        "n1": f1_count,
        "inst": inst_meta,
    }
    meta_bytes = json.dumps(meta, separators=(",", ":")).encode("utf-8")

    root_pos = np.ascontiguousarray(cache.root_pos, dtype=np.float32)
    root_quat = np.ascontiguousarray(cache.root_quat, dtype=np.float32)
    active = np.ascontiguousarray(cache.active, dtype=np.uint8)
    v3_arr = np.concatenate(vec3_chunks, axis=0) if vec3_chunks else np.empty((0, 3), dtype=np.float32)
    v4_arr = np.concatenate(vec4_chunks, axis=0) if vec4_chunks else np.empty((0, 4), dtype=np.float32)
    v5_arr = np.concatenate(vec5_chunks, axis=0) if vec5_chunks else np.empty((0, 5), dtype=np.float32)
    f1_arr = np.concatenate(f1_chunks, axis=0) if f1_chunks else np.empty((0,), dtype=np.float32)

    raw = b"".join((
        struct.pack("<I", len(meta_bytes)),
        meta_bytes,
        root_pos.tobytes(),
        root_quat.tobytes(),
        active.tobytes(),
        v3_arr.tobytes(),
        v4_arr.tobytes(),
        v5_arr.tobytes(),
        f1_arr.tobytes(),
    ))
    return _MAGIC + zlib.compress(raw, level=6)


def decode_cache(blob: bytes) -> DecodedSimCache:
    """Deserialize a compressed blob produced by :func:`encode_cache`."""
    raw_bytes = bytes(blob)
    if len(raw_bytes) < 8 or raw_bytes[:4] != _MAGIC:
        raise ValueError("Invalid simulation cache header")
    raw = zlib.decompress(raw_bytes[4:])
    meta_len = struct.unpack_from("<I", raw, 0)[0]
    offset = 4 + meta_len
    meta = json.loads(raw[4:offset].decode("utf-8"))
    if int(meta.get("v", 0)) != _FORMAT_VERSION:
        raise ValueError(f"Unsupported simulation cache version: {meta.get('v')}")

    nf = int(meta["nf"])
    ni = int(meta["ni"])
    n3 = int(meta["n3"])
    n4 = int(meta["n4"])
    n5 = int(meta["n5"])
    n1 = int(meta["n1"])

    def take(shape, dtype):
        nonlocal offset
        count = 1
        for dim in shape:
            count *= dim
        nbytes = count * np.dtype(dtype).itemsize
        arr = np.frombuffer(raw, dtype=dtype, count=count, offset=offset).reshape(shape).copy()
        offset += nbytes
        return arr

    root_pos = take((nf, ni, 3), np.float32)
    root_quat = take((nf, ni, 4), np.float32)
    active = take((nf, ni), np.uint8)
    v3_arr = take((n3, 3), np.float32)
    v4_arr = take((n4, 4), np.float32)
    v5_arr = take((n5, 5), np.float32)
    f1_arr = take((n1,), np.float32)

    instances: List[InstanceCache] = []
    for item in meta["inst"]:
        members = []
        for m in item["m"]:
            ls, lc = m["l"]
            qs, qc = m["q"]
            scales = None
            if "s" in m:
                ss, sc = m["s"]
                scales = v3_arr[ss:ss + sc]
            members.append(MemberTrack(
                obj_name=str(m["o"]),
                frames=np.asarray(m["f"], dtype=np.float64),
                locs=v3_arr[ls:ls + lc],
                quats=v4_arr[qs:qs + qc],
                scales=scales,
            ))

        shape_keys = []
        for sk in item["sk"]:
            vs, vc = sk["v"]
            shape_keys.append(ShapeKeyTrack(
                obj_name=str(sk["o"]),
                block_name=str(sk["b"]),
                frames=np.asarray(sk["f"], dtype=np.float64),
                values=f1_arr[vs:vs + vc],
            ))

        swap_vis = [
            SwapVisTrack(
                obj_names=tuple(str(n) for n in sv["o"]),
                frames=np.asarray(sv["f"], dtype=np.float64),
                shown=np.asarray([bool(x) for x in sv["s"]], dtype=bool),
            )
            for sv in item["sv"]
        ]

        color_tracks = []
        for c in item["c"]:
            vs, vc = c["v"]
            width = int(c["w"])
            vals = v5_arr[vs:vs + vc] if width == 5 else v4_arr[vs:vs + vc]
            color_tracks.append(ColorTrack(
                obj_name=str(c["o"]),
                retain=bool(c["r"]),
                frames=np.asarray(c["f"], dtype=np.float64),
                holds=np.asarray([bool(h) for h in c["h"]], dtype=bool),
                values=vals,
            ))

        instances.append(InstanceCache(
            root_name=str(item["r"]),
            cast_uid=int(item["u"]),
            type_name=str(item["t"]),
            wrap_crossings=tuple(int(i) for i in item["w"]),
            vis_obj_names=tuple(str(n) for n in item["vo"]),
            vis_always_active=bool(item["va"]),
            members=members,
            shape_keys=shape_keys,
            swap_vis=swap_vis,
            colors=color_tracks,
        ))

    return DecodedSimCache(
        frame_start=int(meta["fs"]),
        n_frames=nf,
        root_pos=root_pos,
        root_quat=root_quat,
        active=active,
        instances=instances,
    )


# ---------------------------------------------------------------------------
# Collection storage & memory cache management
# ---------------------------------------------------------------------------

def store_cache(scene, coll, decoded: DecodedSimCache) -> bytes:
    """Compress and attach ``decoded`` onto ``coll`` and warm the memory cache."""
    blob = encode_cache(decoded)
    token = uuid.uuid4().hex
    coll[CACHE_BLOB_PROP] = blob
    coll[CACHE_TOKEN_PROP] = token
    coll[BAKED_KEYS_PROP] = False
    _MEMORY_CACHE[scene.name] = (token, decoded)
    return blob


def invalidate_memory_cache(scene_name: Optional[str] = None) -> None:
    if scene_name is None:
        _MEMORY_CACHE.clear()
    else:
        _MEMORY_CACHE.pop(scene_name, None)


def _output_collection(scene):
    from . import props
    s = props.settings(scene) if scene is not None else None
    return getattr(s, "output_collection", None) if s is not None else None


def has_cache(scene) -> bool:
    coll = _output_collection(scene)
    if coll is None:
        return False
    return CACHE_BLOB_PROP in coll


def cache_size_bytes(scene) -> int:
    coll = _output_collection(scene)
    if coll is None or CACHE_BLOB_PROP not in coll:
        return 0
    try:
        return len(coll[CACHE_BLOB_PROP])
    except TypeError:
        return 0


def is_baked_keyframes(scene) -> bool:
    """True when ``output_collection`` is driven by baked Blender Actions."""
    coll = _output_collection(scene)
    if coll is None:
        return False
    if bool(coll.get(BAKED_KEYS_PROP, False)):
        return True
    # Legacy .blend files saved before cached playback had no cache blob and
    # were driven by Actions directly.
    if CACHE_BLOB_PROP not in coll:
        return True
    return False


def get_decoded_cache(scene) -> Optional[DecodedSimCache]:
    """Return the decoded cache for ``scene``, hydrating from the collection blob if needed."""
    coll = _output_collection(scene)
    if coll is None or CACHE_BLOB_PROP not in coll:
        return None
    token = str(coll.get(CACHE_TOKEN_PROP, ""))
    hit = _MEMORY_CACHE.get(scene.name)
    if hit is not None and token and hit[0] == token:
        return hit[1]
    try:
        decoded = decode_cache(coll[CACHE_BLOB_PROP])
    except Exception:
        logger.exception("Failed to decode simulation cache on %s", coll.name)
        return None
    _MEMORY_CACHE[scene.name] = (token, decoded)
    return decoded


# ---------------------------------------------------------------------------
# Fast per-frame evaluator (integer frames + subframes)
# ---------------------------------------------------------------------------

def _eval_sparse_linear(frames: np.ndarray, values: np.ndarray, t: float) -> np.ndarray:
    n = len(frames)
    if n == 1 or t <= frames[0]:
        return values[0]
    if t >= frames[-1]:
        return values[-1]
    idx = bisect_right(frames, t) - 1
    if idx >= n - 1:
        return values[-1]
    t0 = float(frames[idx])
    t1 = float(frames[idx + 1])
    if t <= t0 or t1 <= t0:
        return values[idx]
    alpha = (t - t0) / (t1 - t0)
    return values[idx] * (1.0 - alpha) + values[idx + 1] * alpha


def _set_visibility(obj, hide: bool) -> None:
    if obj.hide_viewport != hide:
        obj.hide_viewport = hide
    if obj.get("pb_sim_authored_hide_render"):
        if not obj.hide_render:
            obj.hide_render = True
    elif obj.hide_render != hide:
        obj.hide_render = hide


def apply_frame(scene, frame_float: Optional[float] = None) -> bool:
    """Apply cached simulation state for ``frame_float`` (supports subframes).

    No-op when the scene has no cache or has been baked to native keyframes.
    """
    if scene is None or is_baked_keyframes(scene):
        return False
    decoded = get_decoded_cache(scene)
    if decoded is None or decoded.n_frames <= 0:
        return False

    if frame_float is None:
        frame_float = float(getattr(scene, "frame_current_final",
                                    scene.frame_current + scene.frame_subframe))

    t = float(frame_float) - float(decoded.frame_start)
    max_t = float(decoded.n_frames - 1)
    if t < 0.0:
        t = 0.0
    elif t > max_t:
        t = max_t

    f0 = int(math.floor(t))
    f1 = min(f0 + 1, decoded.n_frames - 1)
    u = t - float(f0)
    has_subframe = (u > 1e-9 and f1 > f0)

    objects = bpy.data.objects
    root_pos = decoded.root_pos
    root_quat = decoded.root_quat
    active = decoded.active
    from .colors import _ORIGINAL

    for inst_idx, inst in enumerate(decoded.instances):
        # 1. Root world transform
        root = objects.get(inst.root_name)
        if root is not None:
            if not has_subframe:
                p = root_pos[f0, inst_idx]
                q = root_quat[f0, inst_idx]
            else:
                if f0 in inst._wrap_set:
                    p = root_pos[f0, inst_idx]
                else:
                    p = root_pos[f0, inst_idx] * (1.0 - u) + root_pos[f1, inst_idx] * u
                q = root_quat[f0, inst_idx] * (1.0 - u) + root_quat[f1, inst_idx] * u
                norm = float(np.linalg.norm(q))
                if norm > 1e-12:
                    q = q / norm
            root.location = (float(p[0]), float(p[1]), float(p[2]))
            if root.rotation_mode != "QUATERNION":
                root.rotation_mode = "QUATERNION"
            root.rotation_quaternion = (float(q[0]), float(q[1]), float(q[2]), float(q[3]))

        # 2. Active visibility (React Split / Swap)
        if not inst.vis_always_active and inst.vis_obj_names:
            hide = not bool(active[f0, inst_idx])
            for name in inst.vis_obj_names:
                v_obj = objects.get(name)
                if v_obj is not None:
                    _set_visibility(v_obj, hide)

        # 3. Sparse articulated member transforms
        for m in inst.members:
            m_obj = objects.get(m.obj_name)
            if m_obj is None:
                continue
            loc = _eval_sparse_linear(m.frames, m.locs, t)
            quat = _eval_sparse_linear(m.frames, m.quats, t)
            q_norm = float(np.linalg.norm(quat))
            if q_norm > 1e-12:
                quat = quat / q_norm
            m_obj.location = (float(loc[0]), float(loc[1]), float(loc[2]))
            if m_obj.rotation_mode != "QUATERNION":
                m_obj.rotation_mode = "QUATERNION"
            m_obj.rotation_quaternion = (
                float(quat[0]), float(quat[1]), float(quat[2]), float(quat[3])
            )
            if m.scales is not None:
                sc = _eval_sparse_linear(m.frames, m.scales, t)
                m_obj.scale = (float(sc[0]), float(sc[1]), float(sc[2]))

        # 4. Sparse DNA/RNA shape-key weights
        for sk in inst.shape_keys:
            sk_obj = objects.get(sk.obj_name)
            if sk_obj is None or sk_obj.data is None:
                continue
            key_data = getattr(sk_obj.data, "shape_keys", None)
            if key_data is None:
                continue
            kb = key_data.key_blocks.get(sk.block_name)
            if kb is None:
                continue
            val = float(_eval_sparse_linear(sk.frames, sk.values, t))
            if abs(kb.value - val) > 1e-7:
                kb.value = val

        # 5. Sparse SWAP_OBJECTS visibility
        for sv in inst.swap_vis:
            idx = bisect_right(sv.frames, t) - 1
            if idx < 0:
                idx = 0
            elif idx >= len(sv.shown):
                idx = len(sv.shown) - 1
            hide = not bool(sv.shown[idx])
            for name in sv.obj_names:
                v_obj = objects.get(name)
                if v_obj is not None:
                    _set_visibility(v_obj, hide)

        # 6. Sparse per-copy pose colors (RGBA + optional _ORIGINAL blend weight)
        for c in inst.colors:
            c_obj = objects.get(c.obj_name)
            if c_obj is None:
                continue
            n = len(c.frames)
            if n == 0:
                continue
            if n == 1 or t <= c.frames[0]:
                val = c.values[0]
            elif t >= c.frames[-1]:
                val = c.values[-1]
            else:
                idx = bisect_right(c.frames, t) - 1
                if idx >= n - 1 or bool(c.holds[idx]):
                    val = c.values[idx]
                else:
                    t0 = float(c.frames[idx])
                    t1 = float(c.frames[idx + 1])
                    alpha = (t - t0) / (t1 - t0) if t1 > t0 else 0.0
                    val = c.values[idx] * (1.0 - alpha) + c.values[idx + 1] * alpha

            c_obj.color = (float(val[0]), float(val[1]), float(val[2]), float(val[3]))
            if c.retain and len(val) >= 5:
                new_orig = float(val[4])
                if abs(float(c_obj.get(_ORIGINAL, -1.0)) - new_orig) > 1e-7:
                    c_obj[_ORIGINAL] = new_orig
                    c_obj.update_tag(refresh={"OBJECT"})

    return True


# ---------------------------------------------------------------------------
# Optional conversion: Cache <-> Native Blender 5.0+ Slotted Actions
# ---------------------------------------------------------------------------

def bake_keyframes(scene) -> int:
    """Write native Blender 5.0+ slotted Actions from the stored cache (no re-sim).

    Returns the number of Action datablocks created.
    """
    from . import bake
    from .colors import _ORIGINAL

    coll = _output_collection(scene)
    if coll is None:
        raise ValueError("No simulation output to bake.")
    decoded = get_decoded_cache(scene)
    if decoded is None:
        raise ValueError("No cached simulation trajectory found to bake.")
    if is_baked_keyframes(scene):
        return 0

    objects = bpy.data.objects
    frame_start = decoded.frame_start
    n_frames = decoded.n_frames
    frames_arr = np.arange(frame_start, frame_start + n_frames, dtype=np.float64)

    actions_by_cast: Dict[int, object] = {}
    created_actions: List[object] = []

    def action_for(cast_uid: int, type_name: str):
        act = actions_by_cast.get(cast_uid)
        if act is None:
            act = bpy.data.actions.new(name=f"PB_Sim_{type_name}")
            act[bake.ACTION_TAG] = True
            act[bake.SIM_TAG] = True
            act[bake.GENERATED_TAG] = True
            act[bake.SCENE_NAME_TAG] = scene.name
            actions_by_cast[cast_uid] = act
            created_actions.append(act)
        return act

    for inst_idx, inst in enumerate(decoded.instances):
        action = action_for(inst.cast_uid, inst.type_name)
        root = objects.get(inst.root_name)
        if root is not None:
            pos = decoded.root_pos[:, inst_idx, :].astype(np.float64)
            quat = decoded.root_quat[:, inst_idx, :].astype(np.float64)
            crossings = list(inst.wrap_crossings) or None
            for axis in range(3):
                bake._write_fcurve_bulk(
                    action, root, "location", frames_arr, pos[:, axis],
                    index=axis, constant_indices=crossings,
                )
            for comp in range(4):
                bake._write_fcurve_bulk(
                    action, root, "rotation_quaternion", frames_arr, quat[:, comp],
                    index=comp,
                )

        if not inst.vis_always_active and inst.vis_obj_names:
            vis_objs = [objects[n] for n in inst.vis_obj_names if n in objects]
            if vis_objs:
                bake._write_visibility_keys(
                    action, vis_objs, decoded.active[:, inst_idx].astype(bool), frame_start
                )

        for m in inst.members:
            m_obj = objects.get(m.obj_name)
            if m_obj is None:
                continue
            sf = m.frames + float(frame_start)
            locs = m.locs.astype(np.float64)
            quats = m.quats.astype(np.float64)
            for axis in range(3):
                bake._write_fcurve_bulk(action, m_obj, "location", sf, locs[:, axis], index=axis)
            for comp in range(4):
                bake._write_fcurve_bulk(
                    action, m_obj, "rotation_quaternion", sf, quats[:, comp], index=comp
                )
            if m.scales is not None:
                scales = m.scales.astype(np.float64)
                for axis in range(3):
                    bake._write_fcurve_bulk(
                        action, m_obj, "scale", sf, scales[:, axis], index=axis
                    )

        for sk in inst.shape_keys:
            sk_obj = objects.get(sk.obj_name)
            if sk_obj is None or sk_obj.data is None:
                continue
            key_data = getattr(sk_obj.data, "shape_keys", None)
            if key_data is None:
                continue
            sf = sk.frames + float(frame_start)
            bake._write_fcurve_bulk(
                action, key_data, f'key_blocks["{sk.block_name}"].value',
                sf, sk.values.astype(np.float64),
            )

        for sv in inst.swap_vis:
            v_objs = [objects[n] for n in sv.obj_names if n in objects]
            if not v_objs:
                continue
            sf = sv.frames + float(frame_start)
            hidden_vals = np.array([0.0 if bool(s) else 1.0 for s in sv.shown], dtype=np.float64)
            for obj in v_objs:
                bake._write_fcurve_bulk(
                    action, obj, "hide_viewport", sf, hidden_vals, interpolation="CONSTANT"
                )
                if not obj.get("pb_sim_authored_hide_render"):
                    bake._write_fcurve_bulk(
                        action, obj, "hide_render", sf, hidden_vals, interpolation="CONSTANT"
                    )

        for c in inst.colors:
            c_obj = objects.get(c.obj_name)
            if c_obj is None or len(c.values) == 0:
                continue
            sf = c.frames + float(frame_start)
            vals = c.values.astype(np.float64)
            c_obj.color = (float(vals[0, 0]), float(vals[0, 1]), float(vals[0, 2]), float(vals[0, 3]))
            if c.retain and vals.shape[1] >= 5:
                c_obj[_ORIGINAL] = float(vals[0, 4])
            holds = [i for i, h in enumerate(c.holds) if bool(h)]
            for idx in range(vals.shape[1]):
                if np.all(vals[:, idx] == vals[0, idx]):
                    continue
                path = "color" if idx < 4 else f'["{_ORIGINAL}"]'
                bake._write_fcurve_bulk(
                    action, c_obj, path, sf, vals[:, idx],
                    index=idx if idx < 4 else -1,
                    constant_indices=holds,
                )

    coll[BAKED_KEYS_PROP] = True
    # Re-evaluate the current frame via the newly written Actions.
    scene.frame_set(scene.frame_current, subframe=scene.frame_subframe)
    return len(created_actions)


def unbake_keyframes(scene) -> int:
    """Remove baked simulation Actions and return to cached playback.

    Returns the number of Actions removed.
    """
    from . import bake

    coll = _output_collection(scene)
    if coll is None:
        raise ValueError("No simulation output found.")
    if CACHE_BLOB_PROP not in coll:
        raise ValueError("This simulation has no compressed cache to fall back to.")

    for obj in list(coll.all_objects):
        ad = getattr(obj, "animation_data", None)
        if ad is not None and ad.action is not None and ad.action.get(bake.ACTION_TAG):
            obj.animation_data_clear()
        data = getattr(obj, "data", None)
        sk = getattr(data, "shape_keys", None) if data is not None else None
        if sk is not None:
            sk_ad = getattr(sk, "animation_data", None)
            if sk_ad is not None and sk_ad.action is not None and sk_ad.action.get(bake.ACTION_TAG):
                sk.animation_data_clear()

    removed = 0
    for act in list(bpy.data.actions):
        if act.get(bake.ACTION_TAG) and act.users == 0:
            try:
                bpy.data.actions.remove(act)
                removed += 1
            except RuntimeError:
                pass

    coll[BAKED_KEYS_PROP] = False
    apply_frame(scene)
    return removed
