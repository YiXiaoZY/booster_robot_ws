#!/usr/bin/env python3
"""Mock platform: publish wondermeet.control.v1 commands and assert ack semantics.

Usage (bridge must already be running):
    python3 tests/mock_platform.py --device K1-002

The bridge is expected to run with safe_mode=true, so mutating commands must be
rejected by the robot layer while protocol-level errors are rejected earlier.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import paho.mqtt.client as mqtt

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from wondermeet_control.protocol import CONTROL_SCHEMA, wrap  # noqa: E402


def iso(seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def payload(
    action,
    sid,
    seq,
    *,
    device="K1-002",
    direction=None,
    state=None,
    action_id=None,
    expires_in=30.0,
    schema=CONTROL_SCHEMA,
    brand="booster",
    model="K1",
):
    command = {
        "session_id": sid,
        "sequence": seq,
        "action": action,
        "issued_at": iso(0),
        "expires_at": iso(expires_in),
        "speed": "default",
    }
    if action == "move":
        command["direction"] = direction or "forward"
    elif action == "state":
        command["state"] = state or "stand"
    elif action == "action":
        command["action_id"] = action_id or "wave"
    return {
        "schema": schema,
        "brand": brand,
        "model": model,
        "device_number": device,
        "command": command,
    }


class Platform:
    def __init__(self, host, port, device, token):
        self.device = device
        self.token = token
        self.control = f"wondermeet/robot/{device}/control"
        self.ack_topic = f"{self.control}/ack"
        self.q = queue.Queue()
        self.connected = False
        self.subscribed = threading.Event()
        self.client = mqtt.Client(client_id=f"mock-platform-{uuid.uuid4().hex[:6]}", clean_session=True)
        self.client.on_connect = self._on_connect
        self.client.on_subscribe = self._on_subscribe
        self.client.on_message = self._on_message
        self.client.connect(host, port, 30)
        self.client.loop_start()
        deadline = time.time() + 5
        while not self.connected and time.time() < deadline:
            time.sleep(0.05)
        if not self.connected:
            raise RuntimeError("mock platform could not connect to broker")
        if not self.subscribed.wait(2.0):
            raise RuntimeError("mock platform subscribe did not complete")

    def _on_connect(self, client, userdata, flags, rc):
        if rc == 0:
            client.subscribe(self.ack_topic, qos=1)
            self.connected = True

    def _on_subscribe(self, client, userdata, mid, granted_qos):
        self.subscribed.set()

    def _on_message(self, client, userdata, msg):
        try:
            env = json.loads(msg.payload)
            self.q.put(json.loads(env["payload"]))
        except Exception:
            self.q.put({"raw": msg.payload.decode("utf-8", "replace")})

    def send(self, body, tamper=False, timeout=3.0):
        env = json.loads(wrap(body, self.token))
        if tamper:
            env["signature"] = "0" * 64
        self.client.publish(self.control, json.dumps(env), qos=1)
        return self.q.get(timeout=timeout)

    def close(self):
        self.client.loop_stop()
        self.client.disconnect()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="192.168.1.128")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--device", default="K1-002")
    ap.add_argument("--token-file", default=os.path.expanduser("~/.config/wondermeet/booster_bridge_token"))
    args = ap.parse_args()

    with open(args.token_file, encoding="utf-8") as fh:
        token = fh.read().strip()
    platform = Platform(args.host, args.port, args.device, token)
    sid_a = f"selftest-{int(time.time())}-a"
    sid_b = f"selftest-{int(time.time())}-b"
    failures = []

    def check(name, expect_result, expect_code, body, tamper=False):
        try:
            ack = platform.send(body, tamper=tamper)
        except queue.Empty:
            failures.append(f"{name}: no ack")
            print(f"FAIL {name}: no ack")
            return
        ok = ack.get("result") == expect_result and ack.get("code") == expect_code
        if not ok:
            failures.append(f"{name}: {ack.get('result')}/{ack.get('code')} != {expect_result}/{expect_code}")
        print(("PASS " if ok else "FAIL ") + f"{name}: {ack.get('result')}/{ack.get('code')} {ack.get('message', '')}")

    check("move rejected by safe_mode", "rejected", "safe_mode", payload("move", sid_a, 1, direction="forward"))
    check("replay rejected", "rejected", "replay", payload("move", sid_a, 1, direction="forward"))
    check("state lock rejected by safe_mode", "rejected", "safe_mode", payload("state", sid_a, 2, state="lock"))
    check("action get-up rejected by safe_mode", "rejected", "safe_mode", payload("action", sid_a, 3, action_id="get-up"))
    check("unknown action rejected", "rejected", "unknown_action", payload("action", sid_a, 4, action_id="dance-1"))
    check("unsupported state rejected", "rejected", "unknown_state", payload("state", sid_a, 5, state="crouch"))
    check("stop is ok (not walking)", "ok", "ok", payload("stop", sid_a, 6))
    check("expired move rejected", "rejected", "expired", payload("move", sid_a, 7, direction="forward", expires_in=-10))
    check("bad signature rejected", "rejected", "bad_signature", payload("move", sid_a, 8), tamper=True)
    check("device mismatch rejected", "rejected", "device_mismatch", payload("move", sid_a, 9, device="K1-001"))
    check("bad schema rejected", "rejected", "bad_schema", payload("move", sid_a, 10, schema="wondermeet.control.v0"))
    check("new session accepted (then safe_mode)", "rejected", "safe_mode", payload("move", sid_b, 1, direction="forward"))
    check("old session move rejected", "rejected", "stale_session", payload("move", sid_a, 8, direction="forward"))
    check("old session stop still ok", "ok", "ok", payload("stop", sid_a, 99, expires_in=-10))
    check("bad direction rejected", "rejected", "bad_direction", payload("move", sid_b, 2, direction="up"))
    check("bad model rejected", "rejected", "bad_model", payload("move", sid_b, 3, model="G1"))

    platform.close()
    if failures:
        print("\nFAILURES:")
        for item in failures:
            print(" -", item)
        return 1
    print("\nALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
