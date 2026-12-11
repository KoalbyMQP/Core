"""arm_ik: move an arm by telling it where the hand should go.

The app reads a URDF and an arm configuration, solves inverse kinematics for any chain in
that URDF, and drives the arm's motors through crab_api (/motor/move), with its own bridge
loaded through /motor/load_bridge.

The configuration is the one last applied from the Driver Station (`configure`), which is
saved with its URDF in `state_dir` and read back at every start. Until someone applies one,
it is the one shipped in the image (config/arms.toml).

The Driver Station talks to it through zara_commands (see README.md for every command).
Positions are millimetres and angles are degrees, in the frame of each arm's base link.

Nothing moves while the `dry_run` control is on (the default): moves are planned and shown
as if they ran, but no MotorMove is published.
"""

import math
import os
import threading
import time

import numpy as np
import rclpy
import zara_commands as zc
from ament_index_python import get_package_share_directory
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from zaraos_interfaces.msg import MotorMove
from zaraos_interfaces.srv import GetMotorState, LoadBridge

from .config import (
    Arm,
    Config,
    ConfigError,
    bridge_toml,
    build_arms,
    clear_saved,
    config_from_dict,
    config_to_dict,
    load_config,
    load_saved,
    save_config,
)
from .kinematics import (
    ORIENTATION_MODES,
    Chain,
    URDFError,
    matrix_to_rpy,
    parse_urdf,
    rpy_to_matrix,
)
from .motion import Runner, plan

TELEMETRY_HZ = 10
# The longest reading one arm's motors may take, all its joints together. Keep it under the
# 5 s Cortex allows a command, and above crab_api's angle_timeout (0.5 s for each joint).
STATE_TIMEOUT_S = 4
# Where the applied configuration is kept. In the image this directory exists only when a
# volume is mounted there (zaraos.json mounts the robot's /data/arm_ik), which is what lets
# the configuration outlive the container.
DEFAULT_STATE_DIR = "/var/lib/arm_ik"


class ArmIKNode(Node):
    def __init__(self):
        super().__init__("arm_ik")
        default_config = os.path.join(get_package_share_directory("arm_ik"), "config", "arms.toml")
        self.config_file = self.declare_parameter("config_file", default_config).value
        # Empty turns saving off: every start then uses config_file.
        self.state_dir = self.declare_parameter("state_dir", DEFAULT_STATE_DIR).value or None

        self.lock = threading.RLock()
        self.dry_run = True
        self.speed = None  # deg/s override from the speed control
        self.runner = Runner()
        self.move_pub = self.create_publisher(MotorMove, "/motor/move", 10)
        self.bridge_client = self.create_client(LoadBridge, "/motor/load_bridge")
        self.state_client = self.create_client(GetMotorState, "/motor/state")
        self.bridge_id: int | None = None
        self.bridge_status = "not loaded"
        self.bridge_text = ""
        self.bridge_pending = False
        self.last_move: dict | None = None

        # "saved": the running configuration is on disk and comes back after a restart.
        # "shipped": it is the image's config_file. "unsaved": it was applied but couldn't
        # be saved, so it lasts until the app restarts (storage_error says why).
        self.config_source = "shipped"
        self.storage_error: str | None = None
        loaded_from = self._load_startup_config()
        self.get_logger().info(
            f"Loaded {loaded_from}: URDF {self.config.urdf_name}, arms "
            + ", ".join(a.name for a in self.arms.values())
        )

        # Retry the bridge upload until crab_api is up.
        self.create_timer(1.0, self._bridge_tick)

        for fn in (
            self.model,
            self.state,
            self.solve,
            self.fk,
            self.move,
            self.move_to,
            self.stop,
            self.assume_pose,
            self.read_motors,
            self.inspect_urdf,
            self.configure,
            self.reset_config,
        ):
            zc.command()(fn)
        zc.control(name="dry_run", default=True)(self._dry_run_control)
        zc.control(
            name="speed_deg_s", min=5, max=180, step=5, default=self.config.motion.max_speed_deg_s
        )(self._speed_control)

        threading.Thread(target=self._telemetry_loop, name="arm-ik-telemetry", daemon=True).start()

    # Controls ---------------------------------------------------------------------------

    def _dry_run_control(self, value: bool):
        """When on, moves are planned and shown but no motor is commanded."""
        if bool(value) != self.dry_run:
            self.runner.stop()
        with self.lock:
            if bool(value) != self.dry_run:
                # Poses from dry runs never reached the motors (and the arm may have been
                # moved meanwhile), so the real start pose is unknown again.
                self.known = {n: False for n in self.arms}
            self.dry_run = bool(value)
        self.get_logger().info(f"dry_run = {value}")

    def _speed_control(self, value: float):
        """Fastest joint speed while moving, degrees per second."""
        with self.lock:
            self.speed = float(value)

    # Commands ---------------------------------------------------------------------------

    def model(self):
        """The robot model for drawing it: every joint in the URDF, and each arm's chain."""
        with self.lock:
            return {
                "urdf_name": self.config.urdf_name,
                "root": self.urdf.roots()[0] if self.urdf.roots() else None,
                "tree": [
                    {
                        "name": j.name,
                        "type": j.type,
                        "parent": j.parent,
                        "child": j.child,
                        "origin": [
                            round(float(v), 6) for v in j.origin.flatten()
                        ],  # row-major 4x4, metres
                        "axis": [float(v) for v in j.axis],
                    }
                    for j in self.urdf.joints
                ],
                "arms": [a.describe() for a in self.arms.values()],
                "config": config_to_dict(self.config),
                "storage": {"source": self.config_source, "error": self.storage_error},
            }

    def state(self):
        """Where each arm is (as last commanded, and as read from the motors if available)."""
        with self.lock:
            return self._state()

    def solve(
        self,
        arm: str,
        x: float,
        y: float,
        z: float,
        mode: str = "none",
        roll: float = 0.0,
        pitch: float = 0.0,
        yaw: float = 0.0,
        direction: list | None = None,
        tool_axis: list | None = None,
        seed: list | None = None,
    ):
        """Joint angles that put the arm's hand at (x, y, z) mm. Moves nothing.

        mode "none": position only. "full": also match roll/pitch/yaw (deg). "axis": point the
        hand's tool_axis (default [0, 0, 1]) along direction. seed: joint angles to start from
        (default: the arm's current pose).
        """
        a = self._arm(arm)
        with self.lock:
            start = seed if seed is not None else self._current_deg(a.name)
        return self._solve(a, (x, y, z), mode, (roll, pitch, yaw), direction, tool_axis, start)

    def fk(self, arm: str, joints: list):
        """Where the hand would be with these joint angles (deg; mm for a prismatic joint)."""
        a = self._arm(arm)
        q = self._joints_from_display(a, joints)
        return _pose(a.chain, q)

    def move(self, arm: str, joints: list, speed_deg_s: float | None = None):
        """Move the arm to these joint angles (deg), smoothly. Returns the plan."""
        a = self._arm(arm)
        q = self._joints_from_display(a, joints)
        lo, hi = a.chain.lower, a.chain.upper
        bad = [
            j.name for j, v, l, h in zip(a.chain.joints, q, lo, hi) if v < l - 1e-6 or v > h + 1e-6
        ]
        if bad:
            raise ValueError(f"outside the joint limits: {', '.join(bad)}")
        return self._start_move(a, q, speed_deg_s)

    def move_to(
        self,
        arm: str,
        x: float,
        y: float,
        z: float,
        mode: str = "none",
        roll: float = 0.0,
        pitch: float = 0.0,
        yaw: float = 0.0,
        direction: list | None = None,
        tool_axis: list | None = None,
        speed_deg_s: float | None = None,
    ):
        """Solve for (x, y, z) mm and move there; fails without moving if it can't be reached."""
        a = self._arm(arm)
        with self.lock:
            start = self._current_deg(a.name)
        result = self._solve(a, (x, y, z), mode, (roll, pitch, yaw), direction, tool_axis, start)
        if result["position_error_mm"] > 5.0:
            raise ValueError(
                f"can't reach that point: the closest the hand gets is "
                f"{result['position_error_mm']:.0f} mm away"
            )
        moved = self._start_move(a, self._joints_from_display(a, result["joints"]), speed_deg_s)
        return {**moved, "solution": result}

    def stop(self):
        """Stop every move. Motors finish the short segment they're on (under half a second)."""
        self.runner.stop()
        return self.state()

    def assume_pose(self, arm: str, joints: list | None = None):
        """Tell the app where the arm is now (deg); without joints, that it's at home (all zero).

        Use this after posing the arm by hand or powering it on, so the next move starts
        smoothly from the right place instead of jumping.
        """
        a = self._arm(arm)
        q = a.chain.home() if joints is None else self._joints_from_display(a, joints)
        with self.lock:
            self.commanded[a.name] = np.array(q)
            self.known[a.name] = True
            return self._state()

    def read_motors(self, arm: str):
        """Ask crab_api for each motor's angle. Fails if crab can't report angles yet."""
        a = self._arm(arm)
        if not self.state_client.service_is_ready():
            raise RuntimeError("crab_api's /motor/state service isn't available")
        with self.lock:
            bridge_id = self.bridge_id
        if bridge_id is None:
            raise RuntimeError(f"the bridge isn't loaded yet ({self.bridge_status})")
        motors = {}
        # One budget for the whole read, not one per joint: several slow joints would
        # otherwise outlast Cortex, which answers for us without naming the joint.
        deadline = time.monotonic() + STATE_TIMEOUT_S
        for m in a.maps:
            if m.motor is None:
                continue
            req = GetMotorState.Request(joint_name=m.motor_joint, bridge_id=bridge_id)
            res = _call(self.state_client, req, max(0.0, deadline - time.monotonic()))
            if res is None:
                raise RuntimeError(f"no answer from /motor/state for {m.motor_joint}")
            if not res.success:
                raise RuntimeError(f"/motor/state for {m.motor_joint}: {res.message or 'failed'}")
            # crab has reported NaN as a successful reading. Taken as the arm's pose it would
            # put NaN in every state reply, which isn't JSON, so no Driver Station could read
            # the state again until a restart.
            if not math.isfinite(res.position):
                raise RuntimeError(
                    f"/motor/state for {m.motor_joint}: the motor reported no angle "
                    f"({res.position})"
                )
            motors[m.motor_joint] = res.position
        q = []
        for j, m, held in zip(a.chain.joints, a.maps, a.chain.lower):
            if m.motor is None:
                q.append(held)
            else:
                deg = (motors[m.motor_joint] - m.offset_deg) * m.sign
                q.append(deg / 1000.0 if j.prismatic else math.radians(deg))
        with self.lock:
            self.measured[a.name] = np.array(q)
            self.measured_at[a.name] = time.time()
            if not self.runner.busy:
                self.commanded[a.name] = np.array(q)
                self.known[a.name] = True
            return self._state()

    def inspect_urdf(self, urdf: str = "", base_link: str = "", tip_link: str = ""):
        """Links and joints of a URDF (default: the loaded one), and the chain base -> tip."""
        if not urdf:
            with self.lock:
                urdf = self.config.urdf_text
        try:
            u = parse_urdf(urdf)
        except URDFError as e:
            raise ValueError(str(e)) from None
        out = {
            "name": u.name,
            "roots": u.roots(),
            "links": list(u.links),
            "joints": [
                {"name": j.name, "type": j.type, "parent": j.parent, "child": j.child}
                for j in u.joints
            ],
        }
        if base_link and tip_link:
            try:
                c = Chain(u, base_link, tip_link)
            except URDFError as e:
                raise ValueError(str(e)) from None
            out["chain"] = [
                {
                    "name": j.name,
                    "type": j.type,
                    "min": _display(j, lo),
                    "max": _display(j, hi),
                }
                for j, lo, hi in zip(c.joints, c.lower, c.upper)
            ]
            out["reach_mm"] = round(c.reach() * 1000, 1)
        return out

    def configure(self, config: dict, urdf: str | None = None, urdf_name: str = "uploaded.urdf"):
        """Replace the arm configuration (and optionally the URDF). Stops any move first.

        config has the same shape as config/arms.toml: {"arms": [...], "motion": {...}}.
        The new configuration is saved with its URDF and used again after a restart. If it
        can't be saved it still applies, until the app restarts; the reply's `storage` says so.
        """
        with self.lock:
            text = urdf if urdf is not None else self.config.urdf_text
            name = urdf_name if urdf is not None else self.config.urdf_name
        try:
            new = config_from_dict(config, text, name)
            build_arms(new)  # validate before stopping anything
        except (ConfigError, URDFError) as e:
            raise ValueError(str(e)) from None
        self.runner.stop()
        self._apply_config(new)
        self._save(new)
        self.get_logger().info(
            f"Configuration replaced ({self.config_source}): URDF {name}, "
            f"arms {', '.join(self.arms)}"
        )
        return self.model()

    def reset_config(self):
        """Forget the saved configuration and run the one shipped with the app again."""
        try:
            shipped = load_config(self.config_file)
            build_arms(shipped)  # validate before removing or stopping anything
        except (ConfigError, URDFError) as e:
            raise ValueError(f"the shipped configuration can't be used: {e}") from None
        if self.state_dir:
            try:
                clear_saved(self.state_dir)
            except OSError as e:
                raise RuntimeError(
                    f"couldn't remove the saved configuration: {e.strerror or e}"
                ) from None
        self.runner.stop()
        self._apply_config(shipped)
        with self.lock:
            self.config_source = "shipped"
            self.storage_error = None
        self.get_logger().info(f"Configuration reset to {self.config_file}")
        return self.model()

    # Internals --------------------------------------------------------------------------

    def _load_startup_config(self) -> str:
        """Apply the saved configuration, or the shipped one. Returns where it came from."""
        if self.state_dir:
            try:
                saved = load_saved(self.state_dir)
                if saved is not None:
                    self._apply_config(saved)
                    self.config_source = "saved"
                    return f"the configuration saved in {self.state_dir}"
            except (ConfigError, URDFError) as e:
                # Don't refuse to start over a bad save: run the shipped one and say why.
                self.storage_error = (
                    f"The saved configuration couldn't be used, so the shipped one is running: {e}"
                )
                self.get_logger().error(self.storage_error)
        self._apply_config(load_config(self.config_file))
        return self.config_file

    def _save(self, config: Config):
        """Keep a configuration for the next start. A failure is reported, not raised."""
        if not self.state_dir:
            source, error = "unsaved", "Saving is turned off (state_dir is empty)."
        else:
            try:
                save_config(config, self.state_dir)
                source, error = "saved", None
            except OSError as e:
                source = "unsaved"
                error = f"Couldn't save to {self.state_dir}: {e.strerror or e}."
                self.get_logger().warn(error)
        with self.lock:
            self.config_source = source
            self.storage_error = error

    def _apply_config(self, config: Config):
        urdf, arms = build_arms(config)
        with self.lock:
            old = getattr(self, "arms", {})
            self.config = config
            self.urdf = urdf
            self.arms = {a.name: a for a in arms}
            # Keep what we know about an arm only if its joints didn't change.
            keep = {
                n
                for n, a in self.arms.items()
                if n in old and [j.name for j in old[n].chain.joints] == a.chain.names
            }
            prev_cmd = getattr(self, "commanded", {})
            prev_known = getattr(self, "known", {})
            self.commanded = {
                n: prev_cmd[n] if n in keep else a.chain.home() for n, a in self.arms.items()
            }
            self.known = {n: prev_known.get(n, False) if n in keep else False for n in self.arms}
            self.measured = {n: None for n in self.arms}
            self.measured_at = {n: None for n in self.arms}
            self.targets = {n: None for n in self.arms}
            text = bridge_toml(arms)
            if text != self.bridge_text:
                self.bridge_text = text
                self.bridge_id = None
                self.bridge_pending = False
                self.bridge_status = "waiting for crab_api"

    def _bridge_tick(self):
        with self.lock:
            if self.bridge_id is not None or self.bridge_pending:
                return
            if not self.bridge_client.service_is_ready():
                self.bridge_status = "waiting for crab_api (/motor/load_bridge)"
                return
            self.bridge_pending = True
            text = self.bridge_text
        future = self.bridge_client.call_async(LoadBridge.Request(bridge=text))

        def done(f):
            res = f.result()
            with self.lock:
                self.bridge_pending = False
                if text != self.bridge_text:
                    return  # the configuration changed meanwhile; the next tick loads the new one
                if res is not None and res.success:
                    self.bridge_id = res.bridge_id
                    self.bridge_status = f"loaded as bridge {res.bridge_id}"
                    self.get_logger().info(f"Bridge {self.bridge_status}")
                else:
                    self.bridge_status = "rejected by crab_api: " + (
                        res.message if res else "no answer"
                    )
                    self.get_logger().error(self.bridge_status)
                    # Don't hammer crab with a bridge it rejects; a new configuration retries.
                    self.bridge_pending = True

        future.add_done_callback(done)

    def _arm(self, name: str) -> Arm:
        with self.lock:
            a = self.arms.get(name)
            if a is None:
                raise ValueError(f"no arm named {name!r}; arms: {', '.join(self.arms)}")
            return a

    def _current_deg(self, arm: str) -> list[float]:
        a = self.arms[arm]
        return a.to_degrees(self.commanded[arm])

    def _joints_from_display(self, a: Arm, values) -> np.ndarray:
        if not isinstance(values, list) or len(values) != len(a.chain.joints):
            raise ValueError(
                f"expected {len(a.chain.joints)} joint values ({', '.join(a.chain.names)})"
            )
        try:
            floats = [float(v) for v in values]
        except (TypeError, ValueError):
            raise ValueError("joint values must be numbers") from None
        if not all(math.isfinite(v) for v in floats):
            raise ValueError("joint values must be finite")
        q = a.from_degrees(floats)
        # Joints without a motor are held where the configuration says.
        held = a.chain.lower >= a.chain.upper
        q[held] = a.chain.lower[held]
        return q

    def _solve(self, a: Arm, xyz, mode, rpy, direction, tool_axis, start_deg):
        if mode not in ORIENTATION_MODES:
            raise ValueError(f"mode must be one of {', '.join(ORIENTATION_MODES)}")
        position = np.asarray([float(v) for v in xyz]) / 1000.0
        orientation = None
        if mode == "full":
            orientation = rpy_to_matrix(*(math.radians(float(v)) for v in rpy))
        elif mode == "axis":
            orientation = direction if direction is not None else [0.0, 0.0, -1.0]
        seed = self._joints_from_display(a, start_deg) if start_deg is not None else None
        t0 = time.perf_counter()
        r = a.chain.solve(
            position,
            orientation,
            mode=mode,
            tool_axis=tool_axis if tool_axis is not None else (0.0, 0.0, 1.0),
            seed=seed,
            seeds=a.seeds,
        )
        ms = (time.perf_counter() - t0) * 1000
        with self.lock:
            self.targets[a.name] = np.array(r.q)
        return {
            "arm": a.name,
            "reachable": bool(r.reachable),
            "joints": [round(v, 3) for v in a.to_degrees(r.q)],
            "position_error_mm": round(r.position_error * 1000, 2),
            "rotation_error_deg": round(r.rotation_error, 2),
            **_pose(a.chain, r.q),
            "solve_ms": round(ms, 1),
            "starts_tried": r.starts_tried,
        }

    def _start_move(self, a: Arm, q_goal: np.ndarray, speed: float | None):
        # Stop the previous move first, so its last step can't land after we read the start.
        self.runner.stop()
        with self.lock:
            speed = (
                float(speed)
                if speed is not None
                else (self.speed or self.config.motion.max_speed_deg_s)
            )
            if not 1 <= speed <= 360:
                raise ValueError("speed_deg_s must be between 1 and 360")
            segment = self.config.motion.segment_seconds
            dry = self.dry_run
            known = self.known[a.name]
            start = a.to_motors(self.commanded[a.name]) if known else {}
            goal = a.to_motors(q_goal)
            bridge_id = self.bridge_id
            if not dry and bridge_id is None:
                raise RuntimeError(f"can't move: the bridge isn't loaded ({self.bridge_status})")
            self.targets[a.name] = np.array(q_goal)
            q_start = np.array(self.commanded[a.name])
        waypoints = plan(start, goal, speed, segment)
        # Joint values for each waypoint, to show the arm moving even in a dry run.
        steps = []
        for wp in waypoints:
            s = _progress(start, goal, wp)
            steps.append(q_start + s * (q_goal - q_start))
        if steps:
            steps[-1] = np.array(q_goal)
        step_iter = iter(steps)

        def send(wp, seconds):
            if dry:
                return
            for joint, deg in wp.items():
                self.move_pub.publish(
                    MotorMove(
                        joint_name=joint,
                        position=float(deg),
                        time=float(seconds),
                        bridge_id=bridge_id,
                    )
                )

        def on_step(wp, last):
            q = next(step_iter, q_goal)
            with self.lock:
                self.commanded[a.name] = np.array(q)

        def on_finish(stopped):
            with self.lock:
                self.known[a.name] = True
                if self.last_move:
                    self.last_move["finished"] = "stopped" if stopped else "done"

        info = {
            "arm": a.name,
            "dry_run": dry,
            "segments": len(waypoints),
            "seconds": round(len(waypoints) * segment, 2),
            "start_known": known,
            "goal": [round(v, 3) for v in a.to_degrees(q_goal)],
            "motors": {k: round(v, 2) for k, v in goal.items()},
            "finished": None,
        }
        if not known:
            info["warning"] = (
                "The arm's starting pose was unknown, so the first segment went "
                "straight to the goal. Use assume_pose after posing the arm to avoid this."
            )
        with self.lock:
            self.last_move = info
        self.runner.start(waypoints, segment, send, on_step, on_finish)
        return dict(info)

    def _state(self):
        arms = {}
        for name, a in self.arms.items():
            cmd = self.commanded[name]
            meas = self.measured[name]
            tgt = self.targets[name]
            arms[name] = {
                "commanded": [round(v, 2) for v in a.to_degrees(cmd)],
                "commanded_known": self.known[name],
                "commanded_tip": _pose(a.chain, cmd),
                "measured": [round(v, 2) for v in a.to_degrees(meas)]
                if meas is not None
                else None,
                "measured_at": self.measured_at[name],
                "target": [round(v, 2) for v in a.to_degrees(tgt)] if tgt is not None else None,
            }
        return {
            "arms": arms,
            "moving": self.runner.busy,
            "dry_run": self.dry_run,
            "bridge": {"id": self.bridge_id, "status": self.bridge_status},
            "last_move": self.last_move,
        }

    def _telemetry_loop(self):
        while True:
            try:
                with self.lock:
                    s = self._state()
                zc.publish("state", s)
            except Exception as e:  # noqa: BLE001 - keep publishing
                self.get_logger().warn(f"telemetry: {e}")
            time.sleep(1.0 / TELEMETRY_HZ)


def _pose(chain: Chain, q) -> dict:
    t = chain.fk(q)
    roll, pitch, yaw = matrix_to_rpy(t[:3, :3])
    return {
        "tip_mm": [round(float(v) * 1000, 2) for v in t[:3, 3]],
        "tip_rpy_deg": [round(math.degrees(v), 2) for v in (roll, pitch, yaw)],
    }


def _display(joint, value: float) -> float:
    value = float(value)
    if not math.isfinite(value):
        return value
    return round(value * 1000.0 if joint.prismatic else math.degrees(value), 3)


def _progress(start: dict, goal: dict, wp: dict) -> float:
    """How far along (0..1) a waypoint is, from any joint that actually moves."""
    for k, g in goal.items():
        if k in start and abs(g - start[k]) > 1e-9:
            return (wp[k] - start[k]) / (g - start[k])
    return 1.0


def _call(client, request, timeout: float):
    """Call a service from a non-executor thread and wait for the answer, or None."""
    done = threading.Event()
    future = client.call_async(request)
    future.add_done_callback(lambda _: done.set())
    if not done.wait(timeout):
        future.cancel()
        return None
    return future.result()


def main(args=None) -> None:
    rclpy.init(args=args)
    try:
        node = ArmIKNode()
    except (ConfigError, URDFError) as e:
        print(f"arm_ik: bad configuration: {e}", flush=True)
        rclpy.try_shutdown()
        raise SystemExit(1) from None
    zc.start()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.runner.stop()
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
