import unittest

from brp_core import BRPConfig, BRPCore, Roster, decode_frame
from brp_core.codec import FRAME_SYMBOLS, encode_frame, encode_message

from tests.helpers_sim import GROUP, SimBot, run_loop, strip_frame


class TwoBotHandshakeTests(unittest.TestCase):
    def test_n_based_loop_ends_with_mutual_ack(self):
        hooks_a, hooks_b = [], []
        roster = Roster(["A", "B"])
        a = SimBot.create("A", roster, hooks=hooks_a)
        b = SimBot.create("B", roster, hooks=hooks_b)

        messages, _ = run_loop(a, b)

        # A 在第 4 条自动回复上带初始帧；B 的 ACK 是第 2 个、也是最后一个帧。
        framed = [(sender, text) for sender, text, _ in messages if any(c in FRAME_SYMBOLS for c in text)]
        self.assertEqual([sender for sender, _ in framed], ["A", "B"])
        self.assertIn(encode_frame(0), framed[0][1])
        self.assertIn(encode_frame(1), framed[1][1])

        self.assertTrue(a.core.is_quiet(GROUP, "B"))
        self.assertTrue(b.core.is_quiet(GROUP, "A"))
        self.assertFalse(a.core.pending_ack(GROUP, "B"))
        self.assertFalse(b.core.pending_ack(GROUP, "A"))
        self.assertEqual(a.core.auto_reply_count(GROUP, "B"), 4)
        self.assertEqual(b.core.auto_reply_count(GROUP, "A"), 4)
        self.assertEqual(a.core.broadcast_attempts(GROUP, "B"), 1)
        self.assertEqual(b.core.broadcast_attempts(GROUP, "A"), 1)
        self.assertTrue(a.core.is_known_bot("B"))
        self.assertTrue(b.core.is_known_bot("A"))

        self.assertEqual([(e.active, e.reason) for e in hooks_a], [(True, "peer_broadcast")])
        self.assertEqual([(e.active, e.reason) for e in hooks_b], [(True, "peer_broadcast")])
        # B 的入站 ACK 不需要再回复；拿到 B 的 ACK 后 A 也没有下一帧。
        self.assertEqual(len(messages), 8)
        # 入站时 LLM 看到的正文已剥离帧。
        self.assertTrue(all(not any(c in FRAME_SYMBOLS for c in text) for text in a.cleaned_received))
        self.assertTrue(all(not any(c in FRAME_SYMBOLS for c in text) for text in b.cleaned_received))
        self.assertTrue(any("收到" in text for text in a.cleaned_received))

    def test_retry_recovers_after_stale_roster(self):
        # 真实群成员排序：0 < A < B。A rank=1，B rank=2。
        real = Roster(["0", "A", "B"])
        # B 的旧名单缺少 "0"，rank(A) 会错位，导致 A 的初始帧验证失败。
        stale = Roster(["A", "B"])
        a = SimBot.create("A", real)
        b = SimBot.create("B", stale, hooks=[])

        # 模拟 A 已有 3 次自动回复、B 最近回复过 A。
        for t in (1.0, 2.0, 3.0):
            a.core.note_auto_reply(GROUP, "B", t)
        b.core.note_auto_reply(GROUP, "A", 10.0)

        initial = a.emit_reply("B", "A 的初始", 100.0)
        assert initial is not None
        self.assertIn(encode_frame(1), initial)
        result = b.receive("A", initial, 100.0)
        # B 用旧名单，验证失败；A 尚未被 B 识别为 bot。
        self.assertIsNone(result.frame)
        self.assertFalse(result.known_bot)
        self.assertFalse(b.core.is_quiet(GROUP, "A"))

        # B 正常回复（未达到 N），A 收到后带第 1 次重试。
        normal = b.emit_reply("A", "B 的普通回复", 101.0)
        assert normal is not None
        self.assertNotIn(encode_frame(1), normal)
        self.assertNotIn(encode_frame(0), normal)
        a.receive("B", normal, 102.0)

        # B 刷新名单；A 的下一条正常回复带重试帧。
        b.roster = real
        retry = a.emit_reply("B", "A 的重试", 103.0)
        assert retry is not None
        self.assertIn(encode_frame(1), retry)
        self.assertEqual(a.core.broadcast_attempts(GROUP, "B"), 2)
        result = b.receive("A", retry, 103.0)
        self.assertIsNotNone(result.frame)
        self.assertTrue(result.quiet)
        self.assertTrue(result.ack_pending)
        self.assertTrue(b.core.is_known_bot("A"))

        ack = b.emit_reply("A", "收到，先结束。", 104.0)
        assert ack is not None
        self.assertIn(encode_frame(2), ack)
        result = a.receive("B", ack, 105.0)
        self.assertIsNotNone(result.frame)
        self.assertTrue(result.quiet)
        self.assertFalse(result.ack_pending)
        self.assertTrue(a.core.is_known_bot("B"))
        self.assertFalse(a.core.pending_ack(GROUP, "B"))
        self.assertFalse(b.core.pending_ack(GROUP, "A"))
        self.assertEqual(a.core.broadcast_attempts(GROUP, "B"), 2)

    def test_drop_retry_frame_recovery(self):
        real = Roster(["A", "B"])
        a = SimBot.create("A", real)
        b = SimBot.create("B", real)
        for t in (1.0, 2.0, 3.0):
            a.core.note_auto_reply(GROUP, "B", t)
        b.core.note_auto_reply(GROUP, "A", 10.0)

        initial = a.emit_reply("B", "A 的初始", 100.0)
        assert initial is not None
        # 模拟帧在平台侧丢失：仍保留可见正文和分隔空格。
        stripped = strip_frame(initial)
        self.assertNotIn(encode_frame(0), stripped)
        result = b.receive("A", stripped, 100.0)
        self.assertIsNone(result.frame)

        normal = b.emit_reply("A", "B 的普通回复", 101.0)
        assert normal is not None
        a.receive("B", normal, 102.0)
        retry = a.emit_reply("B", "A 的重试", 103.0)
        assert retry is not None
        result = b.receive("A", retry, 103.0)
        self.assertIsNotNone(result.frame)
        ack = b.emit_reply("A", "收到，先结束。", 104.0)
        assert ack is not None
        result = a.receive("B", ack, 105.0)
        self.assertTrue(a.core.is_quiet(GROUP, "B"))
        self.assertTrue(b.core.is_quiet(GROUP, "A"))


class ResetAndTtlTests(unittest.TestCase):
    def _handshake(self):
        hooks_a, hooks_b = [], []
        roster = Roster(["A", "B", "H"])
        a = SimBot.create("A", roster, hooks=hooks_a)
        b = SimBot.create("B", roster, hooks=hooks_b)
        run_loop(a, b)
        self.assertTrue(a.core.is_quiet(GROUP, "B"))
        self.assertTrue(b.core.is_quiet(GROUP, "A"))
        return a, b, hooks_a, hooks_b, roster

    def test_ten_consecutive_human_messages_reset_quiet_then_new_loop(self):
        a, b, hooks_a, hooks_b, roster = self._handshake()
        for i in range(9):
            a.receive("H", f"抱怨 {i}", 500.0 + i)
            b.receive("H", f"抱怨 {i}", 500.0 + i)
        self.assertTrue(a.core.is_quiet(GROUP, "B"))
        self.assertTrue(b.core.is_quiet(GROUP, "A"))
        a.receive("H", "第十条", 510.0)
        b.receive("H", "第十条", 510.0)
        self.assertFalse(a.core.is_quiet(GROUP, "B"))
        self.assertFalse(b.core.is_quiet(GROUP, "A"))
        self.assertTrue(a.core.is_known_bot("B"))
        self.assertTrue(b.core.is_known_bot("A"))
        self.assertEqual(
            [(e.active, e.reason) for e in hooks_a],
            [(True, "peer_broadcast"), (False, "human_reset")],
        )
        self.assertEqual(
            [(e.active, e.reason) for e in hooks_b],
            [(True, "peer_broadcast"), (False, "human_reset")],
        )
        # 新纪元：清零后重新累计 N，再次握手。
        messages, _ = run_loop(a, b, start_time=600.0)
        self.assertTrue(a.core.is_quiet(GROUP, "B"))
        self.assertTrue(b.core.is_quiet(GROUP, "A"))
        self.assertEqual(
            [(e.active, e.reason) for e in hooks_a][-1],
            (True, "peer_broadcast"),
        )
        self.assertGreaterEqual(len(messages), 8)

    def test_known_bot_breaks_human_sequence_even_after_quiet(self):
        a, b, hooks_a, hooks_b, roster = self._handshake()
        for i in range(9):
            a.receive("H", f"h{i}", 500.0 + i)
        # 一个已知 bot 的普通进入消息打断人类连击（对两个 bot 都重置）。
        a.receive("B", "bot noise", 510.0)
        b.receive("A", "bot noise", 510.0)
        for i in range(9):
            a.receive("H", f"h2-{i}", 511.0 + i)
            b.receive("H", f"h2-{i}", 511.0 + i)
        self.assertTrue(a.core.is_quiet(GROUP, "B"))
        self.assertTrue(b.core.is_quiet(GROUP, "A"))
        self.assertFalse(any(e.active is False for e in hooks_a))
        a.receive("H", "last", 525.0)
        b.receive("H", "last", 525.0)
        self.assertFalse(a.core.is_quiet(GROUP, "B"))
        self.assertFalse(b.core.is_quiet(GROUP, "A"))

    def test_ttl_expiry_clears_quiet_and_keeps_known_bots(self):
        a, b, hooks_a, hooks_b, _ = self._handshake()
        started = a.core.peer_snapshot(GROUP, "B")["quiet_started_at"]
        assert started is not None
        self.assertEqual(a.core.tick(started + 3599), ())
        self.assertTrue(a.core.is_quiet(GROUP, "B"))
        transitions = a.core.tick(started + 3600)
        self.assertEqual([(t.active, t.reason) for t in transitions], [(False, "ttl")])
        b_transitions = b.core.tick(started + 3600)
        self.assertEqual([(t.active, t.reason) for t in b_transitions], [(False, "ttl")])
        self.assertFalse(a.core.is_quiet(GROUP, "B"))
        self.assertFalse(b.core.is_quiet(GROUP, "A"))
        self.assertTrue(a.core.is_known_bot("B"))
        self.assertTrue(b.core.is_known_bot("A"))


class HumanCopyAndCrossGroupTests(unittest.TestCase):
    def test_human_replay_is_rejected_and_self_mark_accepts(self):
        roster = Roster(["A", "B", "H"])
        b = SimBot.create("B", roster)
        # A rank=0；H rank=2。H 复读 A 的帧：按 H 的 rank 验证失败。
        copied = encode_message("我学 A 说话", 0)
        result = b.receive("H", copied, 100.0)
        self.assertIsNone(result.frame)
        self.assertFalse(result.known_bot)
        self.assertFalse(result.quiet)

        # H 用自己 rank 自标：可接受（安全边界：自标接受）。
        self_mark = encode_message("我自己标记", 2)
        result = b.receive("H", self_mark, 101.0)
        self.assertIsNotNone(result.frame)
        self.assertTrue(result.known_bot)
        self.assertTrue(result.known_bot and result.newly_known)

    def test_cross_group_copy_is_not_guaranteed(self):
        roster = Roster(["A", "B"])
        b = SimBot.create("B", roster)
        # A (rank 0) 在另一个群的帧被 rank 0 的人类抄进本群：同 rank 时可被接受。
        result = b.receive("A", encode_message("跨群复制", 0), 100.0)
        self.assertIsNotNone(result.frame)


if __name__ == "__main__":
    unittest.main()
