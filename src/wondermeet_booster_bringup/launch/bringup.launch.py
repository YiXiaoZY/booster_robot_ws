"""Start the three robot-side bridges from one launch file.

Paths default to the workspace layout but can be overridden with
WONDERMEET_WS / WONDERMEET_CONFIG_DIR. ``on_exit=Shutdown`` makes launch exit
when any bridge dies so systemd can restart the whole group.
"""

import os
import sys
from pathlib import Path

from launch import LaunchDescription
from launch.actions import ExecuteProcess, Shutdown
from launch_ros.actions import Node


def generate_launch_description():
    workspace = Path(os.environ.get("WONDERMEET_WS", "/home/booster/booster_robot_ws"))
    config_dir = Path(os.environ.get("WONDERMEET_CONFIG_DIR", str(workspace / "config")))

    telemetry = Node(
        package="wondermeet_booster_mqtt",
        executable="booster_mqtt_node",
        name="wondermeet_booster_mqtt",
        output="screen",
        parameters=[str(config_dir / "telemetry.yaml")],
        on_exit=Shutdown(),
    )
    control = ExecuteProcess(
        cmd=[
            sys.executable,
            "-m",
            "wondermeet_control",
            "--config",
            str(config_dir / "control.yaml"),
            "--allow-motion",
        ],
        output="screen",
        on_exit=Shutdown(),
    )
    camera = ExecuteProcess(
        cmd=[
            sys.executable,
            "-m",
            "wondermeet_camera",
            "--config",
            str(config_dir / "camera.yaml"),
        ],
        output="screen",
        on_exit=Shutdown(),
    )

    return LaunchDescription([telemetry, control, camera])
