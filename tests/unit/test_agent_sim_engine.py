"""The agent engine against physics and geometry worked out by hand."""

import math

import numpy as np
import pytest

from proteinblender.agent_sim import engine as E

pytestmark = pytest.mark.unit
BALL = np.zeros((1, 3))


def ball(name="A", count=1, radius=1.0, states=1, **kw):
    return E.AgentType(name, count, (BALL,) * states, radius, **kw)


def test_a_free_walk_spreads_as_6Dt():
    sim = E.Simulation([ball(count=60, radius=1.0)], box=4000, seed=3, ns_per_frame=1.0)
    start = sim.pos.copy()
    for _ in range(60):
        sim.step()
    msd = ((sim.pos - start) ** 2).sum(1).mean()
    expected = 6 * 0.245 * 60          # D = 0.245 / R nm^2/ns, R = 1 nm, 60 ns
    assert msd == pytest.approx(expected, rel=0.35)
    # No drift: the mean displacement stays inside 4 standard errors.
    drift = (sim.pos - start).mean(0)
    assert np.all(np.abs(drift) < 4 * math.sqrt(2 * 0.245 * 60 / 60))


def test_agents_never_overlap_or_leave_the_box():
    sim = E.Simulation([ball(count=12, radius=1.0)], box=12, seed=5, ns_per_frame=2.0)
    for _ in range(80):
        sim.step()
        assert np.abs(sim.pos).max() <= 5 + 1e-6            # 6 nm half box - 1 nm radius
        d = np.linalg.norm(sim.pos[:, None] - sim.pos[None], axis=-1)
        assert d[~np.eye(12, dtype=bool)].min() >= 2 - 1e-6


def test_timers_cycle_on_the_frames_asked_for():
    rules = (E.Rule(0, 1, wait=10), E.Rule(1, 0, wait=25))
    sim = E.Simulation([ball(states=2, rules=rules)], box=20)
    result = sim.run(100)
    assert [(e.frame, e.state) for e in result.events] == [(10, 1), (35, 0), (45, 1), (70, 0), (80, 1)]


def test_random_timers_average_the_wait():
    rules = (E.Rule(0, 1, wait=30, random_wait=True),)
    sim = E.Simulation([ball(count=400, radius=0.1, states=2, rules=rules, mobility=0.0)], box=200, seed=2)
    waits = [w for d in sim.waits for w in d.values()]
    assert np.mean(waits) == pytest.approx(30, rel=0.2)
    assert len(set(waits)) > 20


def pair(**meet):
    meets = E.Rule(0, 1, E.MEET, partner_type=1, partner_state=0, partner_to=1, reach=0.5, **meet)
    lets_go = E.Rule(1, 2, wait=15, release=True, partner_to=0)
    return [ball("A", states=3, rules=(meets, lets_go)), ball("B", states=2)]


def test_a_touch_binds_where_they_are_then_lets_go():
    sim = E.Simulation(pair(), box=9, seed=1, ns_per_frame=1.0)
    result = sim.run(400)
    bind = next(e for e in result.events if e.kind == "BIND")
    free = next(e for e in result.events if e.kind == "RELEASE")
    assert free.frame - bind.frame == 15
    held = slice(bind.frame, free.frame)
    rel = result.position[held, 1] - result.position[held, 0]
    dist = np.linalg.norm(rel, axis=1)
    assert np.ptp(dist) < 1e-6                   # rigid while bound
    assert 2.0 <= dist[0] <= 2.5                 # touching, not inside, not pulled in
    # Nothing is pulled in: the step that bound them is no longer than a walk's.
    jump = np.linalg.norm(np.diff(result.position[:, :2], axis=0), axis=-1)
    assert jump[bind.frame - 1].max() <= jump[:bind.frame].max() + 1e-9
    assert result.state[bind.frame, 0] == 1 and result.state[bind.frame, 1] == 1
    assert result.state[free.frame, 0] == 2 and result.state[free.frame, 1] == 0


def test_they_only_bind_while_the_sites_face():
    a, b = pair(facing=True, cone_deg=40)
    a = E.AgentType(**{**a.__dict__, "site": (0, 0, 1.0)})
    b = E.AgentType(**{**b.__dict__, "site": (1.0, 0, 0)})
    angles = []
    for seed in range(6):
        sim = E.Simulation([a, b], box=8, seed=seed, ns_per_frame=1.0)
        for _ in range(1500):
            sim.step()
            if any(e.kind == "BIND" for e in sim.events):
                break
        else:
            continue
        to = sim.pos[1] - sim.pos[0]
        to /= np.linalg.norm(to)
        angles.append(math.degrees(math.acos(E.qmat(sim.q[0])[:, 2] @ to)))
        angles.append(math.degrees(math.acos(-(E.qmat(sim.q[1])[:, 0] @ to))))
    assert len(angles) >= 4
    assert max(angles) <= 40.01


def test_skip_wait_keeps_the_same_unguided_walk():
    plain = E.Simulation(pair(), box=14, seed=4, ns_per_frame=0.5).run(3000)
    bind = next(e.frame for e in plain.events if e.kind == "BIND")
    cut = E.Simulation(pair(), box=14, seed=4, ns_per_frame=0.5).run(60, skip_wait=True)
    assert cut.found and cut.skipped == max(0, bind - 21)
    assert np.allclose(cut.position, plain.position[cut.skipped:cut.skipped + 60])


def test_same_seed_same_result():
    a = E.Simulation(pair(), box=12, seed=9).run(80)
    b = E.Simulation(pair(), box=12, seed=9).run(80)
    c = E.Simulation(pair(), box=12, seed=10).run(80)
    assert np.array_equal(a.position, b.position)
    assert not np.array_equal(a.position, c.position)


def test_an_overfull_box_says_so():
    with pytest.raises(ValueError, match="too small"):
        E.Simulation([ball(count=60, radius=2)], box=8)
