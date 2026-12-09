import json
import time
import unittest

from wondermeet_control import protocol
from wondermeet_control.config import Config, MqttConfig, Topics

TOKEN = "unit-test-token-" + "x" * 48


def make_cfg() -> Config:
    return Config(
        device_number="K1-002",
        brand="booster",
        model="K1",
        mqtt=MqttConfig(),
        topics=Topics(control="wondermeet/robot/K1-002/control", ack="wondermeet/robot/K1-002/control/ack"),
        token_file="/tmp/none",
    )


def message(action="move", sid="s1", seq=1, expires_in=30.0, schema=protocol.CONTROL_SCHEMA, **extra):
    command = {
        "session_id": sid,
        "sequence": seq,
        "action": action,
        "issued_at": time.time(),
        "expires_at": time.time() + expires_in,
        "speed": "default",
    }
    if action == "move":
        command.setdefault("direction", "forward")
    elif action == "state":
        command.setdefault("state", "stand")
    elif action == "action":
        command.setdefault("action_id", "wave")
    command.update(extra)
    return {
        "schema": schema,
        "brand": "booster",
        "model": "K1",
        "device_number": "K1-002",
        "command": command,
    }


class EnvelopeTest(unittest.TestCase):
    def test_roundtrip(self):
        env = protocol.wrap(message(), TOKEN)
        parsed, raw = protocol.parse_envelope(env, TOKEN)
        self.assertEqual(parsed["command"]["action"], "move")
        self.assertEqual(json.loads(raw)["command"]["direction"], "forward")

    def test_bad_signature(self):
        env = json.loads(protocol.wrap(message(), TOKEN))
        env["signature"] = "0" * 64
        with self.assertRaises(protocol.ProtocolError) as cm:
            protocol.parse_envelope(json.dumps(env), TOKEN)
        self.assertEqual(cm.exception.code, "bad_signature")

    def test_tampered_payload(self):
        env = json.loads(protocol.wrap(message(), TOKEN))
        env["payload"] = env["payload"].replace("forward", "backward")
        with self.assertRaises(protocol.ProtocolError) as cm:
            protocol.parse_envelope(json.dumps(env), TOKEN)
        self.assertEqual(cm.exception.code, "bad_signature")


class ValidateTest(unittest.TestCase):
    def validate(self, body, sessions=None, active=None, retired=None):
        sessions = {} if sessions is None else sessions
        retired = set() if retired is None else retired
        return protocol.validate_command(body, make_cfg(), sessions, active, retired)

    def test_good_move(self):
        cmd, active = self.validate(message())
        self.assertEqual(cmd.action, "move")
        self.assertEqual(cmd.direction, "forward")
        self.assertEqual(cmd.session_id, "s1")
        self.assertEqual(active, "s1")

    def test_bad_schema(self):
        with self.assertRaises(protocol.ProtocolError) as cm:
            self.validate(message(schema="wondermeet.control.v0"))
        self.assertEqual(cm.exception.code, "bad_schema")

    def test_bad_brand(self):
        body = message()
        body["brand"] = "unitree"
        with self.assertRaises(protocol.ProtocolError) as cm:
            self.validate(body)
        self.assertEqual(cm.exception.code, "bad_brand")

    def test_bad_model(self):
        body = message()
        body["model"] = "G1"
        with self.assertRaises(protocol.ProtocolError) as cm:
            self.validate(body)
        self.assertEqual(cm.exception.code, "bad_model")

    def test_device_mismatch(self):
        body = message()
        body["device_number"] = "K1-001"
        with self.assertRaises(protocol.ProtocolError) as cm:
            self.validate(body)
        self.assertEqual(cm.exception.code, "device_mismatch")

    def test_unknown_action(self):
        with self.assertRaises(protocol.ProtocolError) as cm:
            self.validate(message(action="dance"))
        self.assertEqual(cm.exception.code, "unknown_command")

    def test_bad_direction(self):
        with self.assertRaises(protocol.ProtocolError) as cm:
            self.validate(message(direction="up"))
        self.assertEqual(cm.exception.code, "bad_direction")

    def test_bad_state(self):
        with self.assertRaises(protocol.ProtocolError) as cm:
            self.validate(message(action="state", state="sprint"))
        self.assertEqual(cm.exception.code, "bad_state")

    def test_bad_action_id(self):
        with self.assertRaises(protocol.ProtocolError) as cm:
            self.validate(message(action="action", action_id="Wave Hand"))
        self.assertEqual(cm.exception.code, "bad_action")

    def test_bad_sequence(self):
        with self.assertRaises(protocol.ProtocolError) as cm:
            self.validate(message(seq=-1))
        self.assertEqual(cm.exception.code, "bad_sequence")

    def test_expired(self):
        with self.assertRaises(protocol.ProtocolError) as cm:
            self.validate(message(expires_in=-10))
        self.assertEqual(cm.exception.code, "expired")

    def test_lease_too_long(self):
        with self.assertRaises(protocol.ProtocolError) as cm:
            self.validate(message(expires_in=10000))
        self.assertEqual(cm.exception.code, "lease_too_long")

    def test_stop_ignores_expiry(self):
        cmd, active = self.validate(message(action="stop", expires_in=-100))
        self.assertEqual(cmd.action, "stop")
        self.assertIsNone(active)

    def test_replay(self):
        sessions = {}
        self.validate(message(seq=1), sessions)
        with self.assertRaises(protocol.ProtocolError) as cm:
            self.validate(message(seq=1), sessions)
        self.assertEqual(cm.exception.code, "replay")

    def test_sequence_advances(self):
        sessions = {}
        self.validate(message(seq=1), sessions)
        self.validate(message(seq=2), sessions)
        self.assertEqual(sessions["s1"]["last_seq"], 2)

    def test_new_session_supersedes_old(self):
        sessions = {}
        retired = set()
        _, active = self.validate(message(sid="s1", seq=1), sessions, retired=retired)
        self.assertEqual(active, "s1")
        _, active = self.validate(message(sid="s2", seq=1), sessions, active=active, retired=retired)
        self.assertEqual(active, "s2")
        self.assertIn("s1", retired)
        with self.assertRaises(protocol.ProtocolError) as cm:
            self.validate(message(sid="s1", seq=2), sessions, active=active, retired=retired)
        self.assertEqual(cm.exception.code, "stale_session")

    def test_stop_allowed_from_retired_session(self):
        sessions = {}
        retired = set()
        _, active = self.validate(message(sid="s1", seq=1), sessions, retired=retired)
        _, active = self.validate(message(sid="s2", seq=1), sessions, active=active, retired=retired)
        cmd, active = self.validate(
            message(action="stop", sid="s1", seq=99, expires_in=-100),
            sessions,
            active=active,
            retired=retired,
        )
        self.assertEqual(cmd.action, "stop")
        self.assertEqual(active, "s2")

    def test_iso8601_expiry(self):
        exp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 60))
        cmd, _ = self.validate(message(expires_in=0, expires_at=exp))
        self.assertGreater(cmd.expires_at, time.time())

    def test_state_lock(self):
        cmd, _ = self.validate(message(action="state", state="lock"))
        self.assertEqual(cmd.state, "lock")

    def test_state_lion(self):
        cmd, _ = self.validate(message(action="state", state="lion"))
        self.assertEqual(cmd.state, "lion")

    def test_speed_must_be_default(self):
        with self.assertRaises(protocol.ProtocolError) as cm:
            self.validate(message(speed="fast"))
        self.assertEqual(cm.exception.code, "bad_speed")


if __name__ == "__main__":
    unittest.main()
