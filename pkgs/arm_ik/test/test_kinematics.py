import math
from pathlib import Path

import numpy as np
import pytest

from arm_ik.kinematics import Chain, URDFError, parse_urdf, rpy_to_matrix

URDF_DIR = Path(__file__).resolve().parent.parent / "urdf"

TWO_LINK = """
<robot name="two">
  <link name="base"/><link name="upper"/><link name="lower"/><link name="hand"/>
  <joint name="shoulder" type="revolute">
    <parent link="base"/><child link="upper"/><axis xyz="0 0 1"/>
    <limit lower="-3" upper="3"/>
  </joint>
  <joint name="elbow" type="revolute">
    <parent link="upper"/><child link="lower"/><origin xyz="0.2 0 0"/><axis xyz="0 0 1"/>
    <limit lower="-3" upper="3"/>
  </joint>
  <joint name="wrist" type="fixed">
    <parent link="lower"/><child link="hand"/><origin xyz="0.1 0 0"/>
  </joint>
</robot>
"""


def two_link():
    return Chain(parse_urdf(TWO_LINK), "base", "hand")


def test_fk_planar():
    c = two_link()
    assert np.allclose(c.fk([0, 0])[:3, 3], [0.3, 0, 0])
    assert np.allclose(c.fk([math.pi / 2, 0])[:3, 3], [0, 0.3, 0])
    assert np.allclose(c.fk([0, math.pi / 2])[:3, 3], [0.2, 0.1, 0])


def test_solve_reaches_and_prefers_small_motion():
    c = two_link()
    r = c.solve([0.2, 0.1, 0], seed=[0, 1.5])
    assert r.reachable and r.position_error < 1e-4
    assert np.allclose(c.fk(r.q)[:3, 3], [0.2, 0.1, 0], atol=1e-4)
    # Elbow-down answer, close to the seed, not the mirrored elbow-up one.
    assert r.q[1] > 0


def test_unreachable_reports_closest():
    r = two_link().solve([1.0, 0, 0])
    assert not r.reachable
    assert r.position_error == pytest.approx(0.7, abs=1e-3)


def test_limits_override_and_errors():
    u = parse_urdf(TWO_LINK)
    c = Chain(u, "base", "hand", limits={"elbow": (0.0, 0.0)})
    r = c.solve([0, 0.3, 0])
    assert r.reachable and r.q[1] == 0.0
    with pytest.raises(URDFError):
        Chain(u, "hand", "base")
    with pytest.raises(URDFError):
        Chain(u, "base", "nope")
    with pytest.raises(URDFError):
        Chain(u, "base", "hand", limits={"wrist": (0, 1)})
    with pytest.raises(URDFError):
        parse_urdf(
            '<robot><joint name="j" type="revolute"><parent link="a"/>'
            '<child link="b"/></joint></robot>'
        )


@pytest.mark.parametrize(
    "urdf,base,tip",
    [
        ("test_master.urdf", "base_link-chest-head", "left-wrist-link"),
        ("test_master.urdf", "base_link-chest-head", "right-wrist-link"),
        ("master_assembly_v6.urdf", "chest", "hand_left"),
    ],
)
def test_real_urdfs_round_trip(urdf, base, tip):
    c = Chain(parse_urdf((URDF_DIR / urdf).read_text()), base, tip, tip_offset=(0, 0, -0.05))
    rng = np.random.default_rng(3)
    for _ in range(10):
        q = rng.uniform(c.lower, c.upper)
        r = c.solve(c.fk(q)[:3, 3], seed=c.home())
        assert r.reachable, (q, r)


def test_full_orientation_on_five_joints():
    c = Chain(parse_urdf((URDF_DIR / "master_assembly_v6.urdf").read_text()), "chest", "hand_left")
    q = np.array([-1.0, 0.4, -0.8, 0.3, 0.6])
    t = c.fk(q)
    r = c.solve(t[:3, 3], t[:3, :3], mode="full")
    assert r.reachable
    assert r.rotation_error < 1.0


def test_orientation_best_effort_on_four_joints():
    # A 4-joint arm can't take any orientation: position wins, the leftover is reported.
    c = Chain(
        parse_urdf((URDF_DIR / "test_master.urdf").read_text()),
        "base_link-chest-head",
        "left-wrist-link",
        tip_offset=(0, 0, -0.05),
    )
    target = c.fk(c.home())[:3, 3]
    r = c.solve(target, rpy_to_matrix(1.0, 1.0, 1.0), mode="full")
    assert r.position_error < 0.005
    assert r.rotation_error > 5 and not r.reachable
