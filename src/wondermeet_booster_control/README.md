# wondermeet_booster_control (robot side)

K1 机器人侧控制桥。当前阶段只做 **安全/协议/连通性** 验证：`safe_mode: true` 时，
桥会完成 MQTT 连接、验签、session/sequence/expires 校验、状态读取，但**不会调用任何
会改变机器人状态或速度的 SDK 接口**（ChangeMode / GetUp / Handshake / WaveHand /
Shoot / MoveCommand / Dance 全部被拒绝）。

## 链路

```
平台 / Mock ──MQTT──> wondermeet/robot/K1-002/control
机器人 ──MQTT──> wondermeet/robot/K1-002/control/ack
```

## 信封

与遥测桥一致：外层 `{"payload": "<json string>", "signature": "<hex hmac sha256>"}`，
签名对象是 **payload 原始字符串**，密钥是 `~/.config/wondermeet/booster_bridge_token`。

payload 遵循平台的 `wondermeet.control.v1`：

```json
{
  "schema": "wondermeet.control.v1",
  "brand": "booster",
  "model": "K1",
  "device_number": "K1-002",
  "command": {
    "session_id": "lease-xxx",
    "sequence": 1,
    "action": "move | stop | state | action",
    "issued_at": "2026-12-06T04:00:00+00:00",
    "expires_at": "2026-12-06T04:00:00.800000+00:00",
    "direction": "forward",
    "state": null,
    "action_id": null,
    "speed": "default"
  }
}
```

- `move`: `command.direction` = `forward | backward | left | right | turn_left | turn_right`，
  映射到 config 里的 `limits.vx/vy/vyaw`；只允许在 `kWalking` 执行
- `stop`: 零速；非行走模式 no-op；**安全动作，不受 safe_mode 限制**，也不检查 TTL/sequence
- `state`: `command.state` = `lock | stand | unlock`（`crouch` 平台允许但 K1 未接入）
- `action`: `command.action_id` =
  `get-up | handshake | wave | cancel | lion-prepare | lion-walk | lion-show-1 | lion-show-2`
- 舞狮：`lion-prepare` 从 `kWalking` 进入舞狮准备姿态（body=13）；`lion-walk`
  只能从舞狮准备/行走进入；`lion-show-1/2` 只能从舞狮准备/行走进入，对应
  `LionDanceStart(1/2)`。表演是一次性动作，播完会自己退回普通行走；bridge 的
  watcher 看到 body 从 13 变走后会调 `LionDanceMove(True)` 自动回到舞狮行走。
  `cancel` 与急停会退出舞狮表演（回普通行走），状态切换会先退出舞狮
- TTL：move 0.8 s、state 30 s、stop 5 s、action 10 s；`stop` 过期仍执行
- 同一 session 内 `sequence` 必须递增；新 session 会顶掉旧 session，旧 session 的
  move/state 被拒（`stale_session`），但旧 session 的 stop 仍执行
- 平台 v1 不订阅 ack；本桥仍发 ack 用于自测/诊断

## Ack

```json
{
  "type": "ack",
  "device_number": "K1-002",
  "session_id": "...",
  "sequence": 1,
  "command_type": "move",
  "result": "ok | rejected | error",
  "code": "safe_mode | state_not_allowed | bad_signature | expired | replay | ...",
  "message": "...",
  "robot_state": {"mode": "RobotMode.kDamping", "body": "..."},
  "ts": 1796442500.0
}
```

同样用上面的信封签名，发到 `.../control/ack`，QoS 1。

## 运行

```bash
# 只读自检（连接 SDK、读 GetStatus，不动）
python3 -m wondermeet_control --config config/k1-002.yaml --selftest

# 安全模式跑桥（当前默认）
./run.sh

# 真实执行（必须显式确认；当前不要用）
K1_CONTROL_ALLOW_MOTION=1 python3 -m wondermeet_control --allow-motion
```

## systemd（user）

```bash
systemctl --user status wondermeet-booster-control
systemctl --user restart wondermeet-booster-control
tail -f logs/control.log
```

unit 在 `~/.config/systemd/user/wondermeet-booster-control.service`，`Restart=always`、
`KillMode=control-group`，日志追加到 `logs/control.log`。

## 测试

```bash
python3 -m unittest discover -s tests -v
python3 tests/mock_platform.py --device K1-002   # 需要桥已在运行
```

## 已验证（2026-12-06，K1-002，safe_mode）

- 单测 37 项全过：`tests/test_protocol.py`、`tests/test_robot_safe.py`
- mock 平台 16 项全过：`tests/mock_platform.py`（v1 信封、重放、过期、旧会话、方向/型号校验）
- 实时平台（192.168.1.128:8000）真链路：takeover → move/state/action/stop → release，
  桥全部按预期拒绝（safe_mode / state_not_allowed），stop 执行，release 后平台 session=None；
  前后 `GetStatus` 均为 `kDamping`，机器人未发生任何状态/速度变化
- 两个 user service 均 active：`wondermeet-booster-control`、`wondermeet-booster-bridge`

## 待办

- 平台 v1 目前不订阅 ack；若后续要“平台显示执行结果”，需平台加 ack 订阅并定义 last_result
- 视频推帧（独立进程 `wondermeet_booster_camera`）
- 真机运动验收（当前明确不做）
