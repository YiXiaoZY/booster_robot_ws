from __future__ import annotations

import logging
import threading
import time
import uuid
from typing import Any, Dict, Optional

import paho.mqtt.client as mqtt

from .config import Config
from .protocol import ProtocolError, build_ack, parse_envelope, validate_command, wrap
from .robot import BODY_LION_PREPARE, Robot, RobotError

LOG = logging.getLogger("wondermeet.bridge")


class ControlBridge:
    def __init__(self, cfg: Config, robot: Robot, token: str) -> None:
        self.cfg = cfg
        self.robot = robot
        self.token = token
        self.sessions: Dict[str, Dict[str, Any]] = {}
        self.active_session: Optional[str] = None
        self.retired_sessions: set[str] = set()
        self._lock = threading.RLock()
        self._move_timer: Optional[threading.Timer] = None
        self._lion_keepalive_event = threading.Event()
        self._lion_keepalive_thread: Optional[threading.Thread] = None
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
        self._lion_keepalive_event.set()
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
            with self._lock:
                self._execute(cmd)
            LOG.info("executed %s seq=%s sid=%s", cmd.action, cmd.sequence, cmd.session_id)
            if cmd.action == "action" and str(cmd.action_id).startswith("lion-show-"):
                self._start_lion_watcher(str(cmd.action_id))
            elif cmd.action == "action" and cmd.action_id == "lion-walk":
                self._start_lion_keepalive()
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

    # ---------- lion show watcher ----------
    def _start_lion_watcher(self, action_id: str) -> None:
        thread = threading.Thread(target=self._watch_lion_show, args=(action_id,), daemon=True)
        thread.start()

    def _watch_lion_show(self, action_id: str) -> None:
        """表演播完后重新挂回舞狮行走。

        LionDanceStart 是一次性表演；motion 播完退出 TrajTrack 后 body 可能
        回到 HumanlikeGait（手臂仍固定）或 AMPGait（已松手），GetStatus 的
        body 不一定是 13，无法靠 body 变化判断结束。实测表演 1 时长约
        31.3s，这里从 31.3s 起每 0.1s 直接尝试重挂舞狮行走；不先走
        prepare（prepare 会先松手，用户要求手臂全程不放下）。用户中途
        stop/切模式时 phase 会变，watcher 立即退出，不抢操作员。
        """
        from wondermeet_control.robot import LION_SHOW_SECONDS

        duration = LION_SHOW_SECONDS.get(action_id, 32.0)
        deadline = time.time() + duration
        while time.time() < deadline:
            time.sleep(0.5)
            with self._lock:
                if self.robot.lion_phase != "show":
                    return
                try:
                    st = self.robot.status()
                except Exception:  # noqa: BLE001 - status is best-effort
                    return
                if st["mode_id"] != 2:
                    return
        with self._lock:
            if self.robot.lion_phase != "show":
                return
            try:
                result = self.robot.resume_lion_walk()
                LOG.info("lion watcher resumed after show: %s", result)
                self._start_lion_keepalive()
            except Exception as exc:  # noqa: BLE001 - keep the bridge alive
                LOG.warning("lion watcher resume failed: %s", exc)

    # ---------- lion walk keepalive ----------
    def _start_lion_keepalive(self) -> None:
        if self._lion_keepalive_thread is not None and self._lion_keepalive_thread.is_alive():
            return
        self._lion_keepalive_event.clear()
        thread = threading.Thread(
            target=self._watch_lion_keepalive, daemon=True, name="lion-keepalive"
        )
        self._lion_keepalive_thread = thread
        thread.start()

    def _watch_lion_keepalive(self) -> None:
        """每 2.5s 刷新一次 LionDanceMove(True)。

        motion 里固定手臂的 task 约 6s 失效，失效即退出 HumanlikeGait、手臂
        放下。这里只在 phase=move 且仍在 kWalking 时刷新，比 6s 提前，且
        stop/切模式/进表演后 phase 变化会自然退出。
        """
        while not self._lion_keepalive_event.wait(2.5):
            with self._lock:
                if self.robot.lion_phase != "move":
                    return
                try:
                    if not self.robot.refresh_lion_move():
                        return
                except Exception as exc:  # noqa: BLE001 - 刷新失败不阻塞控制
                    LOG.warning("lion keepalive failed: %s", exc)
                    return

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
