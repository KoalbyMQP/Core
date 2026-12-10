import threading

import pytest

from arm_ik.motion import Runner, plan


def test_plan_segments_and_profile():
    wps = plan(
        {"a": 0.0, "b": 10.0}, {"a": 90.0, "b": 10.0}, max_speed_deg_s=45, segment_seconds=0.5
    )
    assert len(wps) == 4
    assert wps[-1] == pytest.approx({"a": 90.0, "b": 10.0})
    steps = [w["a"] for w in wps]
    assert steps == sorted(steps)
    # Slow at both ends.
    assert steps[0] < 90 / 4 and 90 - steps[-2] < 90 / 4


def test_plan_unknown_start_goes_straight():
    assert plan({}, {"a": 30.0}, 45, 0.3) == [{"a": 30.0}]


def test_runner_runs_and_stops():
    sent = []
    finished = threading.Event()
    gate = threading.Event()

    def wait(stop, seconds):
        gate.wait(1)
        return stop.is_set()

    r = Runner(wait=wait)
    result = {}
    r.start(
        [{"a": 1}, {"a": 2}, {"a": 3}],
        0.1,
        lambda wp, s: sent.append(wp["a"]),
        lambda wp, last: None,
        lambda stopped: (result.update(stopped=stopped), finished.set()),
    )
    r.stop(wait=0)
    gate.set()
    assert finished.wait(2)
    assert result["stopped"] and sent == [1]
