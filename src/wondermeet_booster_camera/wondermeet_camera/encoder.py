"""NV12 帧转 JPEG，纯函数，便于单测。"""

from __future__ import annotations

import cv2
import numpy as np


def nv12_to_bgr(data: bytes, width: int, height: int, step: int | None = None) -> np.ndarray:
    """把 ROS sensor_msgs/Image 的 nv12 数据转成 BGR。

    step 是每行字节数；K1 相机当前 step == width，但按 step 处理更稳。
    """
    if width <= 0 or height <= 0:
        raise ValueError("width/height must be positive")
    stride = step or width
    if stride < width:
        raise ValueError("step is smaller than width")
    rows = height * 3 // 2
    expected = stride * rows
    if len(data) < expected:
        raise ValueError(f"nv12 buffer too short: {len(data)} < {expected}")
    buf = np.frombuffer(data, dtype=np.uint8, count=expected).reshape(rows, stride)
    if stride != width:
        buf = np.ascontiguousarray(buf[:, :width])
    return cv2.cvtColor(buf, cv2.COLOR_YUV2BGR_NV12)


def encode_jpeg(bgr: np.ndarray, quality: int = 70) -> bytes:
    ok, encoded = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise RuntimeError("cv2.imencode failed")
    return encoded.tobytes()
