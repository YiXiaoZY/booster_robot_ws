"""Open-loop visual kick: feed a ball target to the motion layer.

K1 has no plain "kick" body control -- the SDK's ``Shoot()`` is refused with
RPC 501 because RobocupMode does not register that body control.  What the
robot does have is the visual kick body control (V1 = ``AMPAutoKickBodyControlK1``),
and it only needs a ``brain/msg/Kick`` message on ``/kick_ball``.  The ball does
not have to be visible to the head camera, so the operator can trigger a kick at
any time and steer the ball by aiming the body with the joystick.

``KickFeeder`` publishes that message at 50 Hz for the duration of the kick.
The kick sequence was verified on K1-002: the legs move 0.5-1.9 rad within a
second of ``VisualKick(True, kV1)`` while the robot stays standing.
"""

from __future__ import annotations

import logging
import os
import sys
import time

LOG = logging.getLogger("wondermeet.kick")

# The soccer agent ships the generated brain/msg Python bindings.  They are not
# on the bridge's PYTHONPATH, so we append the agent's dist-packages directory.
AGENT_BRAIN_DIR = (
    "/opt/booster/booster_agent_data/data/agents/extract/com.boosterobotics.soccer/agent/brain"
)
AGENT_DIST_PACKAGES = os.path.join(AGENT_BRAIN_DIR, "local/lib/python3.10/dist-packages")

# Default ball target in the robot frame (metres).  Chosen because a kick from
# a 0.35 m ball position was verified to produce a clean swing on K1.
BALL_X = 0.35
BALL_Y = 0.0
GOAL_X = 1.5
GOAL_Y = 0.0

FEED_HZ = 50.0


class KickFeeder:
    """Publishes a synthetic ball target on ``/kick_ball``.

    Lazy: rclpy and the ``brain`` package are imported on first use so importing
    this module in unit tests (or on a machine without ROS) never fails.
    """

    def __init__(self) -> None:
        self._node = None
        self._publisher = None
        self._message = None

    @property
    def ready(self) -> bool:
        return self._publisher is not None

    def ensure(self) -> None:
        if self._publisher is not None:
            return
        if AGENT_DIST_PACKAGES not in sys.path:
            sys.path.append(AGENT_DIST_PACKAGES)

        import rclpy  # lazy import: only the bridge process needs ROS
        from brain.msg import Kick
        from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy

        if not rclpy.ok():
            rclpy.init(args=None)
        self._node = rclpy.create_node("wondermeet_kick_feeder")
        qos = QoSProfile(
            depth=10,
            reliability=ReliabilityPolicy.RELIABLE,
            durability=DurabilityPolicy.VOLATILE,
            history=HistoryPolicy.KEEP_LAST,
        )
        self._publisher = self._node.create_publisher(Kick, "/kick_ball", qos)
        self._message = Kick
        self._wait_for_subscriber(3.0)
        LOG.info("kick feeder ready (subscribers=%s)", self._publisher.get_subscription_count())

    def _wait_for_subscriber(self, timeout: float) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._publisher.get_subscription_count() > 0:
                return
            time.sleep(0.05)

    def feed(self, seconds: float, power: float = 1.0) -> None:
        self.ensure()
        end = time.time() + max(0.0, float(seconds))
        period = 1.0 / FEED_HZ
        while time.time() < end:
            message = self._message()
            message.header.stamp = self._node.get_clock().now().to_msg()
            message.header.frame_id = "body"
            message.x = BALL_X
            message.y = BALL_Y
            message.dir = 0.0
            message.goal_x = GOAL_X
            message.goal_y = GOAL_Y
            message.robot_theta_to_field = 0.0
            message.power = float(power)
            self._publisher.publish(message)
            time.sleep(period)
