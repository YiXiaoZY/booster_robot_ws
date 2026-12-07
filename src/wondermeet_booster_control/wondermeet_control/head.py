"""Head pitch/yaw control for K1.

The SDK exposes ``B1LocoClient.RotateHeadWithTime(pitch, yaw, time_ms)``: an
absolute head target that is reached smoothly over the requested time.  The
head pitch joint (``Head_Pitch``) measures -0.297 rad (looking up) to +0.7505
rad (looking down); yaw (``AAHead_Yaw``) is +/-1.03 rad.

``HeadReader`` keeps a subscription on ``/joint_states`` so a command can keep
the current yaw while only changing pitch.
"""

from __future__ import annotations

import logging

LOG = logging.getLogger("wondermeet.head")

# Joint limits from /opt/booster/configs/.config/2025-11-07_111547/robot_config.yaml
HEAD_PITCH_MIN = -0.2967
HEAD_PITCH_MAX = 0.7505

PITCH_JOINT = "Head_Pitch"
YAW_JOINT = "AAHead_Yaw"


class HeadReader:
    """Reads the current head pose from ``/joint_states`` (lazy ROS)."""

    def __init__(self) -> None:
        self._sub = None
        self.pitch = None
        self.yaw = None

    def ensure(self) -> None:
        if self._sub is not None:
            return
        from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy
        from sensor_msgs.msg import JointState

        from .rosnode import get_node

        node = get_node()
        qos = QoSProfile(
            depth=1,
            reliability=ReliabilityPolicy.RELIABLE,
            durability=DurabilityPolicy.VOLATILE,
            history=HistoryPolicy.KEEP_LAST,
        )
        self._sub = node.create_subscription(JointState, "/joint_states", self._on_joint, qos)

    def _on_joint(self, message) -> None:
        for name, position in zip(message.name, message.position):
            if name == PITCH_JOINT:
                self.pitch = float(position)
            elif name == YAW_JOINT:
                self.yaw = float(position)

    def refresh(self, seconds: float = 0.4):
        """Spin briefly and return ``(pitch, yaw)`` (``None`` when unknown)."""
        self.ensure()
        from .rosnode import spin

        spin(seconds)
        return self.pitch, self.yaw
