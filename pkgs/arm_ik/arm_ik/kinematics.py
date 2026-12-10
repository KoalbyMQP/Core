"""Kinematics for any serial chain in a URDF: forward kinematics and inverse kinematics.

Nothing here knows about a particular robot. A `Chain` is cut out of a URDF between two
links (for an arm: the chest and the hand), and `Chain.solve` finds joint values that put
the tip at a target, starting from several seeds and keeping the best answer.

Units inside this module are SI: metres and radians (prismatic joints in metres).
Positions and orientations are expressed in the base link's frame.

Only numpy and scipy are needed, so it runs the same on a laptop and on the robot.
"""

from __future__ import annotations

import dataclasses
import math
import xml.etree.ElementTree as ET
from collections.abc import Sequence

import numpy as np
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation

MOVING_TYPES = ("revolute", "continuous", "prismatic")
SUPPORTED_TYPES = MOVING_TYPES + ("fixed",)

# Orientation requests: ignore it, point one tool axis along a direction, or match a full
# rotation. A chain with fewer than six joints usually can't do "full" exactly; the solver
# then gets as close as it can without giving up the position.
ORIENTATION_MODES = ("none", "axis", "full")


class URDFError(ValueError):
    """The URDF can't be read, or doesn't contain the requested chain."""


@dataclasses.dataclass(frozen=True)
class Joint:
    name: str
    type: str
    parent: str
    child: str
    origin: np.ndarray  # 4x4, parent link frame -> joint frame
    axis: np.ndarray  # unit vector in the joint frame
    lower: float  # rad or m; -inf for a continuous joint
    upper: float

    @property
    def moving(self) -> bool:
        return self.type in MOVING_TYPES

    @property
    def prismatic(self) -> bool:
        return self.type == "prismatic"

    def motion(self, q: float) -> np.ndarray:
        """4x4 transform for joint value q (rad or m)."""
        if self.type == "fixed":
            return np.eye(4)
        if self.prismatic:
            t = np.eye(4)
            t[:3, 3] = self.axis * q
            return t
        return _rotation_about(self.axis, q)


@dataclasses.dataclass(frozen=True)
class URDF:
    name: str
    links: tuple[str, ...]
    joints: tuple[Joint, ...]

    def joint_to(self, child: str) -> Joint | None:
        for j in self.joints:
            if j.child == child:
                return j
        return None

    def roots(self) -> list[str]:
        children = {j.child for j in self.joints}
        return [link for link in self.links if link not in children]


@dataclasses.dataclass
class IKResult:
    q: np.ndarray  # one value per moving joint, rad or m
    position_error: float  # m
    rotation_error: float  # deg (0 when the orientation mode is "none")
    reachable: bool  # position within tolerance (and orientation, if asked and achievable)
    starts_tried: int


def parse_urdf(text: str) -> URDF:
    """Read the links and joints of a URDF document. Meshes, inertia and so on are ignored."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise URDFError(f"not valid XML: {e}") from None
    if root.tag != "robot":
        raise URDFError(f"the root element is <{root.tag}>, expected <robot>")

    links = tuple(link.get("name") for link in root.findall("link") if link.get("name"))
    joints = []
    for el in root.findall("joint"):
        name = el.get("name") or "?"
        jtype = el.get("type") or ""
        parent = el.find("parent")
        child = el.find("child")
        if parent is None or child is None:
            raise URDFError(f"joint {name!r} is missing <parent> or <child>")
        origin = el.find("origin")
        xyz = _floats(
            origin.get("xyz") if origin is not None else None, 3, f"joint {name!r} origin xyz"
        )
        rpy = _floats(
            origin.get("rpy") if origin is not None else None, 3, f"joint {name!r} origin rpy"
        )
        axis_el = el.find("axis")
        axis = np.array(
            _floats(
                axis_el.get("xyz") if axis_el is not None else "1 0 0", 3, f"joint {name!r} axis"
            )
        )
        norm = float(np.linalg.norm(axis))
        if jtype in MOVING_TYPES and norm < 1e-9:
            raise URDFError(f"joint {name!r} has a zero axis")
        axis = axis / norm if norm > 1e-9 else axis

        lower, upper = -math.inf, math.inf
        limit = el.find("limit")
        if jtype in ("revolute", "prismatic"):
            if limit is None:
                raise URDFError(f"{jtype} joint {name!r} has no <limit>")
            lower = float(limit.get("lower", "0"))
            upper = float(limit.get("upper", "0"))

        transform = _rpy_matrix(rpy)
        transform[:3, 3] = xyz
        joints.append(
            Joint(
                name, jtype, parent.get("link"), child.get("link"), transform, axis, lower, upper
            )
        )
    return URDF(root.get("name") or "robot", links, tuple(joints))


class Chain:
    """The serial chain of joints from `base_link` to `tip_link` in a URDF.

    `tip_offset` moves the tool point away from the tip link's origin (in the tip link's
    frame), e.g. to the middle of a gripper's pads. `limits` overrides URDF joint limits
    by joint name, as (lower, upper) in rad or m, for URDFs exported with placeholder limits.
    """

    def __init__(
        self,
        urdf: URDF,
        base_link: str,
        tip_link: str,
        tip_offset: Sequence[float] = (0.0, 0.0, 0.0),
        limits: dict[str, tuple[float, float]] | None = None,
    ):
        if base_link not in urdf.links:
            raise URDFError(f"no link named {base_link!r}")
        if tip_link not in urdf.links:
            raise URDFError(f"no link named {tip_link!r}")

        path: list[Joint] = []
        link = tip_link
        seen = set()
        while link != base_link:
            joint = urdf.joint_to(link)
            if joint is None or link in seen:
                raise URDFError(f"{tip_link!r} is not below {base_link!r} in the URDF tree")
            seen.add(link)
            path.append(joint)
            link = joint.parent
        path.reverse()
        if not path:
            raise URDFError("the base and tip are the same link")
        for j in path:
            if j.type not in SUPPORTED_TYPES:
                raise URDFError(f"joint {j.name!r} has unsupported type {j.type!r}")

        limits = limits or {}
        unknown = set(limits) - {j.name for j in path if j.moving}
        if unknown:
            raise URDFError(
                f"limits given for joints not in the chain: {', '.join(sorted(unknown))}"
            )
        self.urdf = urdf
        self.base_link = base_link
        self.tip_link = tip_link
        self.path = path
        self.joints = [j for j in path if j.moving]
        if not self.joints:
            raise URDFError(f"no moving joints between {base_link!r} and {tip_link!r}")
        self.tip_offset = np.asarray(tip_offset, dtype=float)
        lower, upper = [], []
        for j in self.joints:
            lo, hi = limits.get(j.name, (j.lower, j.upper))
            if j.type == "continuous" and j.name not in limits:
                lo, hi = -math.pi, math.pi
            if not lo <= hi:
                raise URDFError(f"joint {j.name!r}: lower limit {lo} is above upper limit {hi}")
            lower.append(lo)
            upper.append(hi)
        self.lower = np.array(lower)
        self.upper = np.array(upper)

    @property
    def names(self) -> list[str]:
        return [j.name for j in self.joints]

    def clip(self, q: Sequence[float]) -> np.ndarray:
        return np.clip(np.asarray(q, dtype=float), self.lower, self.upper)

    def home(self) -> np.ndarray:
        """Zero for every joint, moved inside the limits where zero isn't allowed."""
        return self.clip(np.zeros(len(self.joints)))

    def fk(self, q: Sequence[float]) -> np.ndarray:
        """4x4 pose of the tool point in the base frame."""
        q = np.asarray(q, dtype=float)
        if q.shape != (len(self.joints),):
            raise ValueError(f"expected {len(self.joints)} joint values, got {q.shape}")
        t = np.eye(4)
        k = 0
        for j in self.path:
            t = t @ j.origin
            if j.moving:
                t = t @ j.motion(q[k])
                k += 1
        tool = np.eye(4)
        tool[:3, 3] = self.tip_offset
        return t @ tool

    def joint_positions(self, q: Sequence[float]) -> list[np.ndarray]:
        """Joint origins on the path and the tool point, in the base frame (for drawing)."""
        q = np.asarray(q, dtype=float)
        t = np.eye(4)
        points = [t[:3, 3].copy()]
        k = 0
        for j in self.path:
            t = t @ j.origin
            points.append(t[:3, 3].copy())
            if j.moving:
                t = t @ j.motion(q[k])
                k += 1
        points.append((t @ np.array([*self.tip_offset, 1.0]))[:3])
        return points

    def reach(self) -> float:
        """Upper bound on how far the tool point can get from the first joint, in metres."""
        total = float(np.linalg.norm(self.tip_offset))
        for j in self.path[1:]:
            total += float(np.linalg.norm(j.origin[:3, 3]))
        for j in self.joints:
            if j.prismatic:
                total += max(abs(j.lower), abs(j.upper))
        return total

    def solve(
        self,
        position: Sequence[float],
        orientation=None,
        mode: str = "none",
        tool_axis: Sequence[float] = (0.0, 0.0, 1.0),
        seed: Sequence[float] | None = None,
        seeds: Sequence[Sequence[float]] = (),
        random_starts: int = 12,
        position_tolerance: float = 0.005,
        rotation_tolerance: float = 5.0,
        rotation_weight: float = 0.05,
        motion_weight: float = 0.002,
        rng_seed: int = 0,
    ) -> IKResult:
        """Joint values that put the tool point at `position` (metres, base frame).

        mode "none": position only. "axis": `orientation` is a direction (3-vector) that the
        tool's `tool_axis` should point along. "full": `orientation` is a 3x3 rotation matrix.

        Several starts are tried: `seed` (the arm's current pose, tried first so the answer
        moves the arm as little as possible), `seeds` (known good poses), home, and
        `random_starts` random poses within the limits. Among answers that reach the position,
        the one with the smallest orientation error wins, then the one closest to `seed`.
        If none reaches, the closest one is returned with reachable=False.

        `rotation_weight` trades orientation for position while solving: metres of position
        error worth one radian of orientation error.
        """
        if mode not in ORIENTATION_MODES:
            raise ValueError(
                f"unknown orientation mode {mode!r}, expected one of {ORIENTATION_MODES}"
            )
        target = np.asarray(position, dtype=float)
        if target.shape != (3,) or not np.all(np.isfinite(target)):
            raise ValueError("position must be three finite numbers")
        target_axis = target_rot = None
        tool_axis = _unit(tool_axis, "tool_axis")
        if mode == "axis":
            target_axis = _unit(orientation, "orientation")
        elif mode == "full":
            target_rot = np.asarray(orientation, dtype=float)
            if target_rot.shape != (3, 3):
                raise ValueError("mode 'full' needs a 3x3 rotation matrix")

        n = len(self.joints)
        fixed = self.lower >= self.upper  # joints with no travel stay put
        free = ~fixed
        lo, hi = self.lower[free], self.upper[free]
        reference = self.clip(seed) if seed is not None else None

        def full(x):
            q = self.lower.copy()
            q[free] = x
            return q

        def rotation_error(t) -> float:
            if mode == "axis":
                cos = float(np.clip((t[:3, :3] @ tool_axis) @ target_axis, -1.0, 1.0))
                return math.degrees(math.acos(cos))
            if mode == "full":
                return math.degrees(
                    float(
                        np.linalg.norm(Rotation.from_matrix(target_rot.T @ t[:3, :3]).as_rotvec())
                    )
                )
            return 0.0

        def residual(x, weight):
            t = self.fk(full(x))
            r = [t[:3, 3] - target]
            if weight > 0 and mode == "axis":
                r.append(weight * (t[:3, :3] @ tool_axis - target_axis))
            elif weight > 0 and mode == "full":
                r.append(weight * Rotation.from_matrix(target_rot.T @ t[:3, :3]).as_rotvec())
            return np.concatenate(r)

        rng = np.random.default_rng(rng_seed)
        starts = []
        if reference is not None:
            starts.append(reference)
        starts += [self.clip(s) for s in seeds if len(s) == n]
        starts.append(self.home())
        deterministic = len(starts)
        span_lo = np.where(np.isfinite(self.lower), self.lower, -math.pi)
        span_hi = np.where(np.isfinite(self.upper), self.upper, math.pi)
        starts += [rng.uniform(span_lo, span_hi) for _ in range(random_starts)]

        weights = [rotation_weight] if mode == "none" else [rotation_weight, 0.0]
        best, best_key, closest = None, None, None
        tried = 0
        for start in starts:
            x0 = start[free]
            if not free.any():
                candidates = [x0]
            else:
                # least_squares wants a start strictly inside finite bounds.
                pad = np.minimum(1e-6, (hi - lo) / 4)
                x0 = np.clip(x0, lo + pad, hi - pad)
                candidates = []
                for w in weights:
                    sol = least_squares(
                        residual,
                        x0,
                        args=(w,),
                        bounds=(lo, hi),
                        xtol=1e-10,
                        ftol=1e-10,
                        max_nfev=200 * max(1, len(x0)),
                    )
                    candidates.append(sol.x)
            tried += 1
            for x in candidates:
                q = full(x)
                t = self.fk(q)
                pos_err = float(np.linalg.norm(t[:3, 3] - target))
                rot_err = rotation_error(t)
                motion = 0.0 if reference is None else float(np.linalg.norm(q - reference))
                if closest is None or pos_err < closest.position_error:
                    closest = IKResult(q, pos_err, rot_err, False, 0)
                if pos_err > position_tolerance:
                    continue
                # Orientation errors under the tolerance count as equal, so that among
                # good answers the one that moves the arm least wins.
                key = (max(rot_err, rotation_tolerance), motion_weight * motion + pos_err)
                if best_key is None or key < best_key:
                    best, best_key = IKResult(q, pos_err, rot_err, True, 0), key
            # Stop early once there's a good answer: after the current pose (so small moves
            # stay small and fast), or after the known seeds, before the random starts.
            good = (
                best is not None
                and best.rotation_error <= rotation_tolerance / 5
                and best.position_error <= position_tolerance / 5
            )
            if good and ((reference is not None and tried == 1) or tried >= deterministic):
                break

        result = best or closest
        result.starts_tried = tried
        if result.reachable and mode != "none" and result.rotation_error > rotation_tolerance:
            # Position reached, orientation only approximately: say so.
            result.reachable = False
        return result


def rpy_to_matrix(roll: float, pitch: float, yaw: float) -> np.ndarray:
    """URDF convention: fixed-axis roll about X, then pitch about Y, then yaw about Z."""
    return _rpy_matrix((roll, pitch, yaw))[:3, :3]


def matrix_to_rpy(r: np.ndarray) -> tuple[float, float, float]:
    roll, pitch, yaw = Rotation.from_matrix(r).as_euler("xyz")
    return float(roll), float(pitch), float(yaw)


def _rpy_matrix(rpy) -> np.ndarray:
    t = np.eye(4)
    t[:3, :3] = Rotation.from_euler("xyz", rpy).as_matrix()
    return t


def _rotation_about(axis: np.ndarray, angle: float) -> np.ndarray:
    x, y, z = axis
    c, s = math.cos(angle), math.sin(angle)
    v = 1.0 - c
    t = np.eye(4)
    t[:3, :3] = [
        [c + x * x * v, x * y * v - z * s, x * z * v + y * s],
        [y * x * v + z * s, c + y * y * v, y * z * v - x * s],
        [z * x * v - y * s, z * y * v + x * s, c + z * z * v],
    ]
    return t


def _floats(text: str | None, count: int, what: str) -> list[float]:
    if text is None:
        return [0.0] * count
    try:
        values = [float(v) for v in text.split()]
    except ValueError:
        raise URDFError(f"{what}: {text!r} is not a list of numbers") from None
    if len(values) != count:
        raise URDFError(f"{what}: expected {count} numbers, got {len(values)}")
    return values


def _unit(v, what: str) -> np.ndarray:
    a = np.asarray(v, dtype=float)
    if a.shape != (3,) or not np.all(np.isfinite(a)):
        raise ValueError(f"{what} must be three finite numbers")
    norm = float(np.linalg.norm(a))
    if norm < 1e-9:
        raise ValueError(f"{what} must not be zero")
    return a / norm
