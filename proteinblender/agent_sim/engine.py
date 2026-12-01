"""Agents that only ever move by Brownian motion, and the brains that change them.

No ``bpy`` here: plain NumPy, so the same code runs in Blender and in tests.

* A **body** is one agent: a rigid set of beads (its puppet in its current
  pose) with a position and an orientation in the box.
* A **brain** is states and rules. A TIMER rule fires after a wait in frames,
  fixed or random; a MEET rule fires when the agent touches a chosen partner in
  a chosen state, optionally only while both binding sites face each other.
* Nothing pulls or steers an agent. A step is a random displacement and turn,
  refused if it would drive beads together or through a wall. Two agents that
  stick stay exactly where the walk brought them and then diffuse as one body.

Lengths are nm and time is ns; rule waits are frames.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

# Stokes-Einstein, sphere of radius R nm in water at 298 K.
TRANSLATION = 0.245     # nm^2/ns, over R
ROTATION = 0.184        # rad^2/ns, over R^3

TIMER, MEET = "TIMER", "MEET"
MAX_STEP_NM = 0.35      # largest rms displacement per substep
MAX_SUBSTEPS = 12


@dataclass(frozen=True)
class Rule:
    from_state: int
    to_state: int
    trigger: str = TIMER
    wait: float = 48.0
    random_wait: bool = False
    release: bool = False
    partner_type: int = -1
    partner_state: int = -1         # -1: any
    partner_to: int = -1            # -1: unchanged
    reach: float = 0.6
    facing: bool = False
    cone_deg: float = 60.0
    stick: bool = True


@dataclass(frozen=True)
class AgentType:
    name: str
    count: int
    beads: tuple                    # per state, (m, 3) nm about the agent's root
    bead_radius: float
    rules: tuple = ()
    mobility: float = 1.0
    site: tuple | None = None       # direction of the binding site, agent space
    start_state: int = 0


@dataclass
class Event:
    frame: int
    kind: str                       # "STATE", "BIND", "TOUCH" (no sticking) or "RELEASE"
    agent: int
    state: int = -1
    partner: int = -1


@dataclass
class Result:
    position: np.ndarray            # (frames, agents, 3) nm, box centred on 0
    rotation: np.ndarray            # (frames, agents, 4) w x y z
    state: np.ndarray               # (frames, agents)
    partner: np.ndarray             # (frames, agents)
    events: list = field(default_factory=list)
    agent_type: np.ndarray = None
    skipped: int = 0                # frames run before the first one kept
    found: bool = True


def qmul(a, b):
    w, x, y, z = a
    W, X, Y, Z = b
    return np.array([w*W - x*X - y*Y - z*Z, w*X + x*W + y*Z - z*Y,
                     w*Y - x*Z + y*W + z*X, w*Z + x*Y - y*X + z*W])


def qmat(q):
    w, x, y, z = q
    return np.array([[1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
                     [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
                     [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)]])


def qvec(v):
    angle = float(np.linalg.norm(v))
    if angle < 1e-12:
        return np.array([1.0, 0, 0, 0])
    return np.concatenate([[math.cos(angle / 2)], v / angle * math.sin(angle / 2)])


class Simulation:
    def __init__(self, types, box, seed=1, ns_per_frame=1.0):
        self.types = tuple(types)
        self.half = np.full(3, box / 2.0)
        self.rng = np.random.default_rng(seed)
        self.ns = float(ns_per_frame)
        self.kind = np.concatenate([np.full(t.count, i, int)
                                    for i, t in enumerate(self.types)] or [np.zeros(0, int)])
        self.n = len(self.kind)
        self.state = np.array([self.types[k].start_state for k in self.kind], int)
        self.q = self.rng.normal(size=(self.n, 4))
        self.q /= np.linalg.norm(self.q, axis=1, keepdims=True) if self.n else 1
        self.pos = np.zeros((self.n, 3))
        self.partner = np.full(self.n, -1, int)
        self.entered = np.zeros(self.n, int)
        self.waits = [{} for _ in range(self.n)]
        self.frame = 0
        self.events = []
        # Furthest bead of each state: how near two roots must be to look closer.
        self.extent = [[float(np.linalg.norm(b, axis=1).max()) + t.bead_radius
                        for b in t.beads] for t in self.types]
        # Motion uses the size of the start state, so a pose change is not a
        # change of medium.
        self.size = np.array([self._gyration(t) for t in self.types])
        self._world = [None] * self.n
        self._place()
        for i in range(self.n):
            self._enter(i, self.state[i], log=False)

    @staticmethod
    def _gyration(t):
        b = t.beads[t.start_state]
        rg = math.sqrt(float(((b - b.mean(0)) ** 2).sum(1).mean()))
        return max(math.sqrt(5 / 3) * rg, t.bead_radius)

    # ----------------------------------------------------------- geometry
    def beads(self, i):
        if self._world[i] is None:
            b = self.types[self.kind[i]].beads[self.state[i]]
            self._world[i] = b @ qmat(self.q[i]).T + self.pos[i]
        return self._world[i]

    def _radius(self, i):
        return self.types[self.kind[i]].bead_radius

    def _reach_of(self, i):
        return self.extent[self.kind[i]][self.state[i]]

    def wall_depth(self, i):
        return max(0.0, float((np.abs(self.beads(i)) + self._radius(i) - self.half).max()))

    def gap(self, i, j):
        """Distance between the nearest bead surfaces; negative is overlap."""
        d = self.beads(i)[:, None] - self.beads(j)[None]
        return math.sqrt(float((d * d).sum(-1).min())) - self._radius(i) - self._radius(j)

    def _depth(self, members):
        depth = max(self.wall_depth(i) for i in members)
        for i in members:
            dist = np.linalg.norm(self.pos - self.pos[i], axis=1)
            for j in np.flatnonzero(dist < self._reach_of(i) + self._max_extent):
                if j not in members and dist[j] < self._reach_of(i) + self._reach_of(j):
                    depth = max(depth, -self.gap(i, int(j)))
        return depth

    @property
    def _max_extent(self):
        return max(max(e) for e in self.extent)

    def _place(self):
        order = sorted(range(self.n), key=lambda i: -self._reach_of(i))
        placed = []
        for i in order:
            for _ in range(400):
                room = np.maximum(self.half - 0.5, 0)
                self.pos[i] = self.rng.uniform(-room, room)
                self.q[i] = qvec(self.rng.normal(size=3) * 3)
                self._world[i] = None
                if self.wall_depth(i) == 0 and all(
                        np.linalg.norm(self.pos[i] - self.pos[j]) >
                        self._reach_of(i) + self._reach_of(j) or self.gap(i, j) > 0.1
                        for j in placed):
                    break
            else:
                raise ValueError("The box is too small for this many agents. "
                                 "Make it larger or use fewer agents.")
            placed.append(i)

    # ------------------------------------------------------------- brains
    def _enter(self, i, state, log=True):
        self.state[i] = state
        self.entered[i] = self.frame
        self._world[i] = None
        self.waits[i] = {}
        for k, rule in enumerate(self.types[self.kind[i]].rules):
            if rule.trigger == TIMER and rule.from_state == state:
                wait = rule.wait
                if rule.random_wait:
                    wait = self.rng.exponential(max(wait, 1e-6))
                self.waits[i][k] = max(1, int(round(wait)))
        if log:
            self.events.append(Event(self.frame, "STATE", int(i), int(state)))

    def _release(self, i):
        j = int(self.partner[i])
        if j < 0:
            return -1
        self.partner[i] = self.partner[j] = -1
        self.events.append(Event(self.frame, "RELEASE", int(i), partner=j))
        return j

    def _timers(self):
        for i in range(self.n):
            due = [(w, k) for k, w in self.waits[i].items()
                   if self.frame - self.entered[i] >= w]
            if not due:
                continue
            _w, k = min(due)
            rule = self.types[self.kind[i]].rules[k]
            other = int(self.partner[i])
            if rule.release:
                self._release(i)
            self._enter(i, rule.to_state)
            if other >= 0 and rule.partner_to >= 0 and (
                    rule.partner_type in (-1, self.kind[other])):
                self._enter(other, rule.partner_to)

    def faces(self, i, j, cone_deg):
        site = self.types[self.kind[i]].site
        if site is None:
            return True
        to = self.beads(j).mean(0) - self.beads(i).mean(0)
        axis = qmat(self.q[i]) @ np.asarray(site, float)
        cos = float(axis @ to) / (np.linalg.norm(axis) * np.linalg.norm(to) + 1e-12)
        return cos >= math.cos(math.radians(cone_deg))

    def _meetings(self):
        changed = set()
        for i in self.rng.permutation(self.n):
            i = int(i)
            for rule in self.types[self.kind[i]].rules:
                if (rule.trigger != MEET or rule.from_state != self.state[i]
                        or i in changed or (rule.stick and self.partner[i] >= 0)):
                    continue
                best = None
                for j in np.flatnonzero(self.kind == rule.partner_type):
                    j = int(j)
                    if (j == i or j in changed
                            or rule.partner_state not in (-1, self.state[j])
                            or (rule.stick and self.partner[j] >= 0)):
                        continue
                    far = self._reach_of(i) + self._reach_of(j) + rule.reach
                    if np.linalg.norm(self.pos[i] - self.pos[j]) > far:
                        continue
                    gap = self.gap(i, j)
                    if gap > rule.reach or (best and gap >= best[0]):
                        continue
                    if rule.facing and not (self.faces(i, j, rule.cone_deg)
                                            and self.faces(j, i, rule.cone_deg)):
                        continue
                    best = (gap, j)
                if best is None:
                    continue
                j = best[1]
                if rule.stick:
                    self.partner[i], self.partner[j] = j, i
                    self.events.append(Event(self.frame, "BIND", i, partner=j))
                else:
                    self.events.append(Event(self.frame, "TOUCH", i, partner=j))
                self._enter(i, rule.to_state)
                if rule.partner_to >= 0:
                    self._enter(j, rule.partner_to)
                changed.update((i, j))

    # ------------------------------------------------------------- motion
    def _move(self, members, dt):
        kinds = [self.kind[i] for i in members]
        # A pair diffuses as a sphere of the two volumes together.
        radius = float(sum(self.size[k] ** 3 for k in kinds) ** (1 / 3))
        mobility = min(self.types[k].mobility for k in kinds)
        step = self.rng.normal(size=3) * math.sqrt(2 * TRANSLATION / radius * mobility * dt)
        turn = qvec(self.rng.normal(size=3) * math.sqrt(2 * ROTATION / radius ** 3 * mobility * dt))
        old = [(self.pos[i].copy(), self.q[i].copy(), self._world[i]) for i in members]
        before = self._depth(members)
        pivot = np.mean([self.beads(i).mean(0) for i in members], axis=0)
        rot = qmat(turn)
        for i in members:
            self.pos[i] = pivot + rot @ (self.pos[i] - pivot) + step
            self.q[i] = qmul(turn, self.q[i])
            self.q[i] /= np.linalg.norm(self.q[i])
            self._world[i] = None
        # A pose change can leave beads overlapping; a step out of it is allowed.
        if self._depth(members) > before + 1e-9:
            for i, (p, q, w) in zip(members, old):
                self.pos[i], self.q[i], self._world[i] = p, q, w

    def substeps(self):
        if not self.n:
            return 1
        fastest = max(TRANSLATION / self.size[k] * self.types[k].mobility
                      for k in set(self.kind.tolist()))
        rms = math.sqrt(6 * fastest * self.ns)
        return int(min(MAX_SUBSTEPS, max(1, math.ceil((rms / MAX_STEP_NM) ** 2))))

    def step(self):
        self.frame += 1
        count = self.substeps()
        for _ in range(count):
            for i in self.rng.permutation(self.n):
                i = int(i)
                j = int(self.partner[i])
                if j < 0:
                    self._move([i], self.ns / count)
                elif i < j:
                    self._move([i, j], self.ns / count)
            self._meetings()
        self._timers()

    def run(self, frames, skip_wait=False, max_wait=20000, lead=0.35):
        """Simulate ``frames`` frames. With ``skip_wait`` the walk runs unseen
        until the first meeting and the frames kept start shortly before it."""
        def snap():
            track.append((self.pos.copy(), self.q.copy(), self.state.copy(),
                          self.partner.copy()))
        track, bound = [], None
        snap()
        start, found = 0, True
        if skip_wait:
            while bound is None and self.frame < max_wait:
                self.step()
                snap()
                bound = next((e.frame for e in self.events if e.kind in ("BIND", "TOUCH")), None)
            found = bound is not None
            start = max(0, bound - int(frames * lead)) if found else 0
        while len(track) < start + frames:
            self.step()
            snap()
        track = track[start:start + frames]
        events = [Event(e.frame - start, e.kind, e.agent, e.state, e.partner)
                  for e in self.events if 0 <= e.frame - start < frames]
        cols = [np.array(c) for c in zip(*track)]
        return Result(*cols, events=events, agent_type=self.kind.copy(),
                      skipped=start, found=found)
