#!/usr/bin/env bash
# Booster K1-001 一键部署（等价于 DEPLOY_K1-001.md 第 1~6 节）
# 用法: bash deploy/install.sh [设备编号]   默认 K1-001
set -euo pipefail

DEVICE_NUMBER="${1:-K1-001}"
WS="${WS:-/home/booster/booster_robot_ws}"
REPO="${REPO:-https://github.com/YiXiaoZY/booster_robot_ws.git}"
ROS_SETUP=/opt/ros/humble/setup.bash
BOOSTER_SETUP=/opt/booster/BoosterRos2Interface/install/setup.bash
UNIT_NAME=wondermeet-booster-bringup.service
UNIT_DIR="$HOME/.config/systemd/user"

log() { printf '\n==> %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

[ -f "$ROS_SETUP" ] || die "缺少 $ROS_SETUP（确认是 ROS 2 Humble 机器）"
[ -f "$BOOSTER_SETUP" ] || die "缺少 $BOOSTER_SETUP（Booster 厂商接口未安装）"

# 1) 源码
log "工作空间: $WS"
if [ ! -d "$WS/.git" ]; then
  log "克隆 $REPO"
  git clone "$REPO" "$WS"
else
  log "已存在 git 仓库，跳过克隆（如需更新: git -C $WS pull）"
fi
cd "$WS"
mkdir -p logs

# 2) 设备编号
log "设备编号 -> $DEVICE_NUMBER"
sed -i "s/K1-00[0-9]/${DEVICE_NUMBER}/g" \
  config/telemetry.yaml config/control.yaml config/camera.yaml \
  src/wondermeet_booster_mqtt/config/k1.yaml
for f in config/telemetry.yaml config/control.yaml config/camera.yaml; do
  grep -q "$DEVICE_NUMBER" "$f" || die "$f 未写入 $DEVICE_NUMBER"
done

# 3) 依赖
log "检查 Python 依赖"
if ! python3 -c "import paho.mqtt.client" >/dev/null 2>&1; then
  log "安装 paho-mqtt (pip --user)"
  python3 -m pip install --user paho-mqtt
fi

# 4) 构建（先停服务，避免替换正在运行的程序）
if systemctl --user is-active --quiet "$UNIT_NAME" 2>/dev/null; then
  log "停止运行中的 $UNIT_NAME"
  systemctl --user stop "$UNIT_NAME" || true
fi
log "colcon build --symlink-install"
# ROS 的 setup.bash 自身不兼容 set -u，临时放开
set +u
source "$ROS_SETUP"
source "$BOOSTER_SETUP"
set -u
colcon build --symlink-install

# 5) systemd user 服务
log "安装 $UNIT_NAME"
install -d "$UNIT_DIR"
install -m 644 deploy/"$UNIT_NAME" "$UNIT_DIR"/"$UNIT_NAME"
systemctl --user daemon-reload
systemctl --user enable "$UNIT_NAME"
systemctl --user restart "$UNIT_NAME"
loginctl enable-linger "$USER" 2>/dev/null || true

# 6) Wi-Fi 自愈（iwlwifi 固件崩溃后 30s 内自动重连；见 DEPLOY_K1-001.md §6.5）
log "安装 Wi-Fi watchdog（WIFI_PROFILE 默认 KJG-5G，改 SSID 请改 deploy/wondermeet-wifi-watchdog.service）"
install -m 644 deploy/wondermeet-wifi-watchdog.service "$UNIT_DIR"/
install -m 644 deploy/wondermeet-wifi-watchdog.timer "$UNIT_DIR"/
systemctl --user daemon-reload
systemctl --user enable --now wondermeet-wifi-watchdog.timer

# 7) 结果
sleep 8
log "服务状态"
systemctl --user --no-pager status "$UNIT_NAME" | head -12 || true
cat <<EOF

部署完成。验收：
  systemctl --user status $UNIT_NAME
  tail -f $WS/logs/bringup.log
  systemctl --user list-timers wondermeet-wifi-watchdog.timer
  curl -s http://192.168.1.128:8000/api/v1/robots | grep -o '"number":"$DEVICE_NUMBER"[^}]*'

注意：run_bringup.sh 默认 armed（K1_CONTROL_ALLOW_MOTION=1 + safe_mode:false）。
切安全模式见 DEPLOY_K1-001.md 第 9 节。
EOF
