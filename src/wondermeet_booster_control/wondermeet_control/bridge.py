from __future__ import annotations

import logging
import threading
import time
import uuid
from typing import Any, Dict, Optional

import paho.mqtt.client as mqtt

from .config import Config
from .protocol import ProtocolError, build_ack, parse_envelope, validate_command, wrap
from .robot import Robot, RobotError

LOG = logging.getLogger("wondermeet.bridge")


class ControlBridge:
    def __init__(self, cfg: Config, robot: Robot, token: str) -> None:
        self.cfg = cfg
        self.robot = robot
        self.token = token
        self.sessions: Dict[str, Dict[str, Any]] = {}
        self.active_session: Optional[str] = None
        self.retired_sessions: set[str] = set()
        self._lock = threading.Lock()
        self._move_timer: Optional[threading.Timer] = None
        self._connected = threading.Event()
        self._client = mqtt.Client(
            client_id=f"{cfg.mqtt.client_id_prefix}-{cfg.device_number}-{uuid.uuid4().hex[:6]}",
            clean_session=True,
        )
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message

    # ---------- lifecycle ----------
    def start(self) -> None:
        self._client.connect(self.cfg.mqtt.host, self.cfg.mqtt.port, self.cfg.mqtt.keepalive)
        self._client.loop_start()
        if not self._connected.wait(5.0):
            raise RuntimeError(f"MQTT connect timeout ({self.cfg.mqtt.host}:{self.cfg.mqtt.port})")
        LOG.info("bridge started: control=%s ack=%s", self.cfg.topics.control, self.cfg.topics.ack)

    def stop(self) -> None:
        self._cancel_watchdog()
        try:
            self._client.disconnect()
        finally:
            self._client.loop_stop()

    def run_forever(self) -> None:
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            LOG.info("interrupted")

    # ---------- mqtt ----------
    def _on_connect(self, client: mqtt.Client, userdata: Any, flags: Dict[str, Any], rc: int) -> None:
        if rc == 0:
            client.subscribe(self.cfg.topics.control, qos=self.cfg.mqtt.qos)
            self._connected.set()
            LOG.info("MQTT connected to %s:%s", self.cfg.mqtt.host, self.cfg.mqtt.port)
        else:
            LOG.error("MQTT connect failed: rc=%s", rc)

    def _on_disconnect(self, client: mqtt.Client, userdata: Any, rc: int) -> None:
        self._connected.clear()
        if rc != 0:
            LOG.warning("MQTT disconnected: rc=%s", rc)

    def _publish_ack(self, ack: Dict[str, Any]) -> None:
        self._client.publish(self.cfg.topics.ack, wrap(ack, self.token), qos=self.cfg.mqtt.qos)

    def _on_message(self, client: mqtt.Client, userdata: Any, msg: mqtt.MQTTMessage) -> None:
        try:
            raw = msg.payload.decode("utf-8")
        except UnicodeDecodeError:
            self._publish_ack(self._ack(None, None, None, "rejected", "bad_encoding", "payload is not UTF-8"))
            return

        try:
            payload, _ = parse_envelope(raw, self.token)
        except ProtocolError as exc:
            LOG.warning("rejected envelope: %s", exc.message)
            self._publish_ack(self._ack(None, None, None, "rejected", exc.code, exc.message))
            return

        sid = None
        seq = None
        action = None
        command = payload.get("command")
        if isinstance(command, dict):
            sid = command.get("session_id")
            seq = command.get("sequence")
            action = command.get("action")
        try:
            cmd, active = validate_command(
                payload,
                self.cfg,
                self.sessions,
                self.active_session,
                self.retired_sessions,
            )
            if active != self.active_session:
                LOG.info("control session switched: %s -> %s", self.active_session, active)
            self.active_session = active
        except ProtocolError as exc:
            LOG.warning("rejected command %s/%s: %s", sid, seq, exc.message)
            self._publish_ack(self._ack(sid, seq, action, "rejected", exc.code, exc.message))
            return

        result, code, message = "ok", "ok", ""
        try:
            self._execute(cmd)
            LOG.info("executed %s seq=%s sid=%s", cmd.action, cmd.sequence, cmd.session_id)
        except RobotError as exc:
            result, code, message = "rejected", exc.code, exc.message
            LOG.warning("robot rejected %s: %s (%s)", cmd.action, exc.message, exc.code)
        except Exception as exc:  # noqa: BLE001 - ack must always be sent
            result, code, message = "error", "internal_error", str(exc)
            LOG.exception("execution failed for %s", cmd.action)

        self._publish_ack(self._ack(cmd.session_id, cmd.sequence, cmd.action, result, code, message))

    def _ack(
        self,
        sid: Optional[str],
        seq: Optional[int],
        ctype: Optional[str],
        result: str,
        code: str,
        message: str,
    ) -> Dict[str, Any]:
        return build_ack(
            device_number=self.cfg.device_number,
            session_id=sid,
            sequence=seq,
            command_type=ctype,
            result=result,
            code=code,
            message=message,
            robot_state=self._safe_state(),
        )

    def _safe_state(self) -> Dict[str, Any]:
        try:
            return self.robot.status()
        except Exception:  # noqa: BLE001 - state is best-effort
            return {}

    # ---------- execution ----------
    def _execute(self, cmd: Any) -> None:
        if cmd.action == "move":
            self.robot.move_direction(cmd.direction)
            self._arm_watchdog()
        elif cmd.action == "stop":
            self._cancel_watchdog()
            self.robot.stop()
        elif cmd.action == "state":
            self._cancel_watchdog()
            self.robot.state(cmd.state)
        elif cmd.action == "action":
            self._cancel_watchdog()
            self.robot.action(cmd.action_id)
        elif cmd.action == "head":
            self._cancel_watchdog()
            self.robot.head(cmd.pitch)
        else:  # validate_command already rejects this
            raise RobotError("unknown_command", f"unsupported action {cmd.action!r}")

    # ---------- deadman ----------
    def _arm_watchdog(self) -> None:
        with self._lock:
            self._cancel_watchdog_locked()
            self._move_timer = threading.Timer(self.cfg.limits.move_watchdog_ms / 1000.0, self._watchdog_fire)
            self._move_timer.daemon = True
            self._move_timer.start()

    def _watchdog_fire(self) -> None:
        with self._lock:
            self._move_timer = None
        LOG.warning("move watchdog fired: forcing zero velocity")
        try:
            self.robot.stop()
        except Exception as exc:  # noqa: BLE001
            LOG.error("watchdog stop failed: %s", exc)

    def _cancel_watchdog(self) -> None:
        with self._lock:
            self._cancel_watchdog_locked()

    def _cancel_watchdog_locked(self) -> None:
        if self._move_timer is not None:
            self._move_timer.cancel()
            self._move_timer = None
