import unittest

from brp_core import BRPConfig, BRPCore, OutgoingRole, Roster, RosterError, decode_frame
from brp_core.codec import encode_frame, encode_message


GROUP = "g1"


class HookCapture:
    def __init__(self):
        self.events = []

    def __call__(self, transition):
        self.events.append(transition)


def make_core(self_id="A", **kwargs):
    hook = HookCapture()
    config = BRPConfig(**kwargs) if kwargs else BRPConfig()
    return BRPCore(self_id, config=config, quiet_hook=hook), hook


class ConfigTests(unittest.TestCase):
    def test_defaults_match_design(self):
        config = BRPConfig()
        self.assertEqual(config.n_rounds, 3)
        self.assertEqual(config.retry_count, 2)
        self.assertEqual(config.peer_recent_seconds, 300.0)
        self.assertEqual(config.human_streak_threshold, 10)
        self.assertEqual(config.quiet_ttl_seconds, 3600.0)
        self.assertEqual(config.min_rank_bits, 6)
        self.assertEqual(config.version, 1)

    def test_from_mapping_and_validation(self):
        config = BRPConfig.from_mapping(
            {
                "n_rounds": 2,
                "retry_count": 1,
                "peer_recent_seconds": 60,
                "human_streak_threshold": 5,
                "quiet_ttl_seconds": 120,
            }
        )
        self.assertEqual(config.n_rounds, 2)
        self.assertEqual(config.retry_count, 1)
        self.assertEqual(config.quiet_ttl_seconds, 120.0)
        with self.assertRaises(ValueError):
            BRPConfig(n_rounds=0)
        with self.assertRaises(ValueError):
            BRPConfig(human_streak_threshold=0)
        with self.assertRaises(ValueError):
            BRPConfig(quiet_ttl_seconds=0)
        with self.assertRaises(ValueError):
            BRPConfig(min_rank_bits=5)


class BroadcastTriggerTests(unittest.TestCase):
    def test_initial_after_n_auto_replies_then_two_retries_then_stop(self):
        core, hook = make_core()
        roster = Roster(["A", "B"])
        now = 1000.0

        # 前 N 条自动回复不带帧；下一条携带初始广播。
        for i in range(3):
            self.assertIsNone(core.outgoing_intent(GROUP, "B", now + i))
            core.note_auto_reply(GROUP, "B", now + i)
        self.assertEqual(core.outgoing_intent(GROUP, "B", now + 3), OutgoingRole.INITIAL)

        initial = core.plan_outgoing(GROUP, "B", now + 3, roster)
        assert initial is not None
        self.assertEqual(initial.role, OutgoingRole.INITIAL)
        self.assertEqual(initial.frame, encode_frame(0))
        self.assertEqual(initial.suffix, " " + encode_frame(0))
        self.assertEqual(initial.local_rank, 0)
        core.commit_outgoing(initial, now + 3)
        self.assertEqual(core.auto_reply_count(GROUP, "B"), 4)
        self.assertTrue(core.is_awaiting_ack(GROUP, "B"))

        # 后续正常回复依次携带重试 1 与重试 2（配置为 2）。
        self.assertEqual(core.outgoing_intent(GROUP, "B", now + 4), OutgoingRole.RETRY)
        retry1 = core.plan_outgoing(GROUP, "B", now + 4, roster)
        assert retry1 is not None
        self.assertEqual(retry1.role, OutgoingRole.RETRY)
        core.commit_outgoing(retry1, now + 4)
        self.assertEqual(core.broadcast_attempts(GROUP, "B"), 2)

        self.assertEqual(core.outgoing_intent(GROUP, "B", now + 5), OutgoingRole.RETRY)
        retry2 = core.plan_outgoing(GROUP, "B", now + 5, roster)
        assert retry2 is not None
        core.commit_outgoing(retry2, now + 5)
        self.assertEqual(core.broadcast_attempts(GROUP, "B"), 3)

        # 重试预算用尽：继续正常聊天，不再带帧。
        self.assertIsNone(core.outgoing_intent(GROUP, "B", now + 6))
        core.note_auto_reply(GROUP, "B", now + 6)
        self.assertIsNone(core.outgoing_intent(GROUP, "B", now + 7))
        # 未收到 ACK，因此没有 quiet/钩子事件。
        self.assertEqual(hook.events, [])

    def test_no_frame_without_visible_text(self):
        core, _ = make_core()
        roster = Roster(["A", "B"])
        for i in range(3):
            core.note_auto_reply(GROUP, "B", i)
        self.assertEqual(core.outgoing_intent(GROUP, "B", 5), OutgoingRole.INITIAL)
        self.assertIsNone(core.plan_outgoing(GROUP, "B", 5, roster, has_visible_text=False))
        # 未提交任何状态：下一次可见回复仍会触发初始广播。
        self.assertEqual(core.outgoing_intent(GROUP, "B", 6), OutgoingRole.INITIAL)
        plan = core.plan_outgoing(GROUP, "B", 6, roster, has_visible_text=True)
        self.assertIsNotNone(plan)

    def test_identity_rank_must_exist_in_roster(self):
        core, _ = make_core()
        for i in range(3):
            core.note_auto_reply(GROUP, "B", i)
        with self.assertRaises(RosterError):
            core.plan_outgoing(GROUP, "B", 5, Roster(["B", "C"]))

    def test_auto_replies_edging_retry_no_more_than_configured(self):
        core, _ = make_core(retry_count=0)
        roster = Roster(["A", "B"])
        for i in range(3):
            core.note_auto_reply(GROUP, "B", i)
        plan = core.plan_outgoing(GROUP, "B", 5, roster)
        assert plan is not None
        core.commit_outgoing(plan, 5)
        self.assertIsNone(core.outgoing_intent(GROUP, "B", 6))


class AckFlowTests(unittest.TestCase):
    def test_recent_peer_acks_and_both_enter_quiet(self):
        a, a_hook = make_core("A")
        b, b_hook = make_core("B")
        roster = Roster(["A", "B"])

        # A 回复 B 三次；B 最近也回复过 A。
        for i in range(3):
            a.note_auto_reply(GROUP, "B", 100 + i)
        b.note_auto_reply(GROUP, "A", 101)
        initial = a.plan_outgoing(GROUP, "B", 110, roster)
        assert initial is not None
        a.commit_outgoing(initial, 110)
        a_text = encode_message("还在吗", 0)

        # B 验证 A 的广播，进入 quiet 并必须回 ACK。
        b_in = b.handle_incoming(GROUP, "A", a_text, roster, 111)
        self.assertIsNotNone(b_in.frame)
        self.assertEqual(b_in.cleaned_text, "还在吗")
        self.assertTrue(b_in.quiet)
        self.assertTrue(b_in.ack_pending)
        self.assertEqual([e.active for e in b_hook.events], [True])
        self.assertTrue(b_hook.events[0].ack_pending)
        self.assertTrue(b.is_known_bot("A"))

        b_ack = b.plan_outgoing(GROUP, "A", 112, roster)
        assert b_ack is not None
        self.assertEqual(b_ack.role, OutgoingRole.ACK)
        self.assertEqual(b_ack.frame, encode_frame(1))
        b.commit_outgoing(b_ack, 112)
        self.assertFalse(b.pending_ack(GROUP, "A"))
        self.assertTrue(b.is_quiet(GROUP, "A"))
        self.assertIsNone(b.outgoing_intent(GROUP, "A", 113))
        ack_text = encode_message("收到", 1)

        # A 收到 B 的 ACK/广播，进入 quiet 且无需再回 ACK。
        a_in = a.handle_incoming(GROUP, "B", ack_text, roster, 113)
        self.assertIsNotNone(a_in.frame)
        self.assertTrue(a_in.quiet)
        self.assertFalse(a_in.ack_pending)
        self.assertEqual([(e.active, e.reason, e.ack_pending) for e in a_hook.events], [(True, "peer_broadcast", False)])
        self.assertFalse(a.is_awaiting_ack(GROUP, "B"))
        self.assertIsNone(a.outgoing_intent(GROUP, "B", 114))

    def test_ineligible_broadcast_does_not_create_peer_state(self):
        # B 既未最近回复过 A，也未处于 awaiting_ack：仅记录 known-bot，
        # 不创建/改变 peer 状态（与规范 §8.4 一致）。
        core, _ = make_core("B")
        roster = Roster(["A", "B"])
        result = core.handle_incoming(GROUP, "A", encode_message("hi", 0), roster, 10.0)
        self.assertIsNotNone(result.frame)
        self.assertTrue(result.known_bot)
        self.assertFalse(result.quiet)
        self.assertEqual(core.peer_snapshot(GROUP, "A"), {})

    def test_non_recent_peer_only_recorded_no_quiet_no_ack(self):
        b, hook = make_core("B")
        roster = Roster(["A", "B"])
        b.note_auto_reply(GROUP, "A", 100)
        text = encode_message("hello", 0)
        result = b.handle_incoming(GROUP, "A", text, roster, 401)
        self.assertIsNotNone(result.frame)
        self.assertTrue(result.known_bot)
        self.assertTrue(result.newly_known)
        self.assertFalse(result.quiet)
        self.assertFalse(result.ack_pending)
        self.assertTrue(b.is_known_bot("A"))
        self.assertEqual(hook.events, [])
        self.assertIsNone(b.outgoing_intent(GROUP, "A", 402))

    def test_waiting_sender_accepts_late_ack_beyond_recent_window(self):
        # A 已广播并等待 ACK；即使 B 的回复慢于 T=300s，A 仍应停止。
        a, a_hook = make_core("A")
        roster = Roster(["A", "B"])
        for i in range(3):
            a.note_auto_reply(GROUP, "B", 100 + i)
        initial = a.plan_outgoing(GROUP, "B", 110, roster)
        assert initial is not None
        a.commit_outgoing(initial, 110)
        # 301 秒后 B 的广播到达；A 已广播并等待 ACK，不只是 recent。
        result = a.handle_incoming(GROUP, "B", encode_message("ack", 1), roster, 411)
        self.assertIsNotNone(result.frame)
        self.assertTrue(result.quiet)
        self.assertFalse(result.ack_pending)
        self.assertEqual([(e.active, e.reason) for e in a_hook.events], [(True, "peer_broadcast")])

    def test_recent_window_exact_boundary(self):
        # T=300 秒：300 秒算 recent，301 秒不算。
        core, hook = make_core("B")
        roster = Roster(["A", "B"])
        core.note_auto_reply(GROUP, "A", 100)
        exact = core.handle_incoming(GROUP, "A", encode_message("a", 0), roster, 400)
        self.assertTrue(exact.quiet)
        self.assertTrue(exact.ack_pending)
        self.assertTrue(hook.events[-1].active)

        core2, hook2 = make_core("B")
        core2.note_auto_reply(GROUP, "A", 100)
        late = core2.handle_incoming(GROUP, "A", encode_message("a", 0), roster, 401)
        self.assertFalse(late.quiet)
        self.assertFalse(late.ack_pending)
        self.assertTrue(late.newly_known)
        self.assertEqual(hook2.events, [])

    def test_n_count_does_not_reset_by_elapsed_time(self):
        core, _ = make_core()
        for t in (0.0, 1.0, 2.0):
            core.note_auto_reply(GROUP, "B", t)
        self.assertEqual(core.outgoing_intent(GROUP, "B", 10_000_000.0), OutgoingRole.INITIAL)

    def test_simultaneous_broadcast_has_no_pending_ack(self):
        a, _ = make_core("A")
        b, a_hook = make_core("B")
        roster = Roster(["A", "B"])
        for core, peer, t in ((a, "B", 10), (b, "A", 10)):
            for i in range(3):
                core.note_auto_reply(GROUP, peer, t + i)
            core.commit_outgoing(core.plan_outgoing(GROUP, peer, t + 4, roster), t + 4)
        # 双方都已广播；各自收到对方的帧。
        a_in = a.handle_incoming(GROUP, "B", encode_message("b", 1), roster, 20)
        b_in = b.handle_incoming(GROUP, "A", encode_message("a", 0), roster, 20)
        self.assertTrue(a_in.quiet and not a_in.ack_pending)
        self.assertTrue(b_in.quiet and not b_in.ack_pending)
        self.assertIsNone(a.outgoing_intent(GROUP, "B", 21))
        self.assertIsNone(b.outgoing_intent(GROUP, "A", 21))
        self.assertEqual([e.active for e in a_hook.events], [True])


class HumanStreakAndKnownBotTests(unittest.TestCase):
    def _mark_known(self, core, roster, sender="B", rank=1, now=10.0, sentence="I am a bot"):
        result = core.handle_incoming(GROUP, sender, sentence + " " + encode_frame(rank), roster, now)
        self.assertTrue(result.known_bot)
        return result

    def test_ten_unknown_messages_trigger_human_reset_and_clear_n(self):
        core, hook = make_core("A")
        roster = Roster(["A", "B", "C"])
        self._mark_known(core, roster)
        for i in range(3):
            core.note_auto_reply(GROUP, "B", 20 + i)
        self.assertEqual(core.auto_reply_count(GROUP, "B"), 3)
        for i in range(9):
            result = core.handle_incoming(GROUP, "C", f"complaint {i}", roster, 30 + i)
            self.assertFalse(result.human_reset)
        self.assertEqual(core.auto_reply_count(GROUP, "B"), 3)
        result = core.handle_incoming(GROUP, "C", "complaint 10", roster, 40)
        self.assertTrue(result.human_reset)
        self.assertEqual(core.auto_reply_count(GROUP, "B"), 0)
        self.assertIsNone(core.outgoing_intent(GROUP, "B", 41))
        self.assertTrue(core.is_known_bot("B"))
        self.assertEqual(hook.events, [])

    def test_known_bot_message_breaks_human_streak(self):
        core, _ = make_core("A")
        roster = Roster(["A", "B", "C"])
        self._mark_known(core, roster)
        for i in range(6):
            core.handle_incoming(GROUP, "C", f"h{i}", roster, 100 + i)
        # 其他 known-bot（无帧）打断人类连击。
        result = core.handle_incoming(GROUP, "B", "beep", roster, 107)
        self.assertFalse(result.human_reset)
        self.assertTrue(result.known_bot)
        for i in range(9):
            core.handle_incoming(GROUP, "C", f"h2-{i}", roster, 108 + i)
        result = core.handle_incoming(GROUP, "C", "h2-10", roster, 120)
        self.assertTrue(result.human_reset)

    def test_self_message_is_not_counted_or_classified_human(self):
        core, _ = make_core("A")
        roster = Roster(["A", "B", "C"])
        for i in range(12):
            result = core.handle_incoming(GROUP, "A", f"my own reply {i}", roster, i)
            self.assertFalse(result.human_reset)
        # 自身消息之后，未知人类消息仍只算 1 连击。
        for i in range(9):
            result = core.handle_incoming(GROUP, "C", f"human {i}", roster, 100 + i)
            self.assertFalse(result.human_reset)
        result = core.handle_incoming(GROUP, "C", "human last", roster, 200)
        self.assertTrue(result.human_reset)


class QuietLifecycleTests(unittest.TestCase):
    def _quiet_core(self):
        core, hook = make_core("A")
        roster = Roster(["A", "B", "C"])
        core.note_auto_reply(GROUP, "B", 100)
        result = core.handle_incoming(GROUP, "B", encode_message("from B", 1), roster, 110)
        self.assertTrue(result.quiet)
        self.assertTrue(result.ack_pending)
        return core, hook, roster

    def test_entering_quiet_resets_preexisting_human_streak(self):
        core, hook = make_core("A")
        roster = Roster(["A", "B", "C"])
        core.note_auto_reply(GROUP, "B", 100)
        # quiet 前 9 条人类消息：不足以触发重置。
        for i in range(9):
            result = core.handle_incoming(GROUP, "C", f"pre-{i}", roster, 101 + i)
            self.assertFalse(result.human_reset)
        self.assertFalse(core.is_quiet(GROUP, "B"))
        # B 的帧到达时 A 最近自动回复过；quiet 于 110 开始，
        # 进入 quiet 前的既有连击必须清零。
        result = core.handle_incoming(GROUP, "B", encode_message("hi", 1), roster, 110)
        self.assertTrue(result.quiet)
        self.assertTrue(result.ack_pending)
        for i in range(9):
            result = core.handle_incoming(GROUP, "C", f"post-{i}", roster, 111 + i)
            self.assertFalse(result.human_reset)
        self.assertTrue(core.is_quiet(GROUP, "B"))
        result = core.handle_incoming(GROUP, "C", "post-last", roster, 121)
        self.assertTrue(result.human_reset)
        self.assertFalse(core.is_quiet(GROUP, "B"))

    def test_entering_quiet_clears_human_streak(self):
        core, hook, roster = self._quiet_core()
        # 110 进入 quiet；其后的 9 条人类消息不应触发重置。
        for i in range(9):
            result = core.handle_incoming(GROUP, "C", f"h{i}", roster, 111 + i)
            self.assertFalse(result.human_reset)
        result = core.handle_incoming(GROUP, "C", "h10", roster, 121)
        self.assertTrue(result.human_reset)
        self.assertFalse(core.is_quiet(GROUP, "B"))
        self.assertEqual([(e.active, e.reason) for e in hook.events], [(True, "peer_broadcast"), (False, "human_reset")])

    def test_ttl_exact_boundary_exits_quiet_and_clears_everything(self):
        core, hook, _ = self._quiet_core()
        self.assertEqual(hook.events[-1].active, True)
        # 规划并提交 ACK；仍然保持 quiet。
        roster = Roster(["A", "B", "C"])
        ack = core.plan_outgoing(GROUP, "B", 112, roster)
        assert ack is not None
        core.commit_outgoing(ack, 112)
        self.assertFalse(core.pending_ack(GROUP, "B"))
        self.assertTrue(core.is_quiet(GROUP, "B"))

        self.assertEqual(core.tick(110 + 3599), ())
        self.assertTrue(core.is_quiet(GROUP, "B"))
        transitions = core.tick(110 + 3600)
        self.assertEqual([(t.active, t.reason) for t in transitions], [(False, "ttl")])
        self.assertFalse(core.is_quiet(GROUP, "B"))
        self.assertFalse(core.is_awaiting_ack(GROUP, "B"))
        self.assertEqual(core.auto_reply_count(GROUP, "B"), 0)
        self.assertTrue(core.is_known_bot("B"))

    def test_human_messages_break_on_known_bot_even_in_quiet(self):
        core, _, roster = self._quiet_core()
        for i in range(9):
            result = core.handle_incoming(GROUP, "C", f"h{i}", roster, 120 + i)
            self.assertFalse(result.human_reset)
        # known-bot 的普通消息（无需合法帧）打断人类连击。
        result = core.handle_incoming(GROUP, "B", "bot noise", roster, 130)
        self.assertFalse(result.human_reset)
        for i in range(9):
            result = core.handle_incoming(GROUP, "C", f"h2-{i}", roster, 131 + i)
            self.assertFalse(result.human_reset)
        self.assertTrue(core.is_quiet(GROUP, "B"))
        result = core.handle_incoming(GROUP, "C", "h2-last", roster, 145)
        self.assertTrue(result.human_reset)
        self.assertFalse(core.is_quiet(GROUP, "B"))

    def test_ttl_expiry_of_one_peer_resets_all_quiet_peers_in_group(self):
        core, hook = make_core("A")
        roster = Roster(["A", "B", "C"])
        core.note_auto_reply(GROUP, "B", 100)
        core.note_auto_reply(GROUP, "C", 101)
        b_in = core.handle_incoming(GROUP, "B", encode_message("b", 1), roster, 110)
        c_in = core.handle_incoming(GROUP, "C", encode_message("c", 2), roster, 120)
        self.assertTrue(b_in.quiet)
        self.assertTrue(c_in.quiet)
        self.assertTrue(core.is_quiet(GROUP, "B"))
        self.assertTrue(core.is_quiet(GROUP, "C"))
        # B 的 quiet（110 开始）于 3710 到期；C 的（120 开始）本应
        # 到 3720 才到期，但组规则会清除所有 quiet。
        transitions = core.tick(110 + 3600)
        self.assertEqual([(t.peer_id, t.active, t.reason) for t in transitions], [("B", False, "ttl"), ("C", False, "ttl")])
        self.assertFalse(core.is_quiet(GROUP, "B"))
        self.assertFalse(core.is_quiet(GROUP, "C"))
        self.assertFalse(core.pending_ack(GROUP, "B"))
        self.assertFalse(core.pending_ack(GROUP, "C"))

    def test_quiet_hook_exception_does_not_break_core_state(self):
        events = []

        def raising_hook(transition):
            events.append((transition.active, transition.reason))
            raise RuntimeError("hook boom")

        core = BRPCore("A", quiet_hook=raising_hook)
        roster = Roster(["A", "B"])
        core.note_auto_reply(GROUP, "B", 100)
        result = core.handle_incoming(GROUP, "B", encode_message("hi", 1), roster, 110)
        self.assertTrue(result.quiet)
        self.assertTrue(core.is_quiet(GROUP, "B"))
        self.assertEqual(events, [(True, "peer_broadcast")])

        transitions = core.tick(110 + 3600)
        self.assertEqual([(t.active, t.reason) for t in transitions], [(False, "ttl")])
        self.assertFalse(core.is_quiet(GROUP, "B"))
        self.assertEqual(events, [(True, "peer_broadcast"), (False, "ttl")])

    def test_known_bot_cache_management(self):
        core, _ = make_core("A")
        core.set_known_bots(["X", "Y"])
        self.assertEqual(core.known_bots, frozenset({"X", "Y"}))
        core.add_known_bot("Z")
        core.remove_known_bot("X")
        self.assertTrue(core.is_known_bot("Z"))
        self.assertFalse(core.is_known_bot("X"))
        # 自身不会隐式进入 known-bots。
        self.assertFalse(core.is_known_bot("A"))

    def test_cross_group_rank_reuse_is_not_guaranteed(self):
        # 群 1 中 rank 0 的帧复制到群 2，而该群人类恰好也是 rank 0：
        # rank 相同时会被接受（已记录边界），但不保证。
        text = encode_message("hello", 0)
        self.assertIsNotNone(decode_frame(text, 0))
        # 若接收方 rank 不同，则确定性拒绝。
        self.assertIsNone(decode_frame(text, 1))


if __name__ == "__main__":
    unittest.main()
