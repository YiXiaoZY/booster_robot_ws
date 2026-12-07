"""入口：加载配置、解析 token、启动相机节点。"""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

import yaml

from .node import main


def _token(config: dict) -> str:
    token = os.environ.get("WONDERMEET_BOOSTER_BRIDGE_TOKEN", "").strip()
    if token:
        return token
    path = Path(os.path.expanduser(config.get("token_file", "~/.config/wondermeet/booster_bridge_token")))
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise SystemExit(f"cannot read token file {path}: {exc}") from exc


def run() -> None:
    parser = argparse.ArgumentParser(description="WonderMeet K1 camera bridge")
    parser.add_argument("--config", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--max-frames", type=int, default=0)
    parser.add_argument("--save-first", default="")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    config["dry_run"] = args.dry_run or bool(config.get("dry_run", False))
    if args.max_frames:
        config["max_frames"] = args.max_frames
    if args.save_first:
        config["save_first"] = args.save_first
    if not config["dry_run"]:
        config["_token"] = _token(config)
    main(config)


if __name__ == "__main__":
    run()
