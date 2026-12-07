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

SOCCER_AGENT_LIB = (
    "/opt/booster/booster_agent_data/data/agents/extract/com.boosterobotics.soccer"
    "/agent/brain/lib"
)


def _agent_lib_dir() -> str:
    """Lib dir holding libbrain__rosidl_*.so; overridable for other installs."""
    path = os.environ.get("WONDERMEET_SOCCER_AGENT_LIB", SOCCER_AGENT_LIB)
    current = os.environ.get("LD_LIBRARY_PATH", "")
    return f"{path}:{current}" if current else path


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
        # 踢球动作要发布 brain/msg/Kick，类型支持库只在足球 agent 的 lib 目录里；
        # 进程启动前把该目录加进 LD_LIBRARY_PATH，创建 publisher 时才能 dlopen。
        additional_env={"LD_LIBRARY_PATH": _agent_lib_dir()},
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
