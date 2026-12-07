"""rclpy 相机节点：订阅 NV12 图像，限频编码后异步推帧。

ROS 回调只做限频和交帧；NV12→BGR、缩放、JPEG 编码、HTTP POST 都在单独的
发送线程里完成。发送线程慢于采集时丢弃最旧的待发送帧，保证回调不阻塞、
画面始终接近最新一帧，也避免 HTTP 往返拖慢 rclpy executor（原实现在回调里
同步 POST，30fps 下会被 15–30ms 的网络往返挤掉帧）。
"""

from __future__ import annotations

import logging
import queue
import threading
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
        topic = camera.get("topic", "/boostercamera/head/raw/rgb")
        self.quality = int(camera.get("jpeg_quality", 70))
        self.target_width = int(camera.get("width", 0) or 0)
        self.target_height = int(camera.get("height", 0) or 0)
        if (self.target_width > 0) != (self.target_height > 0):
            raise ValueError("camera.width and camera.height must be set together")
        self.fps = float(camera.get("fps", 8))
        self.min_interval = 1.0 / self.fps if self.fps > 0 else 0.0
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
        self._credit = 1.0  # 令牌桶：首帧直接放行，额度上限 2 帧
        self._last_log = 0.0
        self._frames = 0
        self._skipped = 0  # 被 fps 上限挡掉的帧
        self._dropped = 0  # 发送线程忙时丢弃的最旧帧
        # 小队列：宁可丢帧也不要越积越旧。4 帧 ≈ 150ms 抖动缓冲，
        # 够吸收 DDS 的突发投递，又不会让画面明显滞后。
        self._queue: queue.Queue[Image] = queue.Queue(maxsize=4)
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._send_loop, name="camera-sender", daemon=True)
        self.create_subscription(Image, topic, self.on_image, 10)
        size = f"{self.target_width}x{self.target_height}" if self.target_width else "native"
        self.get_logger().info(
            f"camera bridge ready: {topic}, dry_run={self.dry_run}, "
            f"fps={self.fps:.1f}, size={size}, async=True"
        )
        self._worker.start()

    # ---------------------------------------------------------------- ROS ---
    def on_image(self, msg: Image) -> None:
        """回调只做限频和交帧；耗时的编码/发送在 _send_loop。

        限频用令牌桶而不是「距上一帧是否够 min_interval」：源帧率（30fps = 33ms）
        与设定上限接近时（27fps = 37ms），简单比较会永久错拍，实际只剩一半帧率。
        累积额度则能稳定在设定值，只按比例丢帧。
        """
        now = time.monotonic()
        if self.min_interval > 0:
            if self._last_send:
                # 额度上限 2 帧：既不会因截断丢掉该攒的零头（上限 1 帧时
                # 源 30fps / 上限 27fps 会退化到一半帧率），又不会积攒出突发。
                self._credit = min(2.0, self._credit + (now - self._last_send) / self.min_interval)
            self._last_send = now
            if self._credit < 1.0:
                self._skipped += 1
                return
            self._credit -= 1.0
        if msg.encoding != "nv12":
            self.get_logger().warning(f"unsupported encoding {msg.encoding!r}, expect nv12")
            return
        try:
            self._queue.put_nowait(msg)
        except queue.Full:
            self._dropped += 1
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(msg)
            except queue.Full:  # 极小概率被其他消费者抢走，放弃这一帧
                self._dropped += 1

    # ------------------------------------------------------------- sender ---
    def _send_loop(self) -> None:
        while not self._stop.is_set():
            try:
                msg = self._queue.get(timeout=0.2)
            except queue.Empty:
                self._log_stats()
                continue
            self._process(msg)

    def _process(self, msg: Image) -> None:
        now = time.monotonic()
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
        if self.bridge is not None and not self.bridge.send(jpeg):
            self._drain_queue()
        self._log_stats(now)
        if self.max_frames and self._frames >= self.max_frames and not self._done:
            self._done = True
            self.get_logger().info(f"reached max_frames={self.max_frames}, stopping")
            self._stop.set()

    def _drain_queue(self) -> None:
        """发送失败（超时 / 429）后丢掉积压帧：宁可画面跳一下，也不要补发突发把平台窗口顶满。"""
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return
            self._dropped += 1

    def _log_stats(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        if now - self._last_log < self.log_interval:
            return
        self._last_log = now
        stats = self.bridge.stats if self.bridge else None
        if stats:
            self.get_logger().info(
                f"frames={self._frames} sent={stats.sent} failed={stats.failed} "
                f"skipped={self._skipped} dropped={self._dropped} "
                f"last={stats.last_status} {(stats.last_latency_ms or 0):.0f}ms"
            )
        else:
            self.get_logger().info(
                f"frames={self._frames} skipped={self._skipped} "
                f"dropped={self._dropped} dry_run"
            )

    # -------------------------------------------------------------- misc ----
    @property
    def done(self) -> bool:
        return self._done

    def destroy_node(self) -> None:
        self._stop.set()
        if self._worker.is_alive():
            self._worker.join(timeout=2.0)
        super().destroy_node()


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
