"""平台 HTTP 推帧客户端。"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import requests

log = logging.getLogger(__name__)


@dataclass
class BridgeStats:
    sent: int = 0
    failed: int = 0
    skipped: int = 0
    last_status: int | None = None
    last_latency_ms: float | None = None


class CameraBridge:
    def __init__(self, base_url: str, device_number: str, token: str, timeout: float = 0.4):
        self.url = f"{base_url.rstrip('/')}/api/v1/robots/{device_number}/camera/frames"
        self.device_number = device_number
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            "X-Bridge-Token": token,
            "X-Device-Number": device_number,
            "Content-Type": "image/jpeg",
            # 小帧 + keep-alive 会触发 Nagle/延迟 ACK（实测单帧 60ms），
            # 每帧新连接反而只要 ~16ms；20fps 下连接开销可忽略。
            "Connection": "close",
        })
        self.stats = BridgeStats()

    def send(self, jpeg: bytes) -> bool:
        started = time.monotonic()
        try:
            resp = self.session.post(self.url, data=jpeg, timeout=self.timeout)
            self.stats.last_status = resp.status_code
            self.stats.last_latency_ms = (time.monotonic() - started) * 1000
            if resp.status_code == 202:
                self.stats.sent += 1
                return True
            self.stats.failed += 1
            log.warning("camera frame rejected: HTTP %s %s", resp.status_code, resp.text[:160])
            return False
        except requests.RequestException as exc:
            self.stats.failed += 1
            self.stats.last_latency_ms = (time.monotonic() - started) * 1000
            log.warning("camera frame post failed: %s", exc)
            return False
