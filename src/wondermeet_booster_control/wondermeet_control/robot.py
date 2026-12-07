from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional

from .config import Config

LOG = logging.getLogger("wondermeet.robot")

MODE_NAMES = {
    0: "kDamping",
    1: "kPrepare",
    2: "kWalking",
    3: "kCustom",
    4: "kSoccer",
}

TARGET_MODE = {
    "lock": "kDamping",
    "stand": "kPrepare",
    "unlock": "kWalking",
}

DIRECTION_VECTORS = {
    "forward": (1.0, 0.0, 0.0),
    "backward": (-1.0, 0.0, 0.0),
    "left": (0.0, 1.0, 0.0),
    "right": (0.0, -1.0, 0.0),
    "turn_left": (0.0, 0.0, 1.0),
    "turn_right": (0.0, 0.0, -1.0),
}


class RobotError(Exception):
    def __init__(self, code: str, message: str, state: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.state = state or {}


def _enum_id(value: Any) -> int:
    if value is None:
        return -1
    if hasattr(value, "value"):
        try:
            return int(value.value)
        except (TypeError, ValueError):
            pass
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


class Robot:
    """安全包装：safe_mode 下任何会改变状态/速度的调用都会在 SDK 调用前被拒绝。"""

    def __init__(self, cfg: Config, allow_motion: bool = False, client: Any = None) -> None:
        self.cfg = cfg
        self.allow_motion = allow_motion
        self._client = client
        self._sdk = None
        self._connected = False

    # ---------- connection ----------
    def connect(self) -> None:
        if self._client is not None:
            self._connected = True
            return
        import booster_robotics_sdk_python as sdk  # lazy import: unit tests don't need the robot

        self._sdk = sdk
        factory = sdk.ChannelFactory.Instance()
        factory.Init(0, self.cfg.iface)
        client = sdk.B1LocoClient()
        client.Init()
        if hasattr(client, "WaitForService"):
            ok = client.WaitForService(3000)
            if not ok:
                raise RobotError("sdk_unavailable", f"loco service not found on iface {self.cfg.iface!r}")
        self._client = client
        self._connected = True
        LOG.info("SDK connected (iface=%s, safe_mode=%s)", self.cfg.iface, self.cfg.safe_mode or not self.allow_motion)

    def close(self) -> None:
        self._client = None
        self._connected = False

    # ---------- status ----------
    def status(self) -> Dict[str, Any]:
        st = self._client.GetStatus()
        mode = _enum_id(getattr(st, "current_mode", None))
        body = _enum_id(getattr(st, "current_body_control", None))
        actions = list(getattr(st, "current_actions", []) or [])
        return {
            "mode_id": mode,
            "mode": MODE_NAMES.get(mode, f"kUnknown({mode})"),
            "body_id": body,
            "body": f"kBody{body}",
            "actions": [str(a) for a in actions],
            "ts": time.time(),
        }

    def _require_status(self) -> Dict[str, Any]:
        last = None
        for _ in range(3):
            try:
                return self.status()
            except Exception as exc:  # noqa: BLE001 - report the last error
                last = exc
                time.sleep(0.05)
        raise RobotError("status_failed", f"GetStatus failed: {last}")

    def _guard_motion(self, what: str) -> None:
        if not self.allow_motion:
            raise RobotError("safe_mode", f"safe_mode=true: {what} is disabled")
        if self.cfg.safe_mode:
            raise RobotError("safe_mode", f"config safe_mode=true: {what} is disabled")

    def _client_attr(self, name: str) -> Any:
        if self._client is None:
            raise RobotError("not_connected", "robot is not connected")
        fn = getattr(self._client, name, None)
        if fn is None:
            raise RobotError("sdk_unsupported", f"SDK client has no {name}()")
        return fn

    # ---------- commands ----------
    def move(self, vx: float, vy: float, vyaw: float) -> Dict[str, Any]:
        """连续速度：调用方负责 300ms 重发与 800ms 看门狗，这里只做门禁与限幅。"""
        self._guard_motion("move")
        st = self._require_status()
        if st["mode_id"] != 2:
            raise RobotError("state_not_allowed", f"move requires kWalking, now {st['mode']}", st)
        vx = max(-self.cfg.limits.vx, min(self.cfg.limits.vx, float(vx)))
        vy = max(-self.cfg.limits.vy, min(self.cfg.limits.vy, float(vy)))
        vyaw = max(-self.cfg.limits.vyaw, min(self.cfg.limits.vyaw, float(vyaw)))
        fn = self._client_attr("MoveCommand")
        fn(vx, vy, vyaw)
        return {"vx": vx, "vy": vy, "vyaw": vyaw, "state": self._require_status()}

    def move_direction(self, direction: str) -> Dict[str, Any]:
        """平台方向 -> 机身速度。方向名由 protocol 校验，这里只做映射与限幅。"""
        vec = DIRECTION_VECTORS.get(direction)
        if vec is None:
            raise RobotError("bad_direction", f"unsupported direction {direction!r}")
        vx = vec[0] * self.cfg.limits.vx
        vy = vec[1] * self.cfg.limits.vy
        vyaw = vec[2] * self.cfg.limits.vyaw
        return self.move(vx, vy, vyaw)

    def stop(self) -> Dict[str, Any]:
        """零速 + 取消手势。非行走模式直接 no-op，避免在阻尼/准备态产生意外动作。

        安全动作，不受 safe_mode 限制：行走中收到 stop/超时看门狗时永远允许急停。
        平台急停/松手都会走到这里，因此同时关闭 handshake/wave，避免动作一直挂着。
        """
        st = self._require_status()
        try:
            self.cancel_gesture()
        except Exception as exc:  # noqa: BLE001 - 取消手势失败不应阻塞急停
            LOG.debug("cancel_gesture failed: %s", exc)
        if st["mode_id"] != 2:
            return {"stopped": False, "reason": "not_walking", "state": st}
        self._client_attr("MoveCommand")(0.0, 0.0, 0.0)
        return {"stopped": True, "state": self._require_status()}

    def cancel_gesture(self) -> Dict[str, Any]:
        """关闭 handshake/wave。SDK 约定 kHandOpen=开始、kHandClose=停止。"""
        if self._client is None:
            return {"cancelled": False, "reason": "not_connected"}
        hand = getattr(self._sdk, "HandAction", None) if self._sdk is not None else None
        close = getattr(hand, "kHandClose", None) if hand is not None else None
        if close is None:
            return {"cancelled": False, "reason": "no_hand_action"}
        closed = []
        for api in ("Handshake", "WaveHand"):
            fn = getattr(self._client, api, None)
            if fn is None:
                continue
            try:
                fn(close)
                closed.append(api)
            except Exception as exc:  # noqa: BLE001 - 没有活动动作时 SDK 会报错
                LOG.debug("%s(%s) failed: %s", api, close, exc)
        return {"cancelled": bool(closed), "closed": closed}

    def state(self, name: str) -> Dict[str, Any]:
        target = TARGET_MODE.get(name)
        if target is None:
            raise RobotError("unknown_state", f"unknown state {name!r}")
        # 切模式前先零速，避免带着速度做模式切换。
        self.stop()
        st = self._require_status()
        if name == "lock" and st["mode_id"] == 2 and not self.cfg.allow_lock_from_walking:
            raise RobotError(
                "lock_from_walking_blocked",
                "refusing to damp while walking (would fall); stop/stand first",
                st,
            )
        if name == "unlock" and st["mode_id"] != 1:
            raise RobotError("state_not_allowed", f"unlock requires kPrepare, now {st['mode']}", st)
        self._guard_motion(f"state:{name}")
        mode_enum = getattr(self._sdk, "RobotMode", None)
        mode = getattr(mode_enum, target) if mode_enum is not None else target
        fn = self._client_attr("ChangeMode")
        fn(mode)
        return {"state": name, "robot": self._require_status()}

    def action(self, name: str) -> Dict[str, Any]:
        allowed_modes = {
            "get-up": {0},
            "handshake": {2},
            "wave": {2},
            "kick": {2},
            "cancel": {0, 1, 2},
        }
        if name not in allowed_modes:
            raise RobotError("unknown_action", f"unknown action {name!r}")
        if name == "cancel":
            return {"action": name, "robot": self._require_status(), "cancel": self.cancel_gesture()}
        # 动作前先零速；get-up 在阻尼态是 no-op。
        self.stop()
        st = self._require_status()
        if st["mode_id"] not in allowed_modes[name]:
            raise RobotError("state_not_allowed", f"action {name} not allowed in {st['mode']}", st)
        self._guard_motion(f"action:{name}")

        if name == "get-up":
            version = getattr(self._sdk, "GetUpVersion", None)
            if version is not None and hasattr(version, "kV2"):
                try:
                    self._client_attr("GetUp")(version.kV2)
                except TypeError:
                    self._client_attr("GetUp")()
            else:
                self._client_attr("GetUp")()
        elif name == "handshake":
            self.cancel_gesture()
            self._client_attr("Handshake")(self._hand_open())
        elif name == "wave":
            self.cancel_gesture()
            self._client_attr("WaveHand")(self._hand_open())
        elif name == "kick":
            try:
                self._client_attr("Shoot")()
            except RuntimeError as exc:
                raise RobotError(
                    "action_unsupported",
                    f"Shoot refused by robot ({exc}); K1 walking mode does not support kick",
                ) from exc
        return {"action": name, "robot": self._require_status()}

    def _hand_open(self) -> Any:
        hand = getattr(self._sdk, "HandAction", None)
        if hand is not None and hasattr(hand, "kHandOpen"):
            return hand.kHandOpen
        return 0
