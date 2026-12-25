import unittest

from brp_core.codec import (
    DELIMITER,
    FRAME_SYMBOLS,
    ParsedFrame,
    decode_frame,
    encode_frame,
    encode_message,
    frame_chars_for_rank,
    has_frame_candidate,
    has_visible_text,
    rank_bits_for_rank,
)


class CodecFrameTests(unittest.TestCase):
    def test_rank_bit_widths_and_frame_lengths(self):
        # R = smallest even >= max(6, bit_length(rank + 1))
        cases = {
            0: (6, 4),
            1: (6, 4),
            62: (6, 4),
            63: (8, 5),
            64: (8, 5),
            127: (8, 5),
            128: (8, 5),
            255: (10, 6),
            512: (10, 6),
            1023: (12, 7),
            1024: (12, 7),
            2999: (12, 7),
        }
        for rank, (bits, chars) in cases.items():
            with self.subTest(rank=rank):
                self.assertEqual(rank_bits_for_rank(rank), bits)
                self.assertEqual(frame_chars_for_rank(rank), chars)

    def test_rank_zero_literal_frame(self):
        # version 01, rank+1 = 1 in 6 bits => 000001
        # 01 00 00 01 => ZWNJ ZWSP ZWSP ZWNJ
        self.assertEqual(
            encode_frame(0),
            "\u200c\u200b\u200b\u200c",
        )

    def test_rank_62_literal_frame(self):
        # rank+1 = 63 => 111111; 01 11 11 11 => ZWNJ WJ WJ WJ
        self.assertEqual(encode_frame(62), "\u200c\u2060\u2060\u2060")

    def test_rank_63_literal_frame(self):
        # R = 8, rank+1 = 64 => 01000000; 01 01 00 00 00
        self.assertEqual(
            encode_frame(63),
            "\u200c\u200c\u200b\u200b\u200b",
        )

    def test_rank_2999_literal_frame(self):
        # R = 12, rank+1 = 3000 => 101110111000
        # version 01 => 01 10 11 10 11 10 00
        self.assertEqual(
            encode_frame(2999),
            "\u200c\u200d\u2060\u200d\u2060\u200d\u200b",
        )

    def test_visible_message_has_single_space_delimiter(self):
        self.assertEqual(
            encode_message("你好", 0),
            "你好 " + encode_frame(0),
        )
        self.assertEqual(DELIMITER, " ")

    def test_encode_requires_visible_text(self):
        for bad in ("", " ", "\u200b", "\u200b\u200c", " \u3164\u2800"):
            with self.subTest(bad=repr(bad)):
                self.assertFalse(has_visible_text(bad))
                with self.assertRaises(ValueError):
                    encode_message(bad, 0)

    def test_has_visible_text(self):
        self.assertTrue(has_visible_text("你好"))
        self.assertTrue(has_visible_text("🙂"))
        self.assertTrue(has_visible_text("a \u200b"))
        self.assertFalse(has_visible_text(" \n\t\u200b\u2060\u3164\u2800"))


class CodecDecodeTests(unittest.TestCase):
    def test_decode_roundtrip_literals(self):
        for rank, visible in ((0, "收到"), (62, "好"), (63, "ok"), (2999, "hello")):
            with self.subTest(rank=rank):
                text = encode_message(visible, rank)
                parsed = decode_frame(text, rank)
                self.assertIsInstance(parsed, ParsedFrame)
                assert parsed is not None
                self.assertEqual(parsed.rank, rank)
                self.assertEqual(parsed.version, 1)
                self.assertEqual(parsed.cleaned_text, visible)
                self.assertEqual(parsed.frame, encode_frame(rank))
                self.assertTrue(has_frame_candidate(text))

    def test_decode_accepts_extra_trailing_spaces_before_delimiter(self):
        # The delimiter is the single U+0020 immediately before the frame.
        # Additional spaces stay part of the visible text.
        text = "hello  " + encode_frame(0)
        parsed = decode_frame(text, 0)
        assert parsed is not None
        self.assertEqual(parsed.cleaned_text, "hello ")

    def test_rejects_bad_delimiter(self):
        frame = encode_frame(0)
        for text in (
            "你好" + frame,
            "你好\u00a0" + frame,
            "你好.x" + frame,
        ):
            with self.subTest(text=repr(text)):
                self.assertIsNone(decode_frame(text, 0))

    def test_rejects_missing_visible_text(self):
        frame = encode_frame(0)
        for text in (" " + frame, "" + frame, "\u200b \u200b" + frame):
            with self.subTest(text=repr(text)):
                self.assertIsNone(decode_frame(text, 0))

    def test_rejects_extra_characters_or_hidden_symbols_after_frame(self):
        frame = encode_frame(0)
        for suffix in ("x", "\u200b", "\u200c", "\u2060", " ", "\n"):
            with self.subTest(suffix=repr(suffix)):
                self.assertIsNone(decode_frame("你好 " + frame + suffix, 0))

    def test_rejects_wrong_length(self):
        frame = encode_frame(0)
        for hidden in (frame[:-1], frame + "\u200b"):
            with self.subTest(hidden=len(hidden)):
                self.assertIsNone(decode_frame("你好 " + hidden, 0))

    def test_rejects_wrong_version(self):
        # version 00 with rank 0 bits 000001 => 00 00 00 01
        bad = "\u200b\u200b\u200b\u200c"
        self.assertIsNone(decode_frame("你好 " + bad, 0))
        # version 10 with rank 0 bits: 10 00 00 01 => ZWJ ZWSP ZWSP ZWNJ
        bad = "\u200d\u200b\u200b\u200c"
        self.assertIsNone(decode_frame("你好 " + bad, 0))

    def test_rejects_copied_frame_from_another_sender(self):
        # A human (rank 3) copies rank 0's frame in the same group.
        copied = encode_message("你好", 0)
        self.assertIsNone(decode_frame(copied, 3))

    def test_rejects_cross_group_copied_frame_when_rank_differs(self):
        # Cross-group is explicitly not guaranteed; a frame encoded for rank 0
        # won't validate for rank 1. (If ranks coincide, acceptance is allowed.)
        copied = encode_message("你好", 0)
        self.assertIsNone(decode_frame(copied, 1))

    def test_rejects_same_length_frame_for_different_rank(self):
        # rank 0 and rank 1 both use 4 chars; the bits still differ.
        text = encode_message("你好", 0)
        self.assertIsNone(decode_frame(text, 1))

    def test_rejects_unknown_sender_rank(self):
        text = encode_message("你好", 0)
        self.assertIsNone(decode_frame(text, None))

    def test_rejects_other_invisible_suffix(self):
        # Other invisible characters are not part of the alphabet and must not
        # be consumed as a frame.
        text = "你好 " + encode_frame(0) + "\ufeff"
        self.assertIsNone(decode_frame(text, 0))
        self.assertFalse(has_frame_candidate(text))

    def test_frame_at_middle_is_not_parsed(self):
        frame = encode_frame(0)
        text = "你好 " + frame + "，后面还有可见文字"
        self.assertIsNone(decode_frame(text, 0))
        self.assertFalse(has_frame_candidate(text))


if __name__ == "__main__":
    unittest.main()
