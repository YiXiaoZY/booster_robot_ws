from __future__ import annotations

import os
import pathlib
from dataclasses import dataclass, field

import yaml


@dataclass
class MqttConfig:
    host: str = "192.168.1.128"
    port: int = 1883
    keepalive: int = 30
    qos: int = 1
    client_id_prefix: str = "wondermeet-control"


@dataclass
class Topics:
    control: str = ""
    ack: str = ""


@dataclass
class Limits:
    vx: float = 0.30
    vy: float = 0.20
    vyaw: float = 0.50
    expires_skew_s: float = 2.0
    max_session_lease_s: float = 300.0
    move_watchdog_ms: int = 800


@dataclass
class Config:
    device_number: str
    brand: str
    model: str
    mqtt: MqttConfig
    topics: Topics
    token_file: str
    iface: str = "lo"
    safe_mode: bool = True
    allow_lock_from_walking: bool = False
    limits: Limits = field(default_factory=Limits)
    log_level: str = "INFO"
    path: str = ""

    def validate(self) -> None:
        if not self.device_number:
            raise ValueError("device_number is required")
        if not self.brand or not self.model:
            raise ValueError("brand/model are required")
        if not (0 < self.mqtt.port < 65536):
            raise ValueError("mqtt.port out of range")
        if not self.topics.control or not self.topics.ack:
            raise ValueError("topics.control/topics.ack are required")
        if self.limits.vx <= 0 or self.limits.vy < 0 or self.limits.vyaw <= 0:
            raise ValueError("limits must be positive")
        if self.limits.move_watchdog_ms < 100:
            raise ValueError("move_watchdog_ms too small")


def load_config(path: str) -> Config:
    p = pathlib.Path(path).expanduser()
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: top-level must be a mapping")

    device = str(raw.get("device_number", "")).strip()
    prefix = str(raw.get("topic_prefix", "wondermeet/robot")).rstrip("/")
    topics_raw = raw.get("topics") or {}
    control = topics_raw.get("control") or f"{prefix}/{device}/control"
    ack = topics_raw.get("ack") or f"{prefix}/{device}/control/ack"

    mqtt_raw = raw.get("mqtt") or {}
    mqtt = MqttConfig(
        host=str(mqtt_raw.get("host", "192.168.1.128")),
        port=int(mqtt_raw.get("port", 1883)),
        keepalive=int(mqtt_raw.get("keepalive", 30)),
        qos=int(mqtt_raw.get("qos", 1)),
        client_id_prefix=str(mqtt_raw.get("client_id_prefix", "wondermeet-control")),
    )

    sdk_raw = raw.get("sdk") or {}
    limits_raw = raw.get("limits") or {}
    limits = Limits(
        vx=float(limits_raw.get("vx", 0.30)),
        vy=float(limits_raw.get("vy", 0.20)),
        vyaw=float(limits_raw.get("vyaw", 0.50)),
        expires_skew_s=float(limits_raw.get("expires_skew_s", 2.0)),
        max_session_lease_s=float(limits_raw.get("max_session_lease_s", 300.0)),
        move_watchdog_ms=int(limits_raw.get("move_watchdog_ms", 800)),
    )

    cfg = Config(
        device_number=device,
        brand=str(raw.get("brand", "booster")).strip().lower(),
        model=str(raw.get("model", "K1")).strip(),
        mqtt=mqtt,
        topics=Topics(control=str(control), ack=str(ack)),
        token_file=os.path.expanduser(str(raw.get("token_file", "~/.config/wondermeet/booster_bridge_token"))),
        iface=str(sdk_raw.get("iface", "lo")),
        safe_mode=bool(raw.get("safe_mode", True)),
        allow_lock_from_walking=bool(raw.get("allow_lock_from_walking", False)),
        limits=limits,
        log_level=str(raw.get("log_level", "INFO")).upper(),
        path=str(p),
    )
    cfg.validate()
    return cfg


def read_token(cfg: Config) -> str:
    env = os.environ.get("WONDERMEET_BOOSTER_BRIDGE_TOKEN", "").strip()
    if env:
        if len(env) < 32:
            raise ValueError("WONDERMEET_BOOSTER_BRIDGE_TOKEN too short (need >= 32 chars)")
        return env
    p = pathlib.Path(cfg.token_file)
    if not p.is_file():
        raise FileNotFoundError(f"token file not found: {p}")
    tok = p.read_text(encoding="utf-8").strip()
    if len(tok) < 32:
        raise ValueError(f"token in {p} too short (need >= 32 chars)")
    return tok
