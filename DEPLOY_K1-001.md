# Booster K1-001 部署手册（WonderMeet 机器人侧）

本机信息（已核对）：

| 项目 | 值 |
|---|---|
| 机器 | Booster K1，SN 01022026090029，K1 Education，固件 1.7.2.0 |
| 主机 | `booster@192.168.1.126`（WiFi `wlP1p1s0`），Ubuntu 22.04 / ROS 2 Humble / aarch64 |
| 平台编号 | **K1-001**（brand=booster, model=K1，平台已登记，IP 192.168.1.126） |
| 平台后端 | `http://192.168.1.128:8000` |
| MQTT Broker | `192.168.1.128:1883` |
| 共享密钥 | `~/.config/wondermeet/booster_bridge_token`（600） |
| 工作空间 | `/home/booster/booster_robot_ws` |
| 源码 | https://github.com/YiXiaoZY/booster_robot_ws |

> 关键原则：**`device_number` 必须与平台登记的编号完全一致（K1-001）**。
> 仓库默认写的是 K1-002，部署到本机必须改过来，否则平台会一直显示离线。

---

## 0. 前置检查（30 秒）

```bash
ssh booster@192.168.1.126

hostname                                  # robot
ip -4 addr show wlP1p1s0                  # 192.168.1.126
ls /opt/booster/BoosterRos2Interface/install/setup.bash
ls ~/.config/wondermeet/booster_bridge_token   # 共享密钥必须存在
curl -s -o /dev/null -w '%{http_code}\n' http://192.168.1.128:8000/api/v1/health   # 200
```

## 1. 拉取源码

```bash
cd /home/booster
git clone https://github.com/YiXiaoZY/booster_robot_ws.git
cd booster_robot_ws
```

目录结构：`config/`（运行配置，用户维护）+ `src/`（4 个 ROS 包）+ `run_bringup.sh`。

## 2. 改成 K1-001（本机必做）

> 本文档以 K1-001 为例；部署到 K1-003 等同款机器时把下面的数字换成目标编号
> （`deploy/install.sh K1-003` 会自动替换）。每台机器的 `device_number` 必须唯一。

仓库里的示例编号是 K1-002，必须改这 4 个文件（共 5 处）：

```bash
cd /home/booster/booster_robot_ws
sed -i 's/K1-002/K1-001/g' \
  config/telemetry.yaml \
  config/control.yaml \
  config/camera.yaml \
  src/wondermeet_booster_mqtt/config/k1.yaml
```

确认：

```bash
grep -rn "K1-00" config src/wondermeet_booster_mqtt/config
# config/telemetry.yaml:  device_number: K1-001
# config/control.yaml:    device_number: K1-001
#                         control: wondermeet/robot/K1-001/control
#                         ack:     wondermeet/robot/K1-001/control/ack
# config/camera.yaml:     device_number: K1-001
# src/.../k1.yaml:        device_number: K1-001
```

> 其它 README/测试里残留的 K1-002 只是文档和单测默认值，不影响运行。

## 3. 安装依赖

厂商镜像已经自带大部分依赖，只缺 Python MQTT 客户端：

```bash
# 已确认存在（无需再装）：cmake g++ libmosquitto-dev nlohmann-json3-dev
#   libssl-dev python3-opencv python3-numpy python3-requests python3-yaml
# 缺失的是 paho-mqtt，本机没有 sudo 密码，用 pip --user 装：
python3 -m pip install --user paho-mqtt
python3 -c "import paho.mqtt.client; print('paho ok')"
```

如需系统级安装（有 sudo 时更规范）：

```bash
sudo apt install -y python3-paho-mqtt   # 二选一，不要和 pip --user 版本混用
```

> 本机实际装的是 paho-mqtt 2.2.0，代码用的是 VERSION1 回调（paho 2.x 默认兼容），
> 启动时会有一条 DeprecationWarning，属正常，不影响收发。

## 4. 构建

```bash
cd /home/booster/booster_robot_ws
source /opt/ros/humble/setup.bash
source /opt/booster/BoosterRos2Interface/install/setup.bash
colcon build --symlink-install
```

本机实测 4 个包 48 秒完成。要点：

- 必须先 source 厂商接口工作空间，否则 `find_package(booster_interface)` 失败。
- `wondermeet_booster_mqtt/CMakeLists.txt` 已做了规避：厂商 `booster_interface` 的 Python
  目标引用了不存在的 numpy 路径，所以只链接非 `_py` 的 C/C++ 目标。不要改回全量链接。
- 以后改了 `src/` 里的 Python 代码（symlink-install）通常不用重编；改了 C++ 要重新
  `colcon build --symlink-install`。

顺手跑单测（不连机器人，全 mock）：

```bash
cd /home/booster/booster_robot_ws
source /opt/ros/humble/setup.bash
PYTHONPATH=$PWD/src/wondermeet_booster_control:$PYTHONPATH \
  python3 -m pytest -q src/wondermeet_booster_control/tests
# 期望：58 passed
```

注意 `PYTHONPATH` 不能省，否则 pytest 收集会报
`ModuleNotFoundError: No module named 'wondermeet_control'`。

## 5. 分组件自检（上服务前先排雷）

### 5.1 SDK 连通（不动机器人）

```bash
cd /home/booster/booster_robot_ws
source /opt/ros/humble/setup.bash
source /opt/booster/BoosterRos2Interface/install/setup.bash
source install/setup.bash
export RMW_IMPLEMENTATION=rmw_fastrtps_cpp
export FASTRTPS_DEFAULT_PROFILES_FILE=/opt/booster/BoosterRos2/fastdds_profile.xml

python3 -m wondermeet_control --config config/control.yaml --selftest
# 期望：SDK connected (iface=lo)，status 打印 kDamping/kPrepare/kWalking
```

### 5.2 话题在不在

```bash
ros2 topic list | grep -E 'device_gateway|battery_state|robot_states|fall_down|boostercamera'
ros2 topic hz /boostercamera/head/raw/rgb   # 本机实测约 29.5 Hz（mipi_cam 直发，当前使用）
ros2 topic hz /boostercamera/head/rgb       # StereoNetNode 转发，约 20 Hz（旧路径，已不用）
```

### 5.3 相机推帧 dry-run（不连平台）

```bash
python3 -m wondermeet_camera --config config/camera.yaml --dry-run
# 每 5 秒打印 frames=... 说明编码链路 OK，Ctrl-C 退出
```

### 5.4 一键 bringup（前台试跑）

```bash
./run_bringup.sh
```

期望日志（本机实测）：

```
Read-only ... -> 192.168.1.128:1883/wondermeet/robot/K1-001/state
MQTT connected (0)
Telemetry sent: battery=57.x, joint max=41.0, health=fault, faults=1
SDK connected (iface=lo, safe_mode=False)
bridge started: control=wondermeet/robot/K1-001/control ...
camera bridge ready: /boostercamera/head/raw/rgb, dry_run=False, fps=27.0, size=544x448, async=True
frames=100 sent=100 failed=0 skipped=3 last=202 24ms
```

`health=fault, faults=1 (K1_HAS_FALLEN)` 是当时机器人确实躺着（`/fall_down=2`），
站起来后会变 normal，属预期。

## 6. 安装 systemd 开机自启（user 服务）

unit 文件已放在 `/home/booster/booster_robot_ws/deploy/wondermeet-booster-bringup.service`，
安装命令：

```bash
mkdir -p ~/.config/systemd/user
cp /home/booster/booster_robot_ws/deploy/wondermeet-booster-bringup.service \
   ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now wondermeet-booster-bringup.service

# 关键：允许 user 服务在未登录/开机时就启动
loginctl enable-linger booster
loginctl show-user booster | grep Linger     # Linger=yes
```

unit 内容（关键点：`Restart=always`、`KillMode=control-group`、日志追加到 `logs/bringup.log`）：

```ini
[Unit]
Description=WonderMeet Booster K1 bringup (telemetry + control + camera)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/home/booster/booster_robot_ws
ExecStartPre=/bin/sleep 5
ExecStart=/bin/bash /home/booster/booster_robot_ws/run_bringup.sh
Restart=always
RestartSec=5
KillMode=control-group
TimeoutStopSec=15
Environment=PYTHONUNBUFFERED=1
StandardOutput=append:/home/booster/booster_robot_ws/logs/bringup.log
StandardError=append:/home/booster/booster_robot_ws/logs/bringup.log

[Install]
WantedBy=default.target
```

> 本机 gdm3 已配置 booster 自动登录，另外已 enable-linger，两种方式都能保证开机自启。

### 6.5 Wi-Fi 自愈（iwlwifi 崩溃兜底，建议所有 K1 都装）

K1 的 Intel AX210 无线网卡会偶发固件崩溃，`/var/log/kern.log` 里的特征行：

```text
iwlwifi 0001:01:00.0: Microcode SW error detected. Restarting 0x0.
```

崩溃后 NetworkManager 会显式断开 Wi-Fi（audit 记录 `device-disconnect`），
随后那条重连命令是错误参数（`A 'wireless' setting is required if no AP path was given`），
于是**网卡不会自己恢复**。表现就是：`systemctl --user status` 还是 active、
`logs/bringup.log` 却一直刷 `[Errno 101] Network is unreachable`，平台显示离线。
12-10 11:58 的“服务中断”就是这种（桥进程没死，是无线掉了）。

仓库自带 user 级 watchdog（每 30 s：没有 IPv4 或网关/平台都 ping 不通就
`nmcli connection up`）：

```bash
mkdir -p ~/.config/systemd/user
cp /home/booster/booster_robot_ws/deploy/wondermeet-wifi-watchdog.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now wondermeet-wifi-watchdog.timer
```

验证与日志：

```bash
systemctl --user list-timers wondermeet-wifi-watchdog.timer
tail -f /home/booster/booster_robot_ws/logs/wifi-watchdog.log

# 演练：拔掉 Wi-Fi 后 30~60 s 内应自动连回
nmcli device disconnect wlP1p1s0
```

SSID 不是 `KJG-5G` 时，改 `deploy/wondermeet-wifi-watchdog.service` 里的
`Environment=WIFI_PROFILE=...`，重新拷贝并 `systemctl --user daemon-reload`。
watchdog 只是兜底，不能修复反复崩溃的固件；同机已多次复现，有条件优先用有线，
否则考虑换网卡模块。另外把省电关掉可减少抖动：

```bash
sudo nmcli connection modify KJG-5G 802-11-wireless.powersave 2   # 需要 root（polkit），本机实测否则报 Insufficient privileges；改完 sudo nmcli connection up KJG-5G
```

### 6.6 journald 持久化（sudo，建议做一次）

默认 journald 只写内存，`journalctl -b -1` 查不到上一次开机的内核日志，
异常重启后无法复盘（12-10 12:22 的整机复位就没有任何 shutdown 记录可查）。

```bash
sudo mkdir -p /var/log/journal
sudo sed -i 's/^#\?Storage=.*/Storage=persistent/' /etc/systemd/journald.conf
sudo systemctl restart systemd-journald
```

之后可用 `journalctl -k -b -1` 看上一次开机内核日志（含 `iwlwifi`、关机/复位记录）。

## 7. 验收

```bash
systemctl --user status wondermeet-booster-bringup.service
tail -f /home/booster/booster_robot_ws/logs/bringup.log
```

平台侧（在任意能访问 192.168.1.128 的机器上）：

```bash
curl -s http://192.168.1.128:8000/api/v1/robots | python3 - <<'EOF'
import json,sys
for r in json.load(sys.stdin):
    if r['number']=='K1-001':
        print(r['connection_status'], r['battery_percent'], r['operating_state'], r['reported_ip'])
EOF
# 期望：online 57.x 阻尼（mode 0 / body 1） 192.168.1.126
```

相机：平台页面看 K1-001 视频，或

```bash
curl -s -o /tmp/k1.jpg -w '%{http_code} %{size_download}\n' \
  http://192.168.1.128:8000/api/v1/robots/K1-001/camera/snapshot
file /tmp/k1.jpg     # JPEG image data, 544x448
```

MQTT 签名链路（可选，需 paho）：

```bash
python3 - <<'EOF'
import paho.mqtt.client as mqtt, json, time
def on_msg(c,u,m):
    inner=json.loads(m.payload); p=json.loads(inner['payload'])
    print(m.topic, p['device_number'], p['state']['health_status'], inner['signature'][:12])
c=mqtt.Client(client_id='k1-verify'); c.on_message=on_msg
c.connect('192.168.1.128',1883,15); c.subscribe('wondermeet/robot/K1-001/state',1)
c.loop_start(); time.sleep(3); c.loop_stop()
EOF
```

本机已验收通过：平台 online、电量 57.x%、`reported_ip=192.168.1.126`、
`/camera/snapshot` 返回 200、MQTT 1 Hz 签名状态、控制桥 `motion=True`。

## 8. 日常运维

```bash
systemctl --user restart wondermeet-booster-bringup   # 改完 config/*.yaml 后重启
systemctl --user stop wondermeet-booster-bringup
systemctl --user disable --now wondermeet-booster-bringup
journalctl --user -u wondermeet-booster-bringup -f    # 若没写文件日志时看这里
tail -f /home/booster/booster_robot_ws/logs/bringup.log
```

日志会持续增长（相机每 5 秒一行），长期跑建议加 logrotate：

```bash
# 可选：每周清一次
cat > ~/.config/logrotate-k1.conf <<'EOF'
/home/booster/booster_robot_ws/logs/*.log {
  weekly
  rotate 4
  copytruncate
  compress
  missingok
}
EOF
```

## 9. 安全模式 / 运动权限（重要）

`run_bringup.sh` 里写死了 `export K1_CONTROL_ALLOW_MOTION=1`，且 launch 传了
`--allow-motion`，`config/control.yaml` 里 `safe_mode: false` —— **当前是 armed 状态**，
平台接管后发 move/state/action 会真正执行。

要切回“只验证协议、不动机器人”：

```bash
# 方式 A（推荐）：改配置，两处都改，然后重启服务
sed -i 's/^safe_mode: false/safe_mode: true/' /home/booster/booster_robot_ws/config/control.yaml
# 并去掉 --allow-motion（launch 里那行），或把 run_bringup.sh 的
# K1_CONTROL_ALLOW_MOTION 改成 0
systemctl --user restart wondermeet-booster-bringup
```

再切回 armed：`safe_mode: false` + `K1_CONTROL_ALLOW_MOTION=1` + 重启。

运动前还要求机器人处于 `kWalking`（mode 2）；当前若躺着（`/fall_down=2`），
move 会被 `state_not_allowed` 拒绝，需要先在 App/平台执行起身（`get-up`/`stand`/`unlock`）。
`unlock` 现在会直接 `ChangeMode(kWalking)`（3 s 超时），不再要求机器人先处于
kPrepare/kSoccer；`lion` 同样要求先在 kWalking。

### 9.1 控制指令集（当前代码）

| action | 关键参数 | 要求 |
|---|---|---|
| `move` | direction 或 vx/vy/vyaw | 必须 kWalking（mode 2） |
| `state` | lock / stand / unlock / crouch / **soccer** / **lion** | `unlock` 从任意非行走态直接 `ChangeMode(kWalking)`（不再要求 kPrepare/kSoccer，3 s 超时）；`soccer` 需 kWalking；`lion` 需 kWalking，调 `LionDancePrepare(true)` 到 body 13（3 s 超时）；都会等模式真正切换 |
| `action` | get-up / handshake / wave / **kick** / **power-kick** / **lion-prepare** / **lion-walk** / **lion-show-1** / **lion-show-2** / cancel | `kick`、`power-kick` 只在 **kSoccer(4)** 有效，冷却 3 s；舞狮四个动作需 **kWalking(2)**（`lion-prepare` 把 body 切到 13，`lion-walk` 切到 HumanlikeGait body 3），`lion-show-1/2` 约 31.3 s 播完自动接管；`cancel` 在 0/1/2/4 均可 |
| `head` | `pitch`（rad） | -0.2967（抬头）~ +0.7505（低头），越界自动夹住；需非阻尼模式，yaw 保持当前值 |

MQTT 命令信封示例：

```json
{"schema":"wondermeet.control.v1","session_id":"<sid>","seq":1,"action":"head","pitch":0.3}
{"schema":"wondermeet.control.v1","session_id":"<sid>","seq":2,"action":"state","state":"soccer"}
{"schema":"wondermeet.control.v1","session_id":"<sid>","seq":3,"action":"action","action_id":"kick"}
{"schema":"wondermeet.control.v1","session_id":"<sid>","seq":4,"action":"state","state":"lion"}
{"schema":"wondermeet.control.v1","session_id":"<sid>","seq":5,"action":"action","action_id":"lion-walk"}
```

踢球依赖：K1 没有 `Shoot()` 体控（motion 直接 501 拒绝），代码走视觉踢球 V1——
以 50 Hz 往 `/kick_ball` 发合成球目标，再 `VisualKick(true, kV1)` 摆腿；开踢前后共喂
0.4 s + 3.5 s，中间断球会立刻停下。本机已确认足球 agent 的库存在：

```bash
ls /opt/booster/booster_agent_data/data/agents/extract/com.boosterobotics.soccer/agent/brain/lib/libbrain__rosidl_generator_py.so
ros2 topic info /kick_ball     # Type: brain/msg/Kick，Subscription count ≥ 1
```

launch 会自动把该 lib 目录追加进控制进程的 `LD_LIBRARY_PATH`（需要时可设
`WONDERMEET_SOCCER_AGENT_LIB` 覆盖）。

### 9.2 舞狮模式（上游 a9145db 起）

进入方式：平台点「舞狮模式」→ MQTT `state: "lion"` → `LionDancePrepare(true)`，
body 2 → 13（需 kWalking、`safe_mode=false`，等待上限 3 s）。之后四个动作：

| action | 底层调用 | 时长 |
|---|---|---|
| `lion-prepare` | `LionDancePrepare(true)` | body 2 → 13 |
| `lion-walk` | `LionDanceMove(true)`，每 2.5 s 续一次 | → body 3（HumanlikeGait） |
| `lion-show-1` | `LionDanceStart(1)` | 实测约 31.3 s |
| `lion-show-2` | `LionDanceStart(2)` | 实测约 40.0 s（**不是** 31.3 s） |
| `cancel` | `LionDanceMove(false)` | 回普通行走 |

规则（上游写入 bridge，不要绕过）：

- 手在狮头套里**不能放下**；表演结束后**绝不能**再调 `lion-prepare`（它会先松手），
  正确路径是等表演退出到 `HumanlikeGait` 后直接 `lion-walk`/`LionDanceMove(true)`。
- 代码 watcher 按各自的表演时长起算（show-1 31.3 s、show-2 40.0 s），每 0.1 s 重试，
  **2.0 s** 窗口内抓不到 Humanlike 就报 `lion_resume_failed`，不会静默退回普通行走；
  窗口内还可以直接发 `lion-walk`，代码会主动 `resume_lion_walk()` 重挂。
- 舞狮类 action 前**不走** `stop()`（stop 会 `cancel_lion` 松手），只发零速
  `MoveCommand(0,0,0)` 保 phase；`stop` 也只做零速，不调 `Handshake/WaveHand close`
  （否则 motion 会把手臂当 significant action，fallback 退出、手臂放下）。
- 底层依赖厂商配置（不在本仓库）：`/opt/booster/Gait/configs/K1/common_module_options.lua`
  的 **`robot_state_manager`** 段（约第 233 行）`action_fallback_body_control = 3`，
  以及 `traj_11/traj_12` 的 `end_keep = false`。这个键**不能**放 `command_manager`
  段（motion 不读）。改前先备份，改完 `sudo systemctl restart booster-daemon`。
- **不要**往 `/remote_controller_state` 发消息来“注入按键”：该 topic 是遥控器
  **输出**（物理手柄经 `remote_controller` 容器发布），不是输入，发消息不会驱动 motion。
  需要手动兜底只按物理遥控器 `LB+RB+HAT_DOWN`（`SwitchToHumanlikeGaitBodyControl`）。
## 10. 常见问题

| 现象 | 原因 / 处理 |
|---|---|
| `ModuleNotFoundError: No module named 'paho'` | `python3 -m pip install --user paho-mqtt`（本机已装 2.2.0） |
| 平台一直 offline | `device_number` 不是 K1-001，或 token 与平台 `.env` 不一致；看 `telemetry` 是否在发 `wondermeet/robot/K1-001/state` |
| `sdk_unavailable` / `loco service not found` | 厂商 `booster-daemon`、`booster_rpc_bridge` 未就绪；`systemctl status booster-daemon`；等 10 秒重试 |
| 找不到 `/device_gateway` 等话题 | 没设 `FASTRTPS_DEFAULT_PROFILES_FILE=/opt/booster/BoosterRos2/fastdds_profile.xml`（K1 只开放 127.0.0.1 / 192.168.127.101 + SHM） |
| 相机 `HTTP 404` | 平台后端没部署视频接口；不影响遥测/控制 |
| 相机偶发 `ConnectTimeout` | 已默认 1.0 s（`config/camera.yaml` 的 `platform.timeout_seconds`）；仍频繁就再试 1.5 s，或把 `fps` 降到 24 |
| 相机偶发 `HTTP 429 帧率超过 30 fps` | 平台 1 s 窗口上限 30 帧，27 fps 已留余量；偶发几次会自动丢帧，看日志 `failed=` 是否持续增长，频繁出现就把 `config/camera.yaml` 的 `fps` 降到 24 |
| `kick` 报 `kick_unavailable` / `No module named 'brain'` | 足球 agent 没装或路径不同；`ls /opt/booster/booster_agent_data/data/agents/extract/com.boosterobotics.soccer`，路径不同时设 `WONDERMEET_SOCCER_AGENT_LIB=<该目录>/agent/brain/lib` 后重启服务 |
| `kick` 报 `state_not_allowed` | 踢球只在 kSoccer(4)；先 `state=soccer`（需 kWalking），再发 kick |
| `boostercamera/head/raw/rgb` 没有数据 | 该固件未开 mipi_cam 直发时，把 `config/camera.yaml` 的 `topic` 改回 `/boostercamera/head/rgb`、`width/height` 改成 320x264（旧路径 20 fps） |
| 平台突然显示 offline，但本机服务还是 active | 先看 Wi-Fi：`nmcli device status`、`grep -a 'Microcode SW error' /var/log/kern.log`。AX210 固件崩溃后 NetworkManager 不会自动重连，`logs/bringup.log` 会刷 `[Errno 101] Network is unreachable`（桥进程没死）。装 §6.5 的 watchdog，再检查路由器/网线 |
| 重启后服务 `NRestarts=1`、`/var/crash/core.python3.*` | 相机节点启动瞬间 OpenCV（libgfortran）偶发段错误，`Restart=always` 5 s 内自愈，不用处理；连续崩才查 `journalctl --user -u wondermeet-booster-bringup` |
| 想看上一次开机的日志 | journald 默认只存内存（`Storage=auto` 且无 `/var/log/journal`），先按 §6.6 开持久化；没开时只能看 `/var/log/kern.log`、`/var/log/syslog` |
| 服务起不来 | `systemctl --user status` + `journalctl --user -u wondermeet-booster-bringup -n 100` |
| `colcon build` 找不到 booster_interface | 构建前没 source `/opt/booster/BoosterRos2Interface/install/setup.bash` |
| `git fetch/pull` 报 `GnuTLS recv error (-110)` | 机器人到 GitHub 的 TLS 偶发被掐断（此时 curl 正常）；多重试几次，仍不行就下 tar 包覆盖：`curl -L https://codeload.github.com/YiXiaoZY/booster_robot_ws/tar.gz/refs/heads/main \| tar xz -C /tmp` 再对比拷贝 |
| 改完编号平台还是旧数据 | 重启服务，平台侧也要刷新（`POST /api/v1/robots/<id>/refresh` 或页面刷新） |
| 日志太大 | 见第 8 节 logrotate |

## 11. 还原/卸载

```bash
systemctl --user disable --now wondermeet-booster-bringup
rm ~/.config/systemd/user/wondermeet-booster-bringup.service
systemctl --user daemon-reload
# 工作空间可选保留：rm -rf /home/booster/booster_robot_ws
```

## 12. 部署到其他同款 K1（K1-003、K1-004 …）

同一套代码/文档适用于所有 K1（Ubuntu 22.04 + ROS 2 Humble + Booster 接口已装）。
换机器只改三样：**设备编号、平台 token、Wi-Fi SSID**。

1. 新机器按 §1 更新仓库，然后一键脚本传自己的编号：

   ```bash
   bash /home/booster/booster_robot_ws/deploy/install.sh K1-003
   ```

   脚本会把配置里的 `K1-00[0-9]` 全部替换成传入编号，并装好 user 服务 + Wi-Fi watchdog。
2. 平台 token：从平台或现成机器拷 `~/.config/wondermeet/booster_bridge_token` 和
   `booster_camera_token`（权限 600）；**不要提交进仓库**。
3. SSID 不是 `KJG-5G`：改 `deploy/wondermeet-wifi-watchdog.service` 的
   `WIFI_PROFILE`，重新拷到 `~/.config/systemd/user/`，再
   `systemctl --user daemon-reload && systemctl --user restart wondermeet-wifi-watchdog.timer`。
4. 平台侧确认该设备号已建（如 K1-003），再按 §7 验收：online、快照 200、MQTT 200。
5. 多台同时在线时 `device_number` 必须唯一，否则会互相顶 MQTT 连接。

---

## 附：一键脚本（等价于上面 1~6 步）

```bash
bash /home/booster/booster_robot_ws/deploy/install.sh K1-001
```

脚本内容见 `deploy/install.sh`：拉取/校验目录 → 改编号 → 装 paho → 构建 →
安装并启动 user 服务 + Wi-Fi watchdog。想“自己动手部署一遍”的话按上面 1~7 节手动敲即可。
