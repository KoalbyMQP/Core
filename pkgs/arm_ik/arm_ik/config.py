"""The app's configuration: which URDF, which links make each arm, which motor drives each joint.

The file is TOML (see config/arms.toml). The same structure comes in as JSON from the
Driver Station when someone loads a new URDF there (`configure` command), so both paths go
through `config_from_dict`. A configuration set that way is saved with its URDF
(`save_config`) and read back at the next start (`load_saved`).

Angles in the configuration are degrees and lengths are millimetres, since that's what the
people editing it measure in. The kinematics underneath use radians and metres.
"""

from __future__ import annotations

import dataclasses
import json
import math
import os
import tomllib
from pathlib import Path
from typing import Any

import numpy as np

from .kinematics import Chain, URDF, URDFError, parse_urdf

DEFAULT_BRAND = "HerkuleX"
DEFAULT_MODEL = "0601"


class ConfigError(ValueError):
    """The configuration is invalid. The message says what to fix."""


@dataclasses.dataclass
class JointMap:
    """How one URDF joint maps onto one motor.

    motor degrees = sign * joint degrees + offset_deg
    """

    name: str  # URDF joint name
    motor: (
        int | None
    )  # number printed on the motor; None = no motor, the joint is held at hold_deg
    motor_joint: str  # joint name in the crab bridge (defaults to the URDF name)
    brand: str = DEFAULT_BRAND
    model: str = DEFAULT_MODEL
    sign: float = 1.0
    offset_deg: float = 0.0
    limits_deg: tuple[float, float] | None = None  # overrides the URDF limits
    hold_deg: float = 0.0


@dataclasses.dataclass
class ArmConfig:
    name: str
    base_link: str
    tip_link: str
    tip_offset_mm: tuple[float, float, float] = (0.0, 0.0, 0.0)
    joints: list[JointMap] = dataclasses.field(default_factory=list)
    seeds_deg: list[list[float]] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class Motion:
    segment_seconds: float = 0.3
    max_speed_deg_s: float = 45.0


@dataclasses.dataclass
class Config:
    urdf_name: str
    urdf_text: str
    arms: list[ArmConfig]
    motion: Motion


class Arm:
    """One configured arm: its kinematic chain plus the motor mapping."""

    def __init__(self, config: ArmConfig, urdf: URDF):
        self.config = config
        self.name = config.name
        by_name = {j.name: j for j in config.joints}
        probe = Chain(urdf, config.base_link, config.tip_link)
        unknown = set(by_name) - set(probe.names)
        if unknown:
            raise ConfigError(
                f"arm {config.name!r}: {', '.join(sorted(unknown))} not between "
                f"{config.base_link!r} and {config.tip_link!r} (chain: {', '.join(probe.names)})"
            )

        limits = {}
        self.maps: list[JointMap] = []
        for j in probe.joints:
            m = by_name.get(j.name) or JointMap(j.name, None, j.name)
            self.maps.append(m)
            if m.motor is None:
                hold = _joint_value(j, m.hold_deg)
                limits[j.name] = (hold, hold)
            elif m.limits_deg is not None:
                limits[j.name] = (
                    _joint_value(j, m.limits_deg[0]),
                    _joint_value(j, m.limits_deg[1]),
                )
        try:
            self.chain = Chain(
                urdf,
                config.base_link,
                config.tip_link,
                tip_offset=np.asarray(config.tip_offset_mm) / 1000.0,
                limits=limits,
            )
        except URDFError as e:
            raise ConfigError(f"arm {config.name!r}: {e}") from None
        self.seeds = [self.from_degrees(s) for s in config.seeds_deg if len(s) == len(self.maps)]

    # Conversions between joint values (rad or m) and what people and motors see.

    def to_degrees(self, q) -> list[float]:
        """Joint values for display: degrees, or millimetres for a prismatic joint."""
        return [_display_value(j, v) for j, v in zip(self.chain.joints, q)]

    def from_degrees(self, values) -> np.ndarray:
        return np.array([_joint_value(j, v) for j, v in zip(self.chain.joints, values)])

    def to_motors(self, q) -> dict[str, float]:
        """Motor goals (degrees) for the joints that have a motor, keyed by bridge joint name."""
        out = {}
        for j, m, v in zip(self.chain.joints, self.maps, q):
            if m.motor is not None:
                lo, hi = self.motor_bounds(m, j)
                out[m.motor_joint] = min(hi, max(lo, m.sign * _display_value(j, v) + m.offset_deg))
        return out

    def motor_bounds(self, m: JointMap, j=None) -> tuple[int, int]:
        """The joint's limits in motor degrees, rounded inward to whole degrees (bridge Bounds)."""
        if j is None:
            j = self.chain.joints[[x.name for x in self.maps].index(m.name)]
        k = [x.name for x in self.chain.joints].index(j.name)
        ends = [
            m.sign * _display_value(j, v) + m.offset_deg
            for v in (self.chain.lower[k], self.chain.upper[k])
        ]
        lo, hi = min(ends), max(ends)
        lo = max(lo, -360.0)
        hi = min(hi, 360.0)
        return math.ceil(lo - 1e-9), math.floor(hi + 1e-9)

    def describe(self) -> dict[str, Any]:
        joints = []
        for k, (j, m) in enumerate(zip(self.chain.joints, self.maps)):
            joints.append(
                {
                    "name": j.name,
                    "type": j.type,
                    "unit": "mm" if j.prismatic else "deg",
                    "min": _display_value(j, self.chain.lower[k]),
                    "max": _display_value(j, self.chain.upper[k]),
                    "motor": m.motor,
                    "motor_joint": m.motor_joint,
                    "sign": m.sign,
                    "offset_deg": m.offset_deg,
                }
            )
        return {
            "name": self.name,
            "base_link": self.config.base_link,
            "tip_link": self.config.tip_link,
            "tip_offset_mm": list(self.config.tip_offset_mm),
            "reach_mm": round(self.chain.reach() * 1000, 1),
            "joints": joints,
            "path": [j.name for j in self.chain.path],
        }


def build_arms(config: Config) -> tuple[URDF, list[Arm]]:
    try:
        urdf = parse_urdf(config.urdf_text)
    except URDFError as e:
        raise ConfigError(f"{config.urdf_name}: {e}") from None
    if not config.arms:
        raise ConfigError("no arms configured")
    names = [a.name for a in config.arms]
    if len(set(names)) != len(names):
        raise ConfigError("two arms have the same name")
    try:
        arms = [Arm(a, urdf) for a in config.arms]
    except URDFError as e:
        raise ConfigError(str(e)) from None
    motors = [(m.motor, a.name, m.name) for a in arms for m in a.maps if m.motor is not None]
    seen: dict[int, str] = {}
    for motor, arm, joint in motors:
        if motor in seen:
            raise ConfigError(f"motor {motor} is used twice ({seen[motor]} and {arm}/{joint})")
        seen[motor] = f"{arm}/{joint}"
    bridge_names = [m.motor_joint for a in arms for m in a.maps if m.motor is not None]
    if len(set(bridge_names)) != len(bridge_names):
        raise ConfigError("two motors have the same bridge joint name")
    return urdf, arms


def bridge_toml(arms: list[Arm]) -> str:
    """A crab bridge file for every motor the arms use."""
    lines = ["# Generated by arm_ik from its arm configuration.", "[meta]", 'Version = "0.1"', ""]
    for arm in arms:
        for m in arm.maps:
            if m.motor is None:
                continue
            lo, hi = arm.motor_bounds(m)
            lines += [
                "[[Motor]]",
                f"MotorNum = {int(m.motor)}",
                f"MotorBrand = {_toml_str(m.brand)}",
                f"MotorModel = {_toml_str(m.model)}",
                f"JointName = {_toml_str(m.motor_joint)}",
                f"Bounds = [{lo}, {hi}]",
                "AlignmentAngle = 0",
                "",
            ]
    return "\n".join(lines)


def load_config(path: str | Path) -> Config:
    """Read a TOML configuration file. A relative `urdf` path is relative to the file."""
    path = Path(path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from None
    urdf = data.get("urdf")
    if not isinstance(urdf, str):
        raise ConfigError(f"{path}: 'urdf' (path to the URDF file) is missing")
    urdf_path = (path.parent / urdf).resolve()
    try:
        urdf_text = urdf_path.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"can't read the URDF {urdf_path}: {e.strerror}") from None
    return config_from_dict(data, urdf_text, urdf_path.name)


SAVED_FILE = "config.json"


def save_config(config: Config, directory: str | Path) -> Path:
    """Write a configuration and its URDF to `directory`, for `load_saved` at the next start.

    One file holds both, and it is replaced in one step, so a restart never finds a
    configuration without the URDF it was written for. The directory must exist: creating
    it inside a container would report a save that is lost with the container.
    """
    path = Path(directory) / SAVED_FILE
    saved = {
        "urdf_name": config.urdf_name,
        "urdf": config.urdf_text,
        "config": config_to_dict(config),
    }
    text = json.dumps(saved, indent=1)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return path


def load_saved(directory: str | Path) -> Config | None:
    """The configuration `save_config` wrote to `directory`, or None if there is none."""
    path = Path(directory) / SAVED_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as e:
        raise ConfigError(f"can't read {path}: {e.strerror}") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ConfigError(f"{path}: {e}") from None
    if not isinstance(data, dict) or not isinstance(data.get("urdf"), str):
        raise ConfigError(f"{path}: not a saved arm_ik configuration")
    name = data.get("urdf_name")
    return config_from_dict(
        data.get("config"), data["urdf"], name if isinstance(name, str) and name else "saved.urdf"
    )


def clear_saved(directory: str | Path) -> None:
    """Forget the saved configuration, so the next start uses the shipped one."""
    try:
        (Path(directory) / SAVED_FILE).unlink()
    except FileNotFoundError:
        pass


def config_from_dict(data: dict[str, Any], urdf_text: str, urdf_name: str) -> Config:
    if not isinstance(data, dict):
        raise ConfigError("the configuration must be an object")
    motion_data = _table(data.get("motion", {}), "motion")
    motion = Motion(
        segment_seconds=_number(
            motion_data.get("segment_seconds", 0.3), "motion.segment_seconds", 0.05, 0.49
        ),
        max_speed_deg_s=_number(
            motion_data.get("max_speed_deg_s", 45.0), "motion.max_speed_deg_s", 1.0, 360.0
        ),
    )
    arms_data = data.get("arm", data.get("arms"))
    if not isinstance(arms_data, list) or not arms_data:
        raise ConfigError("at least one [[arm]] is needed")
    arms = []
    for i, a in enumerate(arms_data):
        a = _table(a, f"arm {i + 1}")
        name = _string(a.get("name"), f"arm {i + 1} name")
        where = f"arm {name!r}"
        joints = []
        for k, j in enumerate(a.get("joint", a.get("joints", [])) or []):
            j = _table(j, f"{where} joint {k + 1}")
            jname = _string(j.get("name"), f"{where} joint {k + 1} name")
            motor = j.get("motor")
            if motor is not None:
                if isinstance(motor, bool) or not isinstance(motor, int) or not 0 <= motor <= 253:
                    raise ConfigError(
                        f"{where} joint {jname!r}: motor must be a whole number 0-253"
                    )
            limits = j.get("limits_deg")
            if limits is not None:
                if not isinstance(limits, list) or len(limits) != 2:
                    raise ConfigError(f"{where} joint {jname!r}: limits_deg must be [min, max]")
                limits = (
                    _number(limits[0], f"{jname} limits"),
                    _number(limits[1], f"{jname} limits"),
                )
                if limits[0] > limits[1]:
                    raise ConfigError(f"{where} joint {jname!r}: limits_deg min is above max")
            sign = _number(j.get("sign", 1), f"{jname} sign")
            if sign not in (1, -1):
                raise ConfigError(f"{where} joint {jname!r}: sign must be 1 or -1")
            joints.append(
                JointMap(
                    name=jname,
                    motor=motor,
                    motor_joint=_string(j.get("motor_joint") or jname, f"{jname} motor_joint"),
                    brand=_string(j.get("brand", DEFAULT_BRAND), f"{jname} brand"),
                    model=_string(j.get("model", DEFAULT_MODEL), f"{jname} model"),
                    sign=float(sign),
                    offset_deg=_number(j.get("offset_deg", 0), f"{jname} offset_deg"),
                    limits_deg=limits,
                    hold_deg=_number(j.get("hold_deg", 0), f"{jname} hold_deg"),
                )
            )
        offset = a.get("tip_offset_mm", [0, 0, 0])
        if not isinstance(offset, list) or len(offset) != 3:
            raise ConfigError(f"{where}: tip_offset_mm must be [x, y, z]")
        seeds = a.get("seeds_deg", [])
        if not isinstance(seeds, list) or not all(isinstance(s, list) for s in seeds):
            raise ConfigError(f"{where}: seeds_deg must be a list of poses")
        arms.append(
            ArmConfig(
                name=name,
                base_link=_string(a.get("base_link"), f"{where} base_link"),
                tip_link=_string(a.get("tip_link"), f"{where} tip_link"),
                tip_offset_mm=tuple(_number(v, f"{where} tip_offset_mm") for v in offset),
                joints=joints,
                seeds_deg=[[_number(v, f"{where} seeds_deg") for v in s] for s in seeds],
            )
        )
    return Config(urdf_name=urdf_name, urdf_text=urdf_text, arms=arms, motion=motion)


def config_to_dict(config: Config) -> dict[str, Any]:
    """The inverse of config_from_dict (without the URDF text), for the Driver Station."""
    return {
        "urdf_name": config.urdf_name,
        "motion": dataclasses.asdict(config.motion),
        "arms": [
            {
                "name": a.name,
                "base_link": a.base_link,
                "tip_link": a.tip_link,
                "tip_offset_mm": list(a.tip_offset_mm),
                "seeds_deg": a.seeds_deg,
                "joints": [
                    {
                        "name": m.name,
                        "motor": m.motor,
                        "motor_joint": m.motor_joint,
                        "brand": m.brand,
                        "model": m.model,
                        "sign": m.sign,
                        "offset_deg": m.offset_deg,
                        "limits_deg": list(m.limits_deg) if m.limits_deg else None,
                        "hold_deg": m.hold_deg,
                    }
                    for m in a.joints
                ],
            }
            for a in config.arms
        ],
    }


def _display_value(joint, value: float) -> float:
    return float(value) * 1000.0 if joint.prismatic else math.degrees(float(value))


def _joint_value(joint, value: float) -> float:
    return float(value) / 1000.0 if joint.prismatic else math.radians(float(value))


def _table(v, what):
    if not isinstance(v, dict):
        raise ConfigError(f"{what} must be a table")
    return v


def _string(v, what):
    if not isinstance(v, str) or not v.strip():
        raise ConfigError(f"{what} must be a non-empty string")
    return v.strip()


def _number(v, what, lo=None, hi=None):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ConfigError(f"{what} must be a number")
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise ConfigError(f"{what} must be between {lo} and {hi}")
    return float(v)


def _toml_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
