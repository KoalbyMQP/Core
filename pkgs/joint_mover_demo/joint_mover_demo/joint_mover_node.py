import os
from pathlib import Path

import rclpy
import zara_commands as zc
from ament_index_python import get_package_share_directory
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from zaraos_interfaces.msg import MotorMove
from zaraos_interfaces.srv import LoadBridge


class JointMoverNode(Node):
    def __init__(self):
        super().__init__("joint_mover")

        # Load bridge file
        default_bridge = os.path.join(
            get_package_share_directory("joint_mover_demo"), "bridge.toml"
        )
        self.bridge_file = self.declare_parameter("bridge_file", default_bridge).value
        self.bridge_id = self._load_bridge()

        # Publisher to /motor/move
        self.move_pub = self.create_publisher(MotorMove, "/motor/move", 10)

        # Register commands
        zc.command()(self.move_joint)

    def move_joint(self, joint_name: str, position: float):
        """
        Moves a specified joint to a specified position. Returns `{"joint": joint_name, "target": position}`
        """
        msg = MotorMove(
            joint_name=joint_name,
            position=float(position),
            time=0.5,
            bridge_id=self.bridge_id,
        )
        self.move_pub.publish(msg)
        return {"joint": joint_name, "target": position}

    def _load_bridge(self) -> int:
        """Loads bridge.toml"""
        client = self.create_client(LoadBridge, "/motor/load_bridge")

        # Wait for the service to become available
        while not client.wait_for_service(timeout_sec=1.0):
            ...

        # Call /motor/load_bridge service
        request = LoadBridge.Request()
        request.bridge = Path(self.bridge_file).read_text(encoding="utf-8")
        future = client.call_async(request)

        # Spin until response arrives, then destroy client
        rclpy.spin_until_future_complete(self, future)
        self.destroy_client(client)

        # Return bridge_id or 0 on failure
        if future.result() is not None:
            return future.result().bridge_id
        else:
            return 0


def main(args=None) -> None:
    """Run the control test node."""
    rclpy.init(args=args)
    node = JointMoverNode()
    zc.start("http")
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
