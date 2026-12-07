#!/usr/bin/env bash
# Single entry point used by wondermeet-booster-bringup.service.
set -eo pipefail

WS="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

source /opt/ros/humble/setup.bash
source /opt/booster/BoosterRos2Interface/install/setup.bash
source "$WS/install/setup.bash"

export RMW_IMPLEMENTATION=rmw_fastrtps_cpp
export FASTRTPS_DEFAULT_PROFILES_FILE=/opt/booster/BoosterRos2/fastdds_profile.xml
export PYTHONUNBUFFERED=1
export WONDERMEET_WS="$WS"
export WONDERMEET_CONFIG_DIR="${WONDERMEET_CONFIG_DIR:-$WS/config}"
# 这台机器验收后决定常开运动权限；单服务即 armed 控制桥。
export K1_CONTROL_ALLOW_MOTION=1

exec ros2 launch wondermeet_booster_bringup bringup.launch.py
