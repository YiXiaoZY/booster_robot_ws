# CLAUDE.md

本仓库是 Booster K1 的整机工作空间，负责把机器人接到 WonderMeet 平台：
只读遥测 + 控制桥 + 相机推流，一个 launch / 一个 systemd 服务拉起。

## 机器与网络

- 机器人：Booster K1（本机为 K1-002，`192.168.1.127`，Ubuntu 22.04 / ROS 2 Humble）。
- 平台：`http://192.168.1.128:8000`；MQTT broker：`192.168.1.128:1883`。
- 另一台 K1-001 在 `192.168.1.126`；不要混用设备号。部署到新的 K1-00X 见
  `DEPLOY_K1-001.md` §12（`deploy/install.sh <编号>` 一键搞定）。
- 机器人控制走 `lo` 上的 DDS：K1 的 `fastdds_profile.xml` 只放行 `127.0.0.1` 和
  `192.168.127.101`，所以 `control.yaml` 里 `sdk.iface` 必须是 `lo`。从
  `wlP1p1s0` 或 `enP8p1s0` 上直接 `ChannelFactory.Init` 会找不到 loco service。

## 包结构

| 包 | 语言 | 作用 |
|---|---|---|
| `wondermeet_booster_mqtt` | C++ | 只读遥测，`/battery_state`、`/robot_states`、`/fall_down`、`/device_gateway` → MQTT |
| `wondermeet_booster_control` | Python | 控制桥：MQTT v1 协议、租约/序号/验签、死手开关、舞狮/踢球/头部 |
| `wondermeet_booster_camera` | Python | 头部相机 NV12 → JPEG → 平台 HTTP |
| `wondermeet_booster_bringup` | launch | 一条 launch 拉起以上三个桥 |

## 构建与运行

```bash
cd /home/booster/booster_robot_ws
source /opt/ros/humble/setup.bash
source /opt/booster/BoosterRos2Interface/install/setup.bash

colcon build --symlink-install
./run_bringup.sh                 # 前台
systemctl --user restart wondermeet-booster-bringup.service
systemctl --user status wondermeet-booster-bringup.service
tail -f logs/bringup.log
```

服务文件：`~/.config/systemd/user/wondermeet-booster-bringup.service`。
`run_bringup.sh` 会导出 `K1_CONTROL_ALLOW_MOTION=1`；安全模式由
`config/control.yaml` 的 `safe_mode` 控制，不再用启动参数临时改。

## 配置

- `config/control.yaml`：设备号、MQTT、topic、token 文件、`sdk.iface`、
  `safe_mode`、速度限幅、租约/看门狗。
- `config/camera.yaml`：相机 topic、分辨率、JPEG 质量、平台地址、token 文件。
- `config/telemetry.yaml`：ROS2 参数、MQTT 地址、发布周期。
- Token 在 `~/.config/wondermeet/`（`booster_bridge_token`、`booster_camera_token`），
  权限 600；**不要写进仓库、日志或提交**。

控制协议是 `wondermeet.control.v1`：

- 控制 topic `wondermeet/robot/<device>/control`，ACK `.../control/ack`。
- 外层 `{"payload": "<json str>", "signature": "<hmac-sha256-hex>"}`。
- 内层 `schema/brand/model/device_number/command`；`command` 含
  `session_id/sequence/action/issued_at/expires_at`。
- TTL：move 0.8s、state 30s、stop 5s、action 10s；`stop` 过期仍执行。
- 同一 session 内 sequence 必须递增；新 session 顶掉旧 session；旧 session 的
  move/state 拒绝，stop 仍执行。
- `stop` 是安全动作，不受 `safe_mode` 限制；其余动作在 `safe_mode` 下拒绝。

## 机器人安全约定

- 没有明确要求时，不要发任何会改变机器人姿态/速度的命令；默认让它保持
  `kDamping` 或 `kWalking` 静止。
- 改代码后先跑单元测试，不要在机器人站立/行走时重启 `booster-daemon`。
- `lock`（Damping）在行走中会摔；`allow_lock_from_walking` 默认 `false`，
  平台侧也不要在 walking 时提供 lock。
- 急停/stop 只做零速；舞狮表演中 `stop` 不调用 `Handshake/WaveHand close`
  （会被 motion 当成 significant action 停止，导致 fallback 退出、手臂放下）。
- 所有动作执行前先 `GetStatus`，按 `mode`/`body` 守门。

## 舞狮模式

- 状态：`lion`（舞狮模式）。平台点“舞狮模式”后，控制桥调 SDK
  `LionDancePrepare(True)`，body 进入 13；网页“舞狮行走”再调
  `LionDanceMove(True)` 到 body 3。
- 能力：`lion-prepare`、`lion-walk`、`lion-show-1`、`lion-show-2`。
- `lion-prepare`：`kWalking` → `LionDancePrepare(True)`，body 13。
- `lion-walk`：`LionDanceMove(True)`，body 3（`kHumanlikeGait`）；keepalive 每
  2.5s 刷新一次，避免 motion 的 6s 固定手臂 task 失效。
- `lion-show-1/2`：`LionDanceStart(1/2)`；表演约 31.3s，播完自行退出。
- **手臂全程不能放下**（手在狮头套里）。表演结束后**绝不能**调
  `LionDancePrepare`：它会先松手再回准备位。正确路径是等表演退出到
  `HumanlikeGait`（body 3），直接 `LionDanceMove(True)`；`bridge.py` 的
  watcher 从 31.3s 起每 0.1s 重试，1.2s 内抓不到 Humanlike 就明确报
  `lion_resume_failed`，不静默退回普通行走。
- 底层配置（不在仓库里）：`/opt/booster/Gait/configs/K1/common_module_options.lua`
  的 **`robot_state_manager`** 段（约第 233 行）`action_fallback_body_control = 3`，
  让表演结束退到 `HumanlikeGaitBodyControl`；`traj_11/traj_12` 的 `end_keep = false`。
  这个键**不能**放在 `command_manager` 段，motion 不读那里的值。
  改这个文件前先备份，改完 `sudo systemctl restart booster-daemon`。
- 注意：`/remote_controller_state` 是遥控器输出（物理手柄经 `remote_controller`
  容器发布），不是输入；往该 topic 发消息不会驱动 motion，不要用它做控制。

## 相机

- 头部相机 topic `/boostercamera/head/raw/rgb`，`sensor_msgs/Image`，
  **NV12 544x448**，源约 20fps，不是 UVC/CompressedImage。
- 相机桥：NV12 → BGR → JPEG（默认 q70）→ `POST /api/v1/robots/K1-002/camera/frames`，
  header `X-Bridge-Token` / `X-Device-Number`；平台 MJPEG 默认 10fps。
  平台请求超时 `platform.timeout_seconds` 默认 **1.0 s**（0.3 在 Wi-Fi 抖动下会 ConnectTimeout）；
  发送线程异步、队列丢旧帧，不会因为平台慢而卡住相机。
- 平台状态/快照/流接口：`GET .../camera`、`.../camera/snapshot`、`.../camera/stream`。
- 机器人 damping 时相机画面可能是黑帧/贴地，属正常。

## 测试

```bash
cd /home/booster/booster_robot_ws
python3 -m pytest src/wondermeet_booster_control/tests -q
# 当前 58 passed
```

测试不依赖真机；`Robot` 用 mock client。不要为了跑测试去连机器人或发动作。

## 已知坑

- `ros2 launch` 子进程死掉时父进程可能返回 0，systemd 必须
  `Restart=always` + `KillMode=control-group`，否则桥挂了服务还显示 active。
- `pgrep -f` 会匹配到自己的 shell；杀进程用 `pgrep -f '[b]ooster_mqtt_node'`
  这类写法。
- 相机桥和遥测桥都依赖 `FASTRTPS_DEFAULT_PROFILES_FILE`；手动跑时先 source
  `run_bringup.sh` 里的环境。
- 平台部署在 `.128`，本仓库只负责机器人侧；平台代码改动需要单独部署。
- 改 `/opt/booster` 下的运动配置属于厂商文件，必须备份并记录改了什么。
- **无线网卡会崩**：K1 的 Intel AX210（`wlP1p1s0`）偶发
  `iwlwifi 0001:01:00.0: Microcode SW error detected`（12-10 前已复现 5 次/三周），
  之后 NetworkManager 显式断开且不会自己重连，桥进程还活着但整机离线。已装 user 级
  `wondermeet-wifi-watchdog.timer`（30 s 一查，`deploy/wifi-watchdog.sh`，见 DEPLOY §6.5）；
  反复出现优先改有线或换网卡模块。
- journald 默认不持久化：`journalctl -b -1` 查不到上次开机，异常重启只能看
  `/var/log/kern.log`、`/var/log/syslog`；按 DEPLOY §6.6 开
  `Storage=persistent` 才能复盘。
- 重启瞬间相机节点偶发一次 OpenCV（libgfortran）段错误，`/var/crash/core.python3.*`，
  `Restart=always` 5 s 内自愈（`NRestarts=1`），属正常，无需处理。

## Git

- 远端：`git@github.com:YiXiaoZY/booster_robot_ws.git`，分支 `main`。
- 提交前跑测试；不要提交 token、日志、`build/`、`install/`、`log/`。
