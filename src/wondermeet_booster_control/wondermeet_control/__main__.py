from __future__ import annotations

import argparse
import json
import logging
import os
import sys

from .bridge import ControlBridge
from .config import load_config, read_token
from .robot import Robot

LOG = logging.getLogger("wondermeet.main")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WonderMeet robot-side control bridge")
    parser.add_argument("--config", default="config/k1-002.yaml")
    parser.add_argument("--selftest", action="store_true", help="connect SDK and print GetStatus only")
    parser.add_argument("--allow-motion", action="store_true", help="allow state/action/move (requires env)")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    logging.basicConfig(
        level=getattr(logging, cfg.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    allow_motion = False
    if args.allow_motion:
        allow_motion = os.environ.get("K1_CONTROL_ALLOW_MOTION") == "1"
        if not allow_motion:
            LOG.warning("--allow-motion ignored: set K1_CONTROL_ALLOW_MOTION=1 to confirm")
    if cfg.safe_mode:
        allow_motion = False

    robot = Robot(cfg, allow_motion=allow_motion)
    try:
        robot.connect()
        LOG.info("robot status: %s", json.dumps(robot.status(), ensure_ascii=False))
        if args.selftest:
            return 0

        token = read_token(cfg)
        bridge = ControlBridge(cfg, robot, token)
        bridge.start()
        LOG.info(
            "ready: device=%s topics=%s ack=%s safe_mode=%s motion=%s",
            cfg.device_number,
            cfg.topics.control,
            cfg.topics.ack,
            cfg.safe_mode,
            allow_motion,
        )
        bridge.run_forever()
        bridge.stop()
        return 0
    finally:
        robot.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
