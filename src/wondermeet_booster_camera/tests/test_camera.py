"""纯离线单测：NV12 编码 + HTTP 推帧（不依赖 ROS/平台）。"""

from __future__ import annotations

import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np

from wondermeet_camera.bridge import CameraBridge
from wondermeet_camera.encoder import encode_jpeg, nv12_to_bgr


def make_nv12(width: int = 544, height: int = 448, stride: int | None = None) -> bytes:
    stride = stride or width
    assert stride >= width
    y = np.tile(np.linspace(16, 235, width, dtype=np.uint8), (height, 1))
    uv = np.full((height // 2, width), 128, dtype=np.uint8)
    rows = []
    for row in y:
        rows.append(bytes(row) + b"\x00" * (stride - width))
    for row in uv:
        rows.append(bytes(row) + b"\x00" * (stride - width))
    return b"".join(rows)


class EncoderTest(unittest.TestCase):
    def test_nv12_to_jpeg(self):
        data = make_nv12()
        bgr = nv12_to_bgr(data, 544, 448)
        self.assertEqual(bgr.shape, (448, 544, 3))
        jpeg = encode_jpeg(bgr, 70)
        self.assertTrue(jpeg.startswith(b"\xff\xd8"))
        decoded = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(decoded.shape, (448, 544, 3))
        self.assertGreater(len(jpeg), 1000)

    def test_step_padding(self):
        data = make_nv12(stride=560)
        bgr = nv12_to_bgr(data, 544, 448, step=560)
        self.assertEqual(bgr.shape, (448, 544, 3))

    def test_short_buffer(self):
        with self.assertRaises(ValueError):
            nv12_to_bgr(b"\x00" * 10, 544, 448)


class _Handler(BaseHTTPRequestHandler):
    record: dict = {}

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        _Handler.record = {
            "path": self.path,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "body": self.rfile.read(length),
        }
        self.send_response(202)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):  # noqa: D102
        pass


class BridgeTest(unittest.TestCase):
    def test_post_frame(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            bridge = CameraBridge(f"http://127.0.0.1:{port}", "K1-002", "x" * 32, timeout=1.0)
            self.assertTrue(bridge.send(b"\xff\xd8testframe"))
            self.assertEqual(bridge.stats.sent, 1)
            self.assertEqual(_Handler.record["path"], "/api/v1/robots/K1-002/camera/frames")
            self.assertEqual(_Handler.record["headers"]["x-device-number"], "K1-002")
            self.assertEqual(_Handler.record["headers"]["x-bridge-token"], "x" * 32)
            self.assertEqual(_Handler.record["body"], b"\xff\xd8testframe")
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
