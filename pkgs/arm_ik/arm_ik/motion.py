"""Turning a goal pose into a stream of short motor moves, and running that stream.

crab_api moves one motor per MotorMove and rejects move times over about half a second, so a
move between two poses is cut into segments of `segment_seconds`. Every joint moves on the
same smooth (cosine) profile, so all joints start and arrive together. The slowest joint at
`max_speed_deg_s` sets the duration.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable


def plan(
    start: dict[str, float], goal: dict[str, float], max_speed_deg_s: float, segment_seconds: float
) -> list[dict[str, float]]:
    """Waypoints (motor degrees by joint) from start to goal; the last one is the goal.

    Joints missing from `start` (position unknown) go straight to the goal in the first
    segment.
    """
    if not goal:
        return []
    known = {k: v for k, v in start.items() if k in goal}
    distance = max((abs(goal[k] - known[k]) for k in known), default=0.0)
    duration = distance / max_speed_deg_s
    steps = max(1, math.ceil(duration / segment_seconds - 1e-9))
    waypoints = []
    for i in range(1, steps + 1):
        s = 0.5 - 0.5 * math.cos(math.pi * i / steps)  # 0 -> 1, slow at both ends
        waypoints.append(
            {k: (known[k] + s * (g - known[k]) if k in known else g) for k, g in goal.items()}
        )
    return waypoints


class Runner:
    """Runs one move at a time in a background thread. Starting a new move stops the old one.

    `send(waypoint, seconds)` is called once per segment; `on_step(waypoint, done)` after the
    segment's time has passed. `on_finish(stopped)` runs at the end.
    """

    def __init__(self, wait: Callable[[threading.Event, float], bool] | None = None):
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # wait(stop_event, seconds) returns True when a stop was requested meanwhile.
        self._wait = wait or (lambda event, seconds: event.wait(seconds))

    @property
    def busy(self) -> bool:
        t = self._thread
        return t is not None and t.is_alive()

    def start(self, waypoints, seconds, send, on_step, on_finish=None):
        self.stop()
        with self._lock:
            self._stop = threading.Event()
            stop = self._stop
            wait = self._wait

            def run():
                stopped = False
                for i, wp in enumerate(waypoints):
                    if stop.is_set():
                        stopped = True
                        break
                    send(wp, seconds)
                    if wait(stop, seconds):
                        # The motors keep going to this waypoint; report it as reached.
                        on_step(wp, i + 1 == len(waypoints))
                        stopped = True
                        break
                    on_step(wp, i + 1 == len(waypoints))
                if on_finish:
                    on_finish(stopped)

            self._thread = threading.Thread(target=run, name="arm-ik-move", daemon=True)
            self._thread.start()

    def stop(self, wait: float = 2.0):
        with self._lock:
            self._stop.set()
            t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(wait)
