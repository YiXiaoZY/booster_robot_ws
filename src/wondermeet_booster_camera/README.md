# Booster K1 前视相机推帧桥（wondermeet_booster_camera）

只读组件：订阅 `/boostercamera/head/raw/rgb`（`sensor_msgs/Image`，`nv12`，544×448，
mipi_cam 直发约 30 fps；`head/rgb` 由 StereoNetNode 转出只有约 20 fps），限频转 JPEG
（默认 27 fps、原生 544×448、质量 70），通过 HTTP 推到平台：

```
POST {platform.base_url}/api/v1/robots/{device_number}/camera/frames
X-Bridge-Token: <机器人 bridge token>
X-Device-Number: K1-002
Content-Type: image/jpeg
```

平台侧成功返回 `202`；帧存入内存 `FrameStore`，前端用 `GET .../camera/stream` 看 MJPEG，
`GET .../camera/snapshot` 取单帧。

节点在 ROS 回调里只做限频和交帧，编码与 HTTP POST 都在独立发送线程；发送慢时丢最旧的
待发帧（日志里的 `dropped`），回调不会被网络往返阻塞。

## 运行

生产环境由 `wondermeet_booster_bringup` 的 launch 统一拉起，不要单独跑本包：

```bash
/home/booster/booster_robot_ws/run_bringup.sh
# 或
systemctl --user enable --now wondermeet-booster-bringup.service
```

单独调试（先 source 工作空间 install）：

```bash
source /opt/ros/humble/setup.bash
source /opt/booster/BoosterRos2Interface/install/setup.bash
source /home/booster/booster_robot_ws/install/setup.bash
python3 -m wondermeet_camera --config /home/booster/booster_robot_ws/config/camera.yaml --dry-run
```

## 配置

运行配置在 `/home/booster/booster_robot_ws/config/camera.yaml`（用户维护，不属于包）：

- `device_number`: 平台登记编号（K1-002）
- `platform.base_url`: 平台后端地址
- `camera.topic`: 默认 `/boostercamera/head/raw/rgb`（30 fps 源）
- `camera.fps`: 推帧上限，默认 27（平台侧上限 30，留余量避免 429）
- `camera.width` / `camera.height`: 输出尺寸，默认 544×448（原生，不缩放）
- `camera.jpeg_quality`: 默认 70
- `timeout_seconds`: POST 超时，默认 0.3
- `log_interval_seconds`: 状态日志间隔

token 优先级：环境变量 `WONDERMEET_BOOSTER_BRIDGE_TOKEN` > `token_file`（默认
`~/.config/wondermeet/booster_bridge_token`，权限 600）。token 不写入日志。

## 单测

```bash
cd /home/booster/booster_robot_ws/src/wondermeet_booster_camera
PYTHONPATH=. python3 -m unittest discover -s tests -v
```

不需要 ROS、不需要平台、不打印 token。

## 部署提示

平台先部署带视频接口的后端；若平台返回 404，桥会持续打 `camera frame rejected: HTTP 404`，
不影响控制链路。相机桥与遥测、控制一起由 bringup 服务管理；三者任一退出，launch 会整组
关闭，systemd 再整组拉起。
