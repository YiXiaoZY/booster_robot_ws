#!/usr/bin/env bash
# Booster K1 Wi-Fi 自愈：iwlwifi/AX210 固件偶发崩溃后自动把无线网卡重连回来。
# 由 wondermeet-wifi-watchdog.timer 每 30 s 调用一次；也可手动执行。
#
# 可调参数（systemd 单元里用 Environment= 覆盖，或手动 export）：
#   WIFI_IFACE  无线网卡名        默认 wlP1p1s0
#   WIFI_PROFILE NetworkManager 连接名（SSID） 默认 KJG-5G
#   WIFI_GATEWAY 网关            默认 192.168.1.1
#   WIFI_PLATFORM 平台地址       默认 192.168.1.128
#   WIFI_WATCHDOG_LOG 日志路径   默认 <工作空间>/logs/wifi-watchdog.log
set -u

IFACE="${WIFI_IFACE:-wlP1p1s0}"
PROFILE="${WIFI_PROFILE:-KJG-5G}"
GATEWAY="${WIFI_GATEWAY:-192.168.1.1}"
PLATFORM="${WIFI_PLATFORM:-192.168.1.128}"
LOG="${WIFI_WATCHDOG_LOG:-$HOME/booster_robot_ws/logs/wifi-watchdog.log}"

mkdir -p "$(dirname "$LOG")"
log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >>"$LOG"; }

# 1) 没有 IPv4：网卡掉了（固件重启后最常见的状态），直接重连。
if ! ip -4 addr show "$IFACE" 2>/dev/null | grep -q 'inet '; then
    log "no IPv4 on $IFACE; reconnecting to '$PROFILE'"
    nmcli radio wifi on >>"$LOG" 2>&1 || true
    nmcli connection up "$PROFILE" >>"$LOG" 2>&1 \
        || nmcli device connect "$IFACE" >>"$LOG" 2>&1 || true
    exit 0
fi

# 2) 有地址但网关/平台都 ping 不通：链路黑洞（掉线后 NM 仍显示 connected）。
if ping -c1 -W2 -n "$GATEWAY" >/dev/null 2>&1; then
    exit 0
fi
if ping -c1 -W2 -n "$PLATFORM" >/dev/null 2>&1; then
    exit 0
fi
log "unreachable on $IFACE (gateway $GATEWAY / platform $PLATFORM); reconnecting '$PROFILE'"
nmcli device disconnect "$IFACE" >>"$LOG" 2>&1 || true
sleep 1
nmcli connection up "$PROFILE" >>"$LOG" 2>&1 \
    || nmcli device connect "$IFACE" >>"$LOG" 2>&1 || true
