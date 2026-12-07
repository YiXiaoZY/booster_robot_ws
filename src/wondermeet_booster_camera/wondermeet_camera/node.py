"""rclpy 相机节点：订阅 NV12 图像并限频推帧。"""

from __future__ import annotations

import logging
import time

import cv2
import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from sensor_msgs.msg import Image

from .bridge import CameraBridge
from .encoder import encode_jpeg, nv12_to_bgr

log = logging.getLogger(__name__)


class CameraNode(Node):
    def __init__(self, config: dict):
        super().__init__("wondermeet_booster_camera")
        camera = config.get("camera", {})
        platform = config.get("platform", {})
        topic = camera.get("topic", "/boostercamera/head/rgb")
        self.quality = int(camera.get("jpeg_quality", 70))
        self.target_width = int(camera.get("width", 0) or 0)
        self.target_height = int(camera.get("height", 0) or 0)
        if (self.target_width > 0) != (self.target_height > 0):
            raise ValueError("camera.width and camera.height must be set together")
        self.min_interval = 1.0 / float(camera.get("fps", 8))
        self.log_interval = float(config.get("log_interval_seconds", 5))
        self.dry_run = bool(config.get("dry_run", False))
        self.save_first = config.get("save_first")
        self.max_frames = int(config.get("max_frames", 0) or 0)
        self._saved = False
        self._done = False
        self.bridge = None
        if not self.dry_run:
            self.bridge = CameraBridge(
                base_url=platform["base_url"],
                device_number=config["device_number"],
                token=str(config["_token"]),
                timeout=float(platform.get("timeout_seconds", 0.4)),
            )
        self._last_send = 0.0
        self._last_log = 0.0
        self._frames = 0
        self._skipped = 0
        self.create_subscription(Image, topic, self.on_image, 10)
        size = f"{self.target_width}x{self.target_height}" if self.target_width else "native"
        self.get_logger().info(
            f"camera bridge ready: {topic}, dry_run={self.dry_run}, "
            f"fps={1/self.min_interval:.1f}, size={size}"
        )

    def on_image(self, msg: Image) -> None:
        now = time.monotonic()
        if now - self._last_send < self.min_interval:
            self._skipped += 1
            return
        self._last_send = now
        if msg.encoding != "nv12":
            self.get_logger().warning(f"unsupported encoding {msg.encoding!r}, expect nv12")
            return
        try:
            bgr = nv12_to_bgr(bytes(msg.data), msg.width, msg.height, msg.step)
            if self.target_width:
                bgr = cv2.resize(
                    bgr, (self.target_width, self.target_height), interpolation=cv2.INTER_AREA
                )
            jpeg = encode_jpeg(bgr, self.quality)
        except Exception as exc:  # noqa: BLE001 - 单帧失败不能拖垮节点
            self.get_logger().warning(f"encode failed: {exc}")
            return
        self._frames += 1
        if self.save_first and not self._saved:
            try:
                with open(self.save_first, "wb") as fh:
                    fh.write(jpeg)
                self._saved = True
                self.get_logger().info(f"saved first frame to {self.save_first}")
            except OSError as exc:
                self.get_logger().warning(f"save first frame failed: {exc}")
        if self.bridge is not None:
            self.bridge.send(jpeg)
        if now - self._last_log >= self.log_interval:
            self._last_log = now
            stats = self.bridge.stats if self.bridge else None
            if stats:
                self.get_logger().info(
                    f"frames={self._frames} sent={stats.sent} failed={stats.failed} "
                    f"skipped={self._skipped} last={stats.last_status} "
                    f"{stats.last_latency_ms:.0f}ms"
                )
            else:
                self.get_logger().info(f"frames={self._frames} skipped={self._skipped} dry_run")
        if self.max_frames and self._frames >= self.max_frames and not self._done:
            self._done = True
            self.get_logger().info(f"reached max_frames={self.max_frames}, stopping")

    @property
    def done(self) -> bool:
        return self._done


def main(config: dict) -> None:
    rclpy.init()
    node = CameraNode(config)
    try:
        while rclpy.ok() and not node.done:
            rclpy.spin_once(node, timeout_sec=0.2)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        if rclpy.ok():
            node.destroy_node()
            rclpy.shutdown()
