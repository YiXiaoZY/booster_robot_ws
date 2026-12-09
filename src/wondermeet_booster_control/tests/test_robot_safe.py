import types
import unittest

from wondermeet_control.config import Config, MqttConfig, Topics
from wondermeet_control.robot import Robot, RobotError


def make_cfg(safe_mode: bool = True) -> Config:
    return Config(
        device_number="K1-002",
        brand="booster",
        model="K1",
        mqtt=MqttConfig(),
        topics=Topics(control="c", ack="a"),
        token_file="/tmp/none",
        safe_mode=safe_mode,
    )


class FakeClient:
    # 与 MODE_NAMES 保持一致的数值（RobotMode.kDamping=0 ... kSoccer=4）
    MODES = {"kDamping": 0, "kPrepare": 1, "kWalking": 2, "kCustom": 3, "kSoccer": 4}

    def __init__(self, mode: int = 0, body: int = 1) -> None:
        self.mode = mode
        self.body = body
        self.calls = []

    def GetStatus(self):
        return types.SimpleNamespace(
            current_mode=self.mode,
            current_body_control=self.body,
            current_actions=[],
        )

    def MoveCommand(self, *args):
        self.calls.append(("MoveCommand", args))

    def ChangeMode(self, mode):
        self.calls.append(("ChangeMode", mode))
        # Robot.state() 现在会轮询到目标模式生效；mock 同步切过去，避免等满超时。
        if isinstance(mode, str):
            self.mode = self.MODES.get(mode, self.mode)

    def GetUp(self, *args):
        self.calls.append(("GetUp", args))

    def Handshake(self, *args):
        self.calls.append(("Handshake", args))

    def WaveHand(self, *args):
        self.calls.append(("WaveHand", args))

    def Shoot(self):
        self.calls.append(("Shoot", ()))

    def LionDancePrepare(self, start):
        self.calls.append(("LionDancePrepare", (start,)))
        if start:
            self.body = 13

    def LionDanceMove(self, start):
        self.calls.append(("LionDanceMove", (start,)))

    def LionDanceStart(self, dance_id):
        self.calls.append(("LionDanceStart", (dance_id,)))

    def VisualKick(self, *args):
        self.calls.append(("VisualKick", args))

    def RotateHeadWithTime(self, pitch, yaw, duration_ms):
        self.calls.append(("RotateHeadWithTime", (pitch, yaw, duration_ms)))


class SafeModeTest(unittest.TestCase):
    def test_move_rejected(self):
        client = FakeClient(mode=2)
        robot = Robot(make_cfg(), allow_motion=False, client=client)
        with self.assertRaises(RobotError) as cm:
            robot.move(0.1, 0.0, 0.0)
        self.assertEqual(cm.exception.code, "safe_mode")
        self.assertEqual(client.calls, [])

    def test_state_rejected_after_zeroing(self):
        client = FakeClient(mode=2)
        robot = Robot(make_cfg(), allow_motion=False, client=client)
        with self.assertRaises(RobotError) as cm:
            robot.state("stand")
        self.assertEqual(cm.exception.code, "safe_mode")
        self.assertEqual(client.calls, [("MoveCommand", (0.0, 0.0, 0.0))])

    def test_action_rejected_after_zeroing(self):
        client = FakeClient(mode=2)
        robot = Robot(make_cfg(), allow_motion=False, client=client)
        with self.assertRaises(RobotError) as cm:
            robot.action("wave")
        self.assertEqual(cm.exception.code, "safe_mode")
        self.assertEqual(client.calls, [("MoveCommand", (0.0, 0.0, 0.0))])

    def test_stop_is_noop_while_damping(self):
        client = FakeClient(mode=0)
        robot = Robot(make_cfg(), allow_motion=False, client=client)
        result = robot.stop()
        self.assertFalse(result["stopped"])
        self.assertEqual(result["reason"], "not_walking")
        self.assertEqual(client.calls, [])

    def test_stop_is_allowed_while_walking(self):
        client = FakeClient(mode=2)
        robot = Robot(make_cfg(), allow_motion=False, client=client)
        result = robot.stop()
        self.assertTrue(result["stopped"])
        self.assertEqual(client.calls, [("MoveCommand", (0.0, 0.0, 0.0))])


class MotionGuardTest(unittest.TestCase):
    def motion_robot(self, mode: int) -> Robot:
        return Robot(make_cfg(safe_mode=False), allow_motion=True, client=FakeClient(mode=mode))

    def test_move_requires_walking(self):
        robot = self.motion_robot(mode=0)
        with self.assertRaises(RobotError) as cm:
            robot.move(0.1, 0.0, 0.0)
        self.assertEqual(cm.exception.code, "state_not_allowed")
        self.assertEqual(robot._client.calls, [])

    def test_move_clamps(self):
        robot = self.motion_robot(mode=2)
        robot.move(5.0, -5.0, 5.0)
        self.assertEqual(robot._client.calls, [("MoveCommand", (0.3, -0.2, 0.5))])

    def test_direction_mapping(self):
        robot = self.motion_robot(mode=2)
        robot.move_direction("forward")
        robot.move_direction("backward")
        robot.move_direction("left")
        robot.move_direction("right")
        robot.move_direction("turn_left")
        robot.move_direction("turn_right")
        self.assertEqual(
            [call[1] for call in robot._client.calls],
            [
                (0.3, 0.0, 0.0),
                (-0.3, 0.0, 0.0),
                (0.0, 0.2, 0.0),
                (0.0, -0.2, 0.0),
                (0.0, 0.0, 0.5),
                (0.0, 0.0, -0.5),
            ],
        )

    def test_lock_from_walking_stops_then_blocks(self):
        robot = self.motion_robot(mode=2)
        with self.assertRaises(RobotError) as cm:
            robot.state("lock")
        self.assertEqual(cm.exception.code, "lock_from_walking_blocked")
        self.assertEqual(robot._client.calls, [("MoveCommand", (0.0, 0.0, 0.0))])

    def test_unlock_from_damping_changes_mode(self):
        robot = self.motion_robot(mode=0)
        result = robot.state("unlock")
        self.assertEqual(result["state"], "unlock")
        self.assertEqual(result["robot"]["mode_id"], 2)
        self.assertIn(("ChangeMode", "kWalking"), robot._client.calls)

    def test_lion_state_enters_prepare(self):
        robot = self.motion_robot(mode=2)
        result = robot.state("lion")
        self.assertEqual(result["state"], "lion")
        self.assertEqual(result["robot"]["body_id"], 13)
        self.assertIn(("LionDancePrepare", (True,)), robot._client.calls)

    def test_lock_from_prepare_changes_mode(self):
        robot = self.motion_robot(mode=1)
        result = robot.state("lock")
        self.assertEqual(result["state"], "lock")
        self.assertEqual(robot._client.calls, [("ChangeMode", "kDamping")])

    def test_get_up_calls_sdk(self):
        robot = self.motion_robot(mode=0)
        robot.action("get-up")
        self.assertEqual(robot._client.calls, [("GetUp", ())])

    def test_wave_uses_hand_open(self):
        robot = self.motion_robot(mode=2)
        robot.action("wave")
        self.assertEqual(robot._client.calls, [("MoveCommand", (0.0, 0.0, 0.0)), ("WaveHand", (0,))])

    def test_unknown_action(self):
        robot = self.motion_robot(mode=2)
        with self.assertRaises(RobotError) as cm:
            robot.action("dance-1")
        self.assertEqual(cm.exception.code, "unknown_action")


class LionDanceTest(unittest.TestCase):
    def lion_robot(self) -> Robot:
        return Robot(make_cfg(safe_mode=False), allow_motion=True, client=FakeClient(mode=2))

    def test_prepare_enters_pose(self):
        robot = self.lion_robot()
        robot.action("lion-prepare")
        self.assertEqual(
            robot._client.calls,
            [("MoveCommand", (0.0, 0.0, 0.0)), ("LionDancePrepare", (True,))],
        )
        self.assertEqual(robot._lion_phase, "prepare")

    def test_walk_requires_prepare(self):
        robot = self.lion_robot()
        with self.assertRaises(RobotError) as cm:
            robot.action("lion-walk")
        self.assertEqual(cm.exception.code, "state_not_allowed")
        self.assertEqual(robot._client.calls, [("MoveCommand", (0.0, 0.0, 0.0))])

    def test_walk_after_prepare(self):
        robot = self.lion_robot()
        robot.action("lion-prepare")
        robot.action("lion-walk")
        self.assertIn(("LionDanceMove", (True,)), robot._client.calls)
        self.assertEqual(robot._lion_phase, "move")

    def test_show_uses_dance_ids(self):
        robot = self.lion_robot()
        robot.action("lion-prepare")
        robot.action("lion-show-1")
        self.assertIn(("LionDanceStart", (1,)), robot._client.calls)
        robot.action("lion-prepare")
        robot.action("lion-show-2")
        self.assertIn(("LionDanceStart", (2,)), robot._client.calls)

    def test_show_requires_prepare(self):
        robot = self.lion_robot()
        with self.assertRaises(RobotError) as cm:
            robot.action("lion-show-1")
        self.assertEqual(cm.exception.code, "state_not_allowed")

    def test_stop_exits_show_but_not_walk(self):
        show = self.lion_robot()
        show.action("lion-prepare")
        show.action("lion-show-1")
        show._client.calls.clear()
        show.stop()
        self.assertIn(("LionDanceMove", (False,)), show._client.calls)
        self.assertIn(("LionDancePrepare", (False,)), show._client.calls)

        walk = self.lion_robot()
        walk.action("lion-prepare")
        walk.action("lion-walk")
        walk._client.calls.clear()
        walk.stop()
        self.assertNotIn(("LionDanceMove", (False,)), walk._client.calls)
        self.assertNotIn(("LionDancePrepare", (False,)), walk._client.calls)
        # 关键：停走不能取消 handshake/wave，否则 motion 会把 fallback
        # HumanlikeGait 判为“动作全停”，退出舞狮行走。
        called = [c[0] for c in walk._client.calls]
        self.assertNotIn("Handshake", called)
        self.assertNotIn("WaveHand", called)

    def test_resume_lion_walk_after_show(self):
        robot = self.lion_robot()
        robot.action("lion-prepare")
        robot.action("lion-show-1")
        robot._client.calls.clear()
        # 表演自然结束：body 可能已是 HumanlikeGait；直接重挂，绝不能先 prepare
        robot._client.body = 12
        result = robot.resume_lion_walk()
        self.assertTrue(result["resumed"])
        self.assertIn(("LionDanceMove", (True,)), robot._client.calls)
        self.assertNotIn(("LionDancePrepare", (True,)), robot._client.calls)
        self.assertEqual(robot.lion_phase, "move")

    def test_resume_lion_walk_refuses_when_body_is_amp(self):
        robot = self.lion_robot()
        robot.action("lion-prepare")
        robot.action("lion-show-1")
        robot._client.calls.clear()

        def refuse(start):
            raise RuntimeError("Invalid task type for AMPGaitBodyControl")

        robot._client.LionDanceMove = refuse
        with self.assertRaises(Exception) as ctx:
            robot.resume_lion_walk()
        self.assertEqual(getattr(ctx.exception, "code", ""), "lion_resume_failed")
        self.assertNotIn(("LionDancePrepare", (True,)), robot._client.calls)
        self.assertEqual(robot.lion_phase, "show")

    def test_resume_requires_show_phase(self):
        robot = self.lion_robot()
        robot.action("lion-prepare")
        result = robot.resume_lion_walk()
        self.assertFalse(result["resumed"])
        self.assertEqual(result["reason"], "not_in_show")


class FakeFeeder:
    """替身：不碰 ROS，只记录调用。"""

    def __init__(self) -> None:
        self.calls = []

    def ensure(self) -> None:
        self.calls.append(("ensure",))

    def feed(self, seconds: float, power: float) -> None:
        self.calls.append(("feed", seconds, power))


class SoccerKickTest(unittest.TestCase):
    def soccer_robot(self, mode: int) -> Robot:
        robot = Robot(make_cfg(safe_mode=False), allow_motion=True, client=FakeClient(mode=mode))
        robot.connect()
        robot._kick_feeder = FakeFeeder()
        return robot

    def test_soccer_from_walking_changes_mode(self):
        robot = self.soccer_robot(mode=2)
        result = robot.state("soccer")
        self.assertEqual(result["state"], "soccer")
        self.assertEqual(result["robot"]["mode_id"], 4)
        self.assertIn(("ChangeMode", "kSoccer"), robot._client.calls)

    def test_soccer_rejected_from_damping(self):
        robot = self.soccer_robot(mode=0)
        with self.assertRaises(RobotError) as cm:
            robot.state("soccer")
        self.assertEqual(cm.exception.code, "state_not_allowed")
        self.assertEqual(robot._client.calls, [])

    def test_kick_rejected_outside_soccer(self):
        robot = self.soccer_robot(mode=2)
        with self.assertRaises(RobotError) as cm:
            robot.action("kick")
        self.assertEqual(cm.exception.code, "state_not_allowed")

    def test_kick_feeds_ball_then_visual_kick(self):
        robot = self.soccer_robot(mode=4)
        robot.action("kick")
        feeds = [c for c in robot._kick_feeder.calls if c[0] == "feed"]
        self.assertEqual([(f[1], f[2]) for f in feeds], [(0.4, 0.5), (3.5, 0.5)])
        self.assertIn(("VisualKick", (True,)), robot._client.calls)
        self.assertIn(("VisualKick", (False,)), robot._client.calls)

    def test_power_kick_uses_full_power(self):
        robot = self.soccer_robot(mode=4)
        robot.action("power-kick")
        feeds = [c for c in robot._kick_feeder.calls if c[0] == "feed"]
        self.assertEqual([(f[1], f[2]) for f in feeds], [(0.4, 1.0), (3.5, 1.0)])


if __name__ == "__main__":
    unittest.main()


class FakeHeadReader:
    """替身：返回固定头姿，不碰 ROS。"""

    def __init__(self, pitch=None, yaw=None) -> None:
        self.pitch = pitch
        self.yaw = yaw
        self.refreshed = 0

    def refresh(self, seconds: float = 0.4):
        self.refreshed += 1
        return self.pitch, self.yaw


class HeadControlTest(unittest.TestCase):
    def head_robot(self, mode: int = 4, safe_mode: bool = False, pitch=0.0, yaw=0.5) -> Robot:
        robot = Robot(make_cfg(safe_mode=safe_mode), allow_motion=True, client=FakeClient(mode=mode))
        robot.connect()
        robot._head_reader = FakeHeadReader(pitch=pitch, yaw=yaw)
        return robot

    def test_head_moves_pitch_and_keeps_yaw(self):
        robot = self.head_robot()
        result = robot.head(0.5)
        self.assertEqual(result["head"]["pitch"], 0.5)
        self.assertEqual(result["head"]["yaw"], 0.5)
        # 0.5 rad / 0.5 rad/s -> 1000 ms
        self.assertEqual(result["head"]["duration_ms"], 1000)
        self.assertIn(("RotateHeadWithTime", (0.5, 0.5, 1000)), robot._client.calls)
        self.assertEqual(robot._head_reader.refreshed, 1)

    def test_head_up_is_negative_and_clamped(self):
        robot = self.head_robot(pitch=0.2)
        result = robot.head(-0.30)  # 低于限位 -0.2967，应夹住
        self.assertEqual(result["head"]["pitch"], -0.297)
        self.assertIn(("RotateHeadWithTime", (-0.2967, 0.5, 993)), robot._client.calls)

    def test_head_rejected_while_damping(self):
        robot = self.head_robot(mode=0)
        with self.assertRaises(RobotError) as cm:
            robot.head(0.2)
        self.assertEqual(cm.exception.code, "state_not_allowed")
        self.assertEqual(robot._client.calls, [])

    def test_head_clamped_out_of_range(self):
        robot = self.head_robot()
        result = robot.head(1.2)
        self.assertEqual(result["head"]["pitch"], 0.75)
        self.assertEqual(len(robot._client.calls), 1)

    def test_head_rejected_not_a_number(self):
        robot = self.head_robot()
        with self.assertRaises(RobotError) as cm:
            robot.head("tilt")
        self.assertEqual(cm.exception.code, "bad_pitch")
