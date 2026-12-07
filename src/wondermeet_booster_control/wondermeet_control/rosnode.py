"""One lazily-created rclpy node shared by the bridge helpers.

The control bridge is normally pure Python + MQTT; a few features need ROS:
the kick feeder publishes a synthetic ball target, and head control reads the
current head pose before moving.  Creating two nodes in one process with two
``rclpy.init()`` calls raises, so everything goes through :func:`get_node`.
"""

from __future__ import annotations

import threading
import time

_lock = threading.Lock()
_node = None


def get_node():
    """Return the process-wide rclpy node, creating it on first use."""
    global _node
    with _lock:
        if _node is not None:
            return _node
        import rclpy
        from rclpy.node import Node

        if not rclpy.ok():
            rclpy.init(args=None)
        _node = Node("wondermeet_bridge_ros")
        return _node


def spin(seconds: float) -> None:
    """Spin the shared node for ``seconds`` so subscriptions get processed."""
    node = get_node()
    import rclpy

    end = time.time() + max(0.0, float(seconds))
    while time.time() < end:
        rclpy.spin_once(node, timeout_sec=0.02)
