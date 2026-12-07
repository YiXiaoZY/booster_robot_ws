# booster_robot_ws

Booster K1 机器人侧唯一工作空间。四个包：

- `wondermeet_booster_mqtt`：只读遥测 → 签名 MQTT（C++/rclcpp）
- `wondermeet_booster_control`：平台控制通道（Python，带租约/序号/验签/看门狗）
- `wondermeet_booster_camera`：头部相机 NV12 → JPEG → 平台
- `wondermeet_booster_bringup`：一个 launch 同时拉起三个桥

## 构建

```bash
source /opt/ros/humble/setup.bash
source /opt/booster/BoosterRos2Interface/install/setup.bash
cd /home/booster/booster_robot_ws
colcon build --symlink-install
```

## 运行

```bash
/home/booster/booster_robot_ws/run_bringup.sh
```

或交给 systemd：

```bash
systemctl --user enable --now wondermeet-booster-bringup.service
```

## 配置

`config/telemetry.yaml`、`config/control.yaml`、`config/camera.yaml` 是用户维护的
运行配置，不属于任何包；改完重启 bringup 服务即可。控制桥在 `run_bringup.sh`
里带 `K1_CONTROL_ALLOW_MOTION=1`，即默认 armed；切回安全模式请改用
`config/control.yaml` 的 `safe_mode: true` 并去掉 `--allow-motion`。

日志：`logs/bringup.log`。
