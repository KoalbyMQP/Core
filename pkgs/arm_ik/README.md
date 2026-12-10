# arm_ik: move an arm by saying where the hand should go

A ZaraOS app with a backend and a Driver Station UI. Give it a URDF, name the links that make
each arm and the motor behind each joint, and it will:

- solve inverse kinematics for any serial chain in that URDF (`arm_ik/kinematics.py`, numpy +
  scipy, no robot-specific code),
- show the robot in a 3D view, with the arm as it is and the target pose, and a handle you
  drag to move the hand,
- send the pose to the motors through crab_api, as smooth moves cut into short `MotorMove`
  segments.

**Nothing moves until you turn off dry run** (a switch at the top of the Arm page, the
`dry_run` control). In a dry run, moves are planned and drawn but no motor is commanded.

## Pages

- **Arm**: the 3D view and the controls. Drag the handle (or type X/Y/Z in mm, or move the
  joint sliders), check the target pose and the fit, then **Send**. The current pose is the
  last commanded one, since crab_api's `/motor/state` can't report angles yet; **Read from
  motors** uses it once it can. Tell the app where the arm is before the first real move
  (**Arm is at home**), or the first segment jumps straight to the target.
- **Setup**: load a URDF from your computer, pick each arm's base and tip links, map joints
  to motor numbers (sign, offset, tighter limits), and apply. The configuration and its URDF
  are saved on the robot and used again after a restart, so pointing the app at another robot
  needs no rebuild. **Reset to shipped** forgets it. The page also prints the same
  configuration as TOML, for changing what the app ships with.

## Configuration

At start the app runs, in this order:

1. the configuration last applied from the Setup page (or the `configure` command), saved
   with its URDF as `config.json` in the `state_dir` parameter's directory
   (`/var/lib/arm_ik`);
2. otherwise the shipped one, `config/arms.toml` (installed to `share/arm_ik/config/`, chosen
   with the `config_file` parameter).

`zaraos.json` mounts the robot's `/data/arm_ik` at `/var/lib/arm_ik`, which is what lets a
saved configuration outlive the container. Without that mount (a plain `docker run`, say)
the directory doesn't exist, so applying still works but lasts until the app restarts, and
the Setup page says so. A saved file that can't be read doesn't stop the app: it runs the
shipped configuration and the Setup page shows why. `state_dir:=""` turns saving off.

Every start is a dry run with the arm's pose unknown, whichever configuration is running.

The shipped file's format (the Setup page writes the same structure). Lengths are
millimetres, angles degrees.

```toml
urdf = "../urdf/test_master.urdf"   # relative to this file

[motion]
segment_seconds = 0.3     # each MotorMove covers this long (crab_api rejects > ~0.49 s)
max_speed_deg_s = 45      # the joint with the farthest to go moves this fast

[[arm]]
name = "left"
base_link = "base_link-chest-head"  # positions are in this link's frame
tip_link = "left-wrist-link"
tip_offset_mm = [0, 0, 0]           # tool point relative to the tip link

  [[arm.joint]]
  name = "left-pec-joint"   # URDF joint name
  motor = 7                 # number printed on the motor; omit to hold the joint at hold_deg
  sign = 1                  # motor degrees = sign * joint degrees + offset_deg
  offset_deg = 0
  limits_deg = [-45, 45]    # optional, narrows the URDF's limits
  # motor_joint, brand ("HerkuleX"), model ("0601") and hold_deg are optional too
```

The app builds a crab bridge from this (one `[[Motor]]` per mapped joint, Bounds from the
joint limits) and loads it with `/motor/load_bridge`, so it doesn't touch crab_api's own
bridge.toml.

**The shipped motor numbers are unverified.** They follow the arm order in the Teensy firmware
on Drivers @ `swapping-station-develop` (left 7, 6, 9, 14; right 11, 219, 8, 17), and the URDF
is the 26-27 `test_master` export, whose arm limits are ±1 rad placeholders. Check every
motor's number, direction and zero (in a dry run, then with the arm unloaded) before relying
on it. When the redesigned arm's URDF exists, load it on the Setup page; to ship it as the
default as well, drop it in `urdf/` and update `urdf` and the link and joint names.

`config/arms_v6.toml` is the chess team's 5-joint `master_assembly_v6` model, with placeholder
motor numbers, for trying the IK in a dry run.

## Orientation

"Any" solves for position only. "Roll / pitch / yaw" also asks for a hand orientation. An arm
with fewer than six joints can't take every orientation, so the solver keeps the position
within 5 mm and reports the orientation error it couldn't remove.

## Commands

Through zara_commands (the Driver Station sends them via Cortex). Arm names come from the
configuration; joint lists are in chain order (see `model`).

| Command | Does |
|---|---|
| `model()` | URDF joint tree (for drawing), each arm's joints, limits and motors, the configuration, and `storage`: whether it is `saved`, `shipped` or `unsaved` (with the reason) |
| `state()` | Each arm's commanded / measured / target joints and hand pose, `moving`, `dry_run`, bridge status, last move. Also published as telemetry `state` at 10 Hz |
| `solve(arm, x, y, z, mode="none", roll, pitch, yaw, direction, tool_axis, seed)` | IK only: joint angles, reachable, position and rotation error, hand pose |
| `fk(arm, joints)` | Hand pose for joint angles |
| `move(arm, joints, speed_deg_s?)` | Move to joint angles |
| `move_to(arm, x, y, z, ...)` | Solve and move; refuses if the hand would end up more than 5 mm off |
| `stop()` | Stop after the current segment |
| `assume_pose(arm, joints?)` | Tell the app where the arm is (default: all zero) |
| `read_motors(arm)` | Read angles from `/motor/state` (fails until crab_api implements it) |
| `inspect_urdf(urdf?, base_link?, tip_link?)` | Links and joints of a URDF (default: the loaded one) and the chain between two links |
| `configure(config, urdf?, urdf_name?)` | Replace the configuration (and URDF) and save it for the next start |
| `reset_config()` | Forget the saved configuration and run the shipped one |

Controls: `dry_run` (bool, default on), `speed_deg_s` (5-180).

## Build and run

From the Core repo root:

```bash
docker build --platform linux/arm64 -t arm-ik:dev -f pkgs/arm_ik/Dockerfile .
```

It depends on `crab-api` (with `/motor/load_bridge`, from `feat/crab-api-load-bridge` or
`chore/ros-jazzy-update`).

Tests (no ROS needed, only numpy, scipy and pytest):

```bash
cd pkgs/arm_ik && python3 -m pytest test/test_kinematics.py test/test_config.py test/test_motion.py
```

UI: `cd ui && npm ci && npm run build` (React pages built with Rsbuild + Module Federation,
like `hello-ui`; three.js is bundled with the app and loads in its own chunk).
