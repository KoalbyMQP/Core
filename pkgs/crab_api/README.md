# crab_api

ROS interface to the Urchin motor controller, built on the
[Crab API](https://github.com/KoalbyMQP/Urchin-Framework/tree/main/Crab_API).

The `/crab` node:

| Name                 | Kind      | Type                                  | Description                                                     |
| -------------------- | --------- | ------------------------------------- | --------------------------------------------------------------- |
| `/motor/load_bridge` | service   | `zaraos_interfaces/srv/LoadBridge`    | Load a bridge file (TOML text) and return its `bridge_id`       |
| `/motor/move`        | subscribe | `zaraos_interfaces/msg/MotorMove`     | Move `joint_name` in `bridge_id` to `position` (deg) over `time` (s) |
| `/motor/state`       | service   | `zaraos_interfaces/srv/GetMotorState` | Return the position (deg) of `joint_name` in `bridge_id`        |

### Bridges

Each app can load its own bridge file with `/motor/load_bridge`, then address
motors by the joint names in that file plus the returned `bridge_id`. Joint
names only need to be unique within one bridge.

- The `bridge_file` parameter is loaded at startup as bridge `0`, so apps that
  leave `bridge_id` unset use it. Loaded bridges get ids `1`, `2`, `3`, ...
- Internally, and in the bridge uploaded to Urchin, joints are named
  `<bridge_id>/<joint_name>` (e.g. `1/Shoulder`). The prefix counts toward
  the 49-byte `JointName` limit.
- Loading a bridge with the same motors as one already loaded (e.g. when an app
  restarts) returns the existing `bridge_id` and uploads nothing.

### Parameters

| Name                   | Default                        | Description                                    |
| ---------------------- | ------------------------------ | ---------------------------------------------- |
| `bridge_file`          | `share/crab_api/bridge.toml`   | Urchin bridge file listing the connected motors |
| `angle_timeout`        | `0.5`                          | Seconds to wait for Urchin to report an angle   |

Urchin is found by scanning USB serial ports. Set `URCHIN_PORT` (e.g.
`socket://localhost:5555`) to connect to the QEMU simulator instead.

### Limitations

- `time` must be at most ~0.49 s; longer moves are rejected by the Crab API.
- The firmware cannot remove bridge entries, so loaded bridges stay until the
  board resets, and it holds at most 253 motors across all bridges.
- The firmware never frees tickets, and every move and every angle read uses
  one, so a long-running node will eventually get
  "no free ticket" errors.

## Running locally

From the root of the `Core` repo, inside `nix develop`:

```sh
colcon build --base-paths pkgs --packages-up-to crab_api
source install/setup.bash
URCHIN_PORT=socket://localhost:5555 ros2 run crab_api crab2_node
```

Then, from another shell:

```sh
# Joints from the built-in bridge (bridge_id 0)
ros2 topic pub --once /motor/move zaraos_interfaces/msg/MotorMove \
    "{joint_name: Shoulder, position: -23.0, time: 0.3}"
ros2 service call /motor/state zaraos_interfaces/srv/GetMotorState \
    "{joint_name: Shoulder}"

# Load another bridge (the TOML is passed as a JSON string to keep its newlines)
ros2 service call /motor/load_bridge zaraos_interfaces/srv/LoadBridge \
    "$(python3 -c 'import json,sys; print(json.dumps({"bridge": open(sys.argv[1]).read()}))' my_bridge.toml)"
ros2 topic pub --once /motor/move zaraos_interfaces/msg/MotorMove \
    "{joint_name: Shoulder, bridge_id: 1, position: 10.0, time: 0.3}"
```

## Building container image

Run from the root of the `Core` repo:

```sh
docker buildx build \
    --platform linux/arm64 \
    -f pkgs/crab_api/Dockerfile \
    -t crab-api:dev \
    --load .
```
