from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from .config import Config


CONTROL_SCHEMA = "wondermeet.control.v1"
DIRECTIONS = ("forward", "backward", "left", "right", "turn_left", "turn_right")
ROBOT_STATES = ("lock", "stand", "unlock", "crouch", "soccer", "lion")
COMMAND_ACTIONS = ("move", "state", "stop", "action", "head")
# 头部俯仰限位（rad），与 robot_config.yaml 的 Head_pitch 一致；负=抬头，正=低头。
HEAD_PITCH_MIN = -0.2967
HEAD_PITCH_MAX = 0.7505
ACTION_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


class ProtocolError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        session_id: Optional[str] = None,
        sequence: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.session_id = session_id
        self.sequence = sequence


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def sign_payload(payload: str, token: str) -> str:
    return hmac.new(token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def wrap(payload: Dict[str, Any], token: str) -> str:
    payload_str = canonical_json(payload)
    return canonical_json({"payload": payload_str, "signature": sign_payload(payload_str, token)})


def parse_envelope(raw: str, token: str) -> Tuple[Dict[str, Any], str]:
    try:
        env = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProtocolError("bad_json", f"envelope is not JSON: {exc}") from exc
    if not isinstance(env, dict):
        raise ProtocolError("bad_json", "envelope must be an object")
    payload_str = env.get("payload")
    signature = env.get("signature")
    if not isinstance(payload_str, str) or not isinstance(signature, str):
        raise ProtocolError("bad_envelope", "payload/signature missing or not strings")
    expected = sign_payload(payload_str, token)
    if not hmac.compare_digest(expected, signature):
        raise ProtocolError("bad_signature", "HMAC signature mismatch")
    try:
        payload = json.loads(payload_str)
    except json.JSONDecodeError as exc:
        raise ProtocolError("bad_payload", f"payload is not JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ProtocolError("bad_payload", "payload must be an object")
    return payload, payload_str


def parse_timestamp(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            pass
        try:
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    return None


@dataclass
class Command:
    action: str
    session_id: str
    sequence: int
    expires_at: float
    device_number: str
    direction: Optional[str] = None
    state: Optional[str] = None
    action_id: Optional[str] = None
    pitch: Optional[float] = None
    speed: str = "default"
    schema: str = CONTROL_SCHEMA
    raw: Dict[str, Any] = field(default_factory=dict)


def _bad(
    code: str,
    message: str,
    session_id: Optional[str] = None,
    sequence: Optional[int] = None,
) -> ProtocolError:
    return ProtocolError(code, message, session_id, sequence)


def validate_command(
    message: Dict[str, Any],
    cfg: Config,
    sessions: Dict[str, Dict[str, Any]],
    active_session: Optional[str] = None,
    retired_sessions: Optional[set[str]] = None,
    now: Optional[float] = None,
) -> Tuple[Command, Optional[str]]:
    """Parse one ``wondermeet.control.v1`` message.

    Returns the command and the (possibly newly activated) session id. ``stop`` is
    special: it never updates the session, never checks sequence or expiry, and is
    accepted from a retired session.
    """
    now = time.time() if now is None else now
    retired = retired_sessions if retired_sessions is not None else set()
    if not isinstance(message, dict):
        raise _bad("bad_payload", "message must be an object")

    if message.get("schema") != CONTROL_SCHEMA:
        raise _bad("bad_schema", f"schema must be {CONTROL_SCHEMA!r}")
    if str(message.get("brand", "")).strip().lower() != cfg.brand.lower():
        raise _bad("bad_brand", f"brand {message.get('brand')!r} != {cfg.brand!r}")
    if str(message.get("model", "")).strip().casefold() != cfg.model.casefold():
        raise _bad("bad_model", f"model {message.get('model')!r} != {cfg.model!r}")
    if str(message.get("device_number", "")) != cfg.device_number:
        raise _bad("device_mismatch", f"device_number {message.get('device_number')!r} != {cfg.device_number!r}")

    command = message.get("command")
    if not isinstance(command, dict):
        raise _bad("bad_command", "command must be an object")

    action = command.get("action")
    if action not in COMMAND_ACTIONS:
        raise _bad("unknown_command", f"unsupported action {action!r}")

    sid = command.get("session_id")
    if not isinstance(sid, str) or not sid or len(sid) > 128:
        raise _bad("bad_session", "session_id is required")

    seq = command.get("sequence")
    if action == "stop" and not isinstance(seq, int):
        seq = 0
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
        raise _bad("bad_sequence", "sequence must be a non-negative integer", sid, None)

    expires_at = parse_timestamp(command.get("expires_at"))
    if action != "stop":
        if expires_at is None:
            raise _bad("bad_expiry", "expires_at is required", sid, seq)
        if now > expires_at + cfg.limits.expires_skew_s:
            raise _bad(
                "expired", f"command expired at {expires_at:.3f} (now {now:.3f})", sid, seq
            )
        if expires_at - now > cfg.limits.max_session_lease_s:
            raise _bad(
                "lease_too_long",
                f"expires_at too far in future ({expires_at - now:.0f}s)",
                sid,
                seq,
            )

    direction = command.get("direction")
    state = command.get("state")
    action_id = command.get("action_id")
    pitch = command.get("pitch")
    speed = command.get("speed", "default")

    if action == "move":
        if direction not in DIRECTIONS:
            raise _bad("bad_direction", f"direction {direction!r} is not supported", sid, seq)
        if speed not in (None, "default"):
            raise _bad("bad_speed", f"speed {speed!r} is not supported", sid, seq)
    elif action == "state":
        if state not in ROBOT_STATES:
            raise _bad("bad_state", f"state {state!r} is not supported", sid, seq)
    elif action == "action":
        if not isinstance(action_id, str) or not ACTION_ID_RE.match(action_id):
            raise _bad("bad_action", f"action_id {action_id!r} is not valid", sid, seq)
    elif action == "head":
        if isinstance(pitch, bool) or not isinstance(pitch, (int, float)):
            raise _bad("bad_pitch", f"pitch {pitch!r} must be a number", sid, seq)
        if not (HEAD_PITCH_MIN - 1.0 <= float(pitch) <= HEAD_PITCH_MAX + 1.0):
            raise _bad("bad_pitch", f"pitch {pitch} is not a plausible head angle", sid, seq)

    cmd = Command(
        action=action,
        session_id=sid,
        sequence=seq,
        expires_at=expires_at if expires_at is not None else now,
        device_number=cfg.device_number,
        direction=direction if action == "move" else None,
        state=state if action == "state" else None,
        action_id=action_id if action == "action" else None,
        pitch=max(HEAD_PITCH_MIN, min(HEAD_PITCH_MAX, float(pitch))) if action == "head" else None,
        speed="default",
        raw=command,
    )

    if action == "stop":
        return cmd, active_session

    if sid in retired:
        raise _bad("stale_session", f"session {sid!r} has been superseded", sid, seq)

    if active_session is not None and sid != active_session:
        retired.add(active_session)
        active_session = sid
    elif active_session is None:
        active_session = sid

    for key in list(sessions):
        if sessions[key].get("expires_at", 0) < now - 300:
            sessions.pop(key, None)

    last = sessions.get(sid)
    if last is not None and seq <= int(last.get("last_seq", -1)):
        raise _bad("replay", f"sequence {seq} <= last {last.get('last_seq')}", sid, seq)

    sessions[sid] = {
        "last_seq": seq,
        "expires_at": cmd.expires_at,
        "last_seen": now,
    }
    return cmd, active_session


def build_ack(
    *,
    device_number: str,
    session_id: Optional[str],
    sequence: Optional[int],
    command_type: Optional[str],
    result: str,
    code: str,
    message: str,
    robot_state: Optional[Dict[str, Any]] = None,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    return {
        "type": "ack",
        "device_number": device_number,
        "session_id": session_id,
        "sequence": sequence,
        "command_type": command_type,
        "result": result,
        "code": code,
        "message": message,
        "robot_state": robot_state or {},
        "ts": time.time() if now is None else now,
    }
