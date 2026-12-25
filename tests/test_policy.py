import unittest

from brp_core import encode_frame, has_visible_text
from brp_astrbot.policy import (
    IncomingAction,
    build_ack_text,
    build_system_note,
    choose_incoming_action,
)


class IncomingActionTests(unittest.TestCase):
    def test_non_quiet_allows(self):
        for woken in (False, True):
            for ack in (False, True):
                self.assertEqual(
                    choose_incoming_action(
                        quiet=False, ack_pending=ack, woken=woken, llm_available=woken
                    ),
                    IncomingAction.ALLOW,
                )

    def test_quiet_without_ack_suppresses(self):
        for woken in (False, True):
            self.assertEqual(
                choose_incoming_action(
                    quiet=True, ack_pending=False, woken=woken, llm_available=woken
                ),
                IncomingAction.SUPPRESS,
            )

    def test_quiet_with_ack_uses_grace_only_when_llm_can_run(self):
        self.assertEqual(
            choose_incoming_action(
                quiet=True, ack_pending=True, woken=True, llm_available=True
            ),
            IncomingAction.GRACE_ACK,
        )
        self.assertEqual(
            choose_incoming_action(
                quiet=True, ack_pending=True, woken=False, llm_available=False
            ),
            IncomingAction.DIRECT_ACK,
        )
        self.assertEqual(
            choose_incoming_action(
                quiet=True, ack_pending=True, woken=True, llm_available=False
            ),
            IncomingAction.DIRECT_ACK,
        )
        self.assertEqual(
            choose_incoming_action(
                quiet=True, ack_pending=True, woken=False, llm_available=True
            ),
            IncomingAction.DIRECT_ACK,
        )


class AckTextTests(unittest.TestCase):
    def test_ack_text_attaches_suffix_after_visible_fallback(self):
        suffix = " " + encode_frame(1)
        text = build_ack_text("收到，先结束。", suffix)
        self.assertEqual(text, "收到，先结束。" + suffix)
        self.assertTrue(has_visible_text(text[: -len(suffix)]))
        self.assertTrue(text.endswith(suffix))

    def test_empty_fallback_still_produces_visible_text(self):
        suffix = " " + encode_frame(1)
        for fallback in ("", "   ", "\u200b"):
            with self.subTest(fallback=repr(fallback)):
                text = build_ack_text(fallback, suffix)
                self.assertTrue(text.endswith(suffix))
                prefix = text[: -len(suffix)]
                self.assertTrue(has_visible_text(prefix))


class SystemNoteTests(unittest.TestCase):
    def test_system_note_keeps_configured_text(self):
        prompt = "对方已被识别为 bot；请自然收尾。"
        note = build_system_note(prompt)
        self.assertIn(prompt, note)
        self.assertTrue(note.strip())


if __name__ == "__main__":
    unittest.main()


import json
import os
import tempfile
from pathlib import Path

from brp_astrbot.policy import (
    DEFAULT_ACK_FALLBACK_TEXT,
    DEFAULT_GRACE_SYSTEM_PROMPT,
    KNOWN_BOTS_KEY,
    KnownBotStore,
    build_brp_config,
    load_adapter_settings,
    resolve_known_bots_path,
)
from brp_core import BRPConfig


class KnownBotStoreTests(unittest.TestCase):
    def test_missing_file_starts_empty_and_add_save_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "known_bots.json"
            store = KnownBotStore(path)
            self.assertEqual(store.list(), [])
            self.assertFalse(store.is_known("1001"))
            self.assertTrue(store.add("1001"))
            self.assertFalse(store.add("1001"))
            self.assertTrue(store.dirty)
            self.assertTrue(store.save())
            self.assertFalse(store.dirty)
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {KNOWN_BOTS_KEY: ["1001"]},
            )
            reloaded = KnownBotStore(path)
            self.assertTrue(reloaded.is_known(1001))
            self.assertEqual(reloaded.list(), ["1001"])

    def test_manual_edit_is_detected_by_mtime_size_inode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "known_bots.json"
            path.write_text('{"known_bots": ["1", "2"]}', encoding="utf-8")
            store = KnownBotStore(path)
            self.assertEqual(store.list(), ["1", "2"])
            # Rewrite with a different length so even coarse mtime cannot hide it.
            path.write_text('{"known_bots": ["3"]}', encoding="utf-8")
            self.assertTrue(store.reload_if_changed())
            self.assertEqual(store.list(), ["3"])
            self.assertFalse(store.is_known("2"))
            # Same content+stat: no redundant reload.
            self.assertFalse(store.reload_if_changed())

    def test_accepts_top_level_array_and_integers_but_writes_object(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "known_bots.json"
            path.write_text('["101", 102, " 103 "]', encoding="utf-8")
            store = KnownBotStore(path)
            self.assertEqual(store.list(), ["101", "102", "103"])
            store.remove("102")
            self.assertTrue(store.save())
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {KNOWN_BOTS_KEY: ["101", "103"]},
            )

    def test_set_and_remove_dirty_tracking(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = KnownBotStore(Path(tmp) / "known_bots.json", initial=["9", "8"])
            self.assertEqual(store.list(), ["8", "9"])
            self.assertFalse(store.set(["9", "8"]))
            self.assertFalse(store.dirty)
            self.assertTrue(store.set(["1", "2"]))
            self.assertTrue(store.dirty)
            self.assertTrue(store.remove("1"))
            self.assertFalse(store.remove("1"))
            self.assertEqual(store.list(), ["2"])

    def test_corrupt_json_is_backed_up_not_silently_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "known_bots.json"
            path.write_text("{broken json", encoding="utf-8")
            errors = []
            store = KnownBotStore(path, on_error=errors.append)
            self.assertTrue(store.corrupt)
            self.assertEqual(store.list(), [])
            self.assertIsNotNone(store.backup_path)
            self.assertTrue(store.backup_path.exists())
            self.assertEqual(store.backup_path.read_text(encoding="utf-8"), "{broken json")
            # Original remains untouched until a successful save.
            self.assertEqual(path.read_text(encoding="utf-8"), "{broken json")
            self.assertTrue(store.add("7"))
            self.assertTrue(store.save())
            self.assertFalse(store.corrupt)
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {KNOWN_BOTS_KEY: ["7"]},
            )
            self.assertEqual(store.backup_path.read_text(encoding="utf-8"), "{broken json")
            self.assertTrue(errors)

    def test_deleted_file_clears_list_on_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "known_bots.json"
            path.write_text('{"known_bots": ["1"]}', encoding="utf-8")
            store = KnownBotStore(path)
            self.assertEqual(store.list(), ["1"])
            path.unlink()
            self.assertTrue(store.reload_if_changed())
            self.assertEqual(store.list(), [])


class AdapterSettingsTests(unittest.TestCase):
    def test_defaults_and_enabled(self):
        settings = load_adapter_settings({})
        self.assertTrue(settings.enabled)
        self.assertEqual(settings.ack_fallback_text, DEFAULT_ACK_FALLBACK_TEXT)
        self.assertEqual(settings.grace_system_prompt, DEFAULT_GRACE_SYSTEM_PROMPT)
        self.assertEqual(settings.known_bots_file, "known_bots.json")
        self.assertEqual(settings.brp.n_rounds, 3)
        self.assertFalse(load_adapter_settings({"enabled": False}).enabled)

    def test_invalid_fields_fall_back_individually_with_warning(self):
        warnings = []
        settings = load_adapter_settings(
            {
                "enabled": True,
                "n_rounds": 4,
                "retry_count": -1,
                "peer_recent_seconds": 60,
                "human_streak_threshold": 0,
                "quiet_ttl_seconds": "3600",
                "min_rank_bits": 7,
                "ack_fallback_text": "\u200b",
                "grace_system_prompt": " ",
                "known_bots_file": "custom.json",
            },
            warn=warnings.append,
        )
        self.assertEqual(settings.brp.n_rounds, 4)
        self.assertEqual(settings.brp.retry_count, 2)
        self.assertEqual(settings.brp.peer_recent_seconds, 60)
        self.assertEqual(settings.brp.human_streak_threshold, 10)
        self.assertEqual(settings.brp.quiet_ttl_seconds, 3600)
        self.assertEqual(settings.brp.min_rank_bits, 6)
        self.assertEqual(settings.ack_fallback_text, DEFAULT_ACK_FALLBACK_TEXT)
        self.assertEqual(settings.grace_system_prompt, DEFAULT_GRACE_SYSTEM_PROMPT)
        self.assertEqual(settings.known_bots_file, "custom.json")
        self.assertTrue(warnings)

    def test_resolve_known_bots_path(self):
        self.assertEqual(
            resolve_known_bots_path("known_bots.json", "/tmp/data"),
            Path("/tmp/data/known_bots.json"),
        )
        self.assertEqual(
            resolve_known_bots_path("/var/lib/brp.json", "/tmp/data"),
            Path("/var/lib/brp.json"),
        )
        self.assertEqual(
            resolve_known_bots_path("", "/tmp/data"),
            Path("/tmp/data/known_bots.json"),
        )

    def test_build_brp_config_uses_defaults_for_missing_and_non_mapping(self):
        self.assertEqual(build_brp_config(None), BRPConfig())
        self.assertEqual(build_brp_config({}), BRPConfig())
        self.assertEqual(build_brp_config({"n_rounds": 5}).n_rounds, 5)
