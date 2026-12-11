"""ROS interface to the Urchin motor controller via the Crab API 2."""

import dataclasses
import logging
import math
import os
import threading
from pathlib import Path

import rclpy
from ament_index_python.packages import get_package_share_directory
from crab_api2 import (
    BridgeError,
    Crab,
    Motor,
    NoFreeTicketError,
    Reaction,
    TicketType,
    parse_bridge,
)
from crab_api2.herkulex import HerkulexCommand, JogLedColor, get_angle, move_one
from crab_api2.log import setup_logging
from rclpy.callback_groups import MutuallyExclusiveCallbackGroup
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from zaraos_interfaces.msg import MotorMove
from zaraos_interfaces.srv import GetMotorState, LoadBridge

# HerkuleX.MoveOne takes its play time in firmware ticks rather than
# milliseconds, and rejects anything over 500 ms.
TICK_SECONDS = 0.0112

# The bridge_file parameter is loaded under this id; apps that leave
# bridge_id unset (0) address its joints.
DEFAULT_BRIDGE_ID = 0

# Reaction code for GetAngle requests
GET_ANGLE_OKAY_CODE = 45


class Crab2Node(Node):
    """Forwards /motor/move to Urchin and serves /motor/state and /motor/load_bridge.

    Each loaded bridge gets an id, and its joints are registered with the
    firmware as "<bridge_id>/<joint_name>", so different apps can reuse the
    same joint names.
    """

    def __init__(self):
        super().__init__("crab")
        setup_logging(
            getattr(logging, os.environ.get("CRAB_LOG_LEVEL", "INFO").upper())
        )

        default_bridge = os.path.join(
            get_package_share_directory("crab_api"), "bridge.toml"
        )
        bridge_file = self.declare_parameter("bridge_file", default_bridge).value
        self.angle_timeout = self.declare_parameter("angle_timeout", 0.5).value

        # bridge_id -> the bridge's joint names, without the id prefix
        self.bridges: dict[int, set[str]] = {}
        # Parsed bridge -> its id, so reloading an identical bridge (e.g. when
        # an app restarts) reuses it: the firmware cannot remove bridge entries.
        self.bridge_ids: dict[tuple[Motor, ...], int] = {}
        self.next_bridge_id = DEFAULT_BRIDGE_ID + 1
        self.bridge_lock = threading.Lock()

        self.get_logger().info(f"Loading bridge file {bridge_file}")
        default_text = Path(bridge_file).read_text(encoding="utf-8")
        self.crab = Crab()
        try:
            self.register_bridge(default_text, DEFAULT_BRIDGE_ID)
        except BridgeError as e:
            self.crab.close()
            raise BridgeError(e.message, Path(bridge_file)) from None

        # Separate groups so a slow angle read does not hold up moves.
        self.create_subscription(
            MotorMove,
            "/motor/move",
            self.move_callback,
            10,
            callback_group=MutuallyExclusiveCallbackGroup(),
        )
        self.create_service(
            GetMotorState,
            "/motor/state",
            self.state_callback,
            callback_group=MutuallyExclusiveCallbackGroup(),
        )
        self.create_service(
            LoadBridge,
            "/motor/load_bridge",
            self.load_bridge_callback,
            callback_group=MutuallyExclusiveCallbackGroup(),
        )

    def register_bridge(self, text: str, bridge_id: int | None = None) -> int:
        """Upload a bridge's motors to Urchin and return its bridge id.

        Uses the next free id unless ``bridge_id`` is given. A bridge with the
        same motors as one already loaded returns that bridge's id instead.
        Raises BridgeError if the bridge is invalid or cannot be uploaded.
        """
        motors = parse_bridge(text)
        key = tuple(motors)
        with self.bridge_lock:
            existing = self.bridge_ids.get(key)
            if existing is not None:
                self.get_logger().info(f"Bridge already loaded as bridge {existing}")
                return existing

            if bridge_id is None:
                bridge_id = self.next_bridge_id
            try:
                prefixed = [
                    dataclasses.replace(m, joint=f"{bridge_id}/{m.joint}")
                    for m in motors
                ]
            except ValueError as e:
                raise BridgeError(
                    f'{e} (including the "{bridge_id}/" prefix crab_api adds)'
                ) from None
            self.crab.add_motors(prefixed)

            self.bridges[bridge_id] = {m.joint for m in motors}
            self.bridge_ids[key] = bridge_id
            self.next_bridge_id = max(self.next_bridge_id, bridge_id + 1)

        self.get_logger().info(
            f"Loaded bridge {bridge_id}: {', '.join(m.joint for m in prefixed)}"
        )
        return bridge_id

    def resolve_joint(self, bridge_id: int, joint_name: str) -> str:
        """Return the firmware joint name, or raise ValueError if unknown."""
        joints = self.bridges.get(bridge_id)
        if joints is None:
            known = ", ".join(str(b) for b in sorted(self.bridges))
            raise ValueError(f"Unknown bridge_id {bridge_id}, expected one of: {known}")
        if joint_name not in joints:
            raise ValueError(
                f'Unknown joint "{joint_name}" in bridge {bridge_id}, '
                f"expected one of: {', '.join(sorted(joints))}"
            )
        return f"{bridge_id}/{joint_name}"

    def load_bridge_callback(
        self, request: LoadBridge.Request, response: LoadBridge.Response
    ) -> LoadBridge.Response:
        """Load a bridge file sent as TOML text."""
        self.get_logger().info("Received load_bridge request")
        try:
            response.bridge_id = self.register_bridge(request.bridge)
        except BridgeError as e:
            response.success = False
            response.message = f"Invalid bridge: {e}"
            self.get_logger().error(response.message)
            return response
        response.success = True
        return response

    def move_callback(self, msg: MotorMove) -> None:
        """Send a MoveOne command for the requested joint."""
        self.get_logger().info(
            f"Received move: joint={msg.joint_name} bridge={msg.bridge_id} "
            f"position={msg.position:.2f} deg time={msg.time:.3f} s"
        )

        try:
            joint = self.resolve_joint(msg.bridge_id, msg.joint_name)
        except ValueError as e:
            self.get_logger().error(str(e))
            return

        try:
            command = move_one(
                joint,
                float(msg.position),
                round(msg.time / TICK_SECONDS),
                JogLedColor.LED_BLUE,
            )
        except ValueError as e:
            self.get_logger().error(f"Rejected move: {e}")
            return

        try:
            ticket = self.crab.send(TicketType.ASYNCHRONOUS, [command])
            self.get_logger().info(f"MoveOne for {joint} sent as ticket #{ticket}")
        except NoFreeTicketError:
            self.get_logger().error("Urchin has no free ticket for move")

    def read_angle(self, joint: str) -> float | None:
        """Ask Urchin for a joint's angle in degrees, or None on timeout."""
        command = get_angle(joint)

        done = threading.Event()
        angle = None

        # Callback for GetAngle reaction
        def on_angle(event):
            self.get_logger().info("on_angle callback")
            nonlocal angle
            angle = event.values[0]
            done.set()

        try:
            ticket = self.crab.send(
                TicketType.SEQUENTIAL,
                [command],
                [
                    Reaction(
                        joint,
                        HerkulexCommand.GET_ANGLE,
                        {GET_ANGLE_OKAY_CODE},
                        on_angle,
                    )
                ],
            )
        except NoFreeTicketError:
            self.get_logger().error("Urchin has no free ticket for GetAngle")
            return None

        self.get_logger().info(f"GetAngle sent as ticket #{ticket}. Awaiting reaction")
        try:
            if not done.wait(self.angle_timeout):
                self.get_logger().warn(
                    f"No GetAngle reaction within {self.angle_timeout} s"
                )
                return None
            return angle
        finally:
            self.crab.close_ticket(ticket)

    def state_callback(
        self, request: GetMotorState.Request, response: GetMotorState.Response
    ) -> GetMotorState.Response:
        """Read the requested joint's angle from Urchin."""
        self.get_logger().info(
            f"Received state: joint={request.joint_name} bridge={request.bridge_id}"
        )

        try:
            joint = self.resolve_joint(request.bridge_id, request.joint_name)
        except ValueError as e:
            response.success = False
            response.message = str(e)
            self.get_logger().error(response.message)
            return response

        angle = self.read_angle(joint)
        if angle is None:
            response.success = False
            response.message = f"No angle reported for {joint}"
            self.get_logger().warn(response.message)
            return response
        # Urchin can answer GetAngle with NaN under its okay code. That is no angle
        # either: say so rather than hand callers a NaN position.
        if not math.isfinite(angle):
            response.success = False
            response.message = f"Urchin reported {angle} as the angle of {joint}"
            self.get_logger().warn(response.message)
            return response

        response.success = True
        response.position = angle
        self.get_logger().info(f"Reported state: {joint}={angle:.2f} deg")
        return response

    def destroy_node(self) -> None:
        """Stop the Crab serial thread before tearing down the node."""
        self.crab.close()
        super().destroy_node()


def main(args=None) -> None:
    """Run the crab node."""
    rclpy.init(args=args)
    node = Crab2Node()
    executor = MultiThreadedExecutor()
    executor.add_node(node)
    try:
        executor.spin()
    except KeyboardInterrupt:
        pass
    finally:
        # Let in-flight Crab requests finish before closing the serial
        # reader they are waiting on.
        executor.shutdown()
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
