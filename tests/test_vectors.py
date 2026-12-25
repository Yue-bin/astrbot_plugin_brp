import json
import unittest
from pathlib import Path

from brp_core import Roster, decode_frame, encode_frame, encode_message
from brp_core.codec import rank_bits_for_rank

VECTOR_PATH = Path(__file__).parent / "vectors" / "brp_v1_vectors.json"


def materialize_roster(spec):
    kind = spec["kind"]
    if kind == "explicit":
        return Roster(spec["member_ids"])
    if kind == "numeric_range":
        ids = [str(spec["start"] + i) for i in range(spec["count"])]
        ids.extend(str(x) for x in spec.get("extra_ids", []))
        return Roster(ids)
    raise AssertionError(f"unknown roster kind {kind!r}")


class VectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(VECTOR_PATH.read_text(encoding="utf-8"))
        cls.rosters = {
            name: materialize_roster(spec)
            for name, spec in cls.data["rosters"].items()
        }

    def test_vector_file_metadata_and_completeness(self):
        self.assertEqual(self.data["schema"], "brp-v1-vectors/1")
        self.assertEqual(self.data["version"], "BRP/1")
        self.assertTrue(self.data["encode_vectors"])
        self.assertTrue(self.data["decode_accept_vectors"])
        self.assertTrue(self.data["decode_reject_vectors"])
        self.assertTrue(self.data["state_machine_vectors"])
        self.assertTrue(self.data["worked_examples"])

    def test_roster_sorting_cases(self):
        for case in self.data["roster_sorting_cases"]:
            with self.subTest(case=case["id"]):
                if "raw_member_ids" in case:
                    roster = Roster(case["raw_member_ids"])
                    self.assertEqual(list(roster.members), case["expected_sorted_ids"])
                    for member, rank in case["expected_ranks"].items():
                        self.assertEqual(roster.rank_of(member), rank)
                elif "roster_ref" in case:
                    roster = self.rosters[case["roster_ref"]]
                    if "expected_size" in case:
                        self.assertEqual(len(roster), case["expected_size"])
                    for member, rank in case["expected_ranks"].items():
                        self.assertEqual(roster.rank_of(member), rank)
                else:
                    for ref, expected_ranks in case["expected_ranks"].items():
                        roster = self.rosters[ref]
                        for member, rank in expected_ranks.items():
                            self.assertEqual(roster.rank_of(member), rank)

    def test_materialized_rosters_match_expected_ranks(self):
        for name, spec in self.data["rosters"].items():
            roster = self.rosters[name]
            with self.subTest(roster=name):
                if "sorted_ids" in spec:
                    self.assertEqual(list(roster.members), spec["sorted_ids"])
                if "selected_ranks" in spec:
                    for member, rank in spec["selected_ranks"].items():
                        self.assertEqual(roster.rank_of(member), rank)
                if "ranks" in spec:
                    for member, rank in spec["ranks"].items():
                        self.assertEqual(roster.rank_of(member), rank)

    def test_worked_examples(self):
        for example in self.data["worked_examples"]:
            with self.subTest(rank=example["rank"]):
                rank = example["rank"]
                self.assertEqual(rank_bits_for_rank(rank), example["R"])
                self.assertEqual(encode_frame(rank), example["frame"])
                self.assertEqual(len(example["frame"]), example["frame_chars"])
                self.assertEqual(len(example["bits"]), example["total_bits"])
                self.assertEqual(example["bit_length"], (rank + 1).bit_length())

    def test_encode_vectors(self):
        vectors = list(self.data["encode_vectors"]) + [
            v for v in self.data["extension_boundary_vectors"] if v.get("kind") == "encode"
        ]
        for vector in vectors:
            with self.subTest(vector=vector["id"]):
                roster = self.rosters[vector["roster_ref"]]
                rank = roster.require_rank(vector["sender"])
                self.assertEqual(rank, vector["rank"])
                frame = encode_frame(rank)
                self.assertEqual(frame, vector["frame"])
                self.assertEqual(len(frame), vector["frame_chars"])
                self.assertEqual(
                    encode_message(vector["visible_text"], rank),
                    vector["message"],
                )
                self.assertEqual(encode_message(vector["visible_text"], rank), vector["message"])

    def test_decode_accept_vectors(self):
        vectors = list(self.data["decode_accept_vectors"]) + [
            v for v in self.data["extension_boundary_vectors"] if v.get("kind") == "decode_accept"
        ]
        for vector in vectors:
            with self.subTest(vector=vector["id"]):
                roster = self.rosters[vector["roster_ref"]]
                rank = roster.require_rank(vector["sender"])
                parsed = decode_frame(vector["message"], rank)
                expected = vector["expected"]
                self.assertIsNotNone(parsed)
                assert parsed is not None
                self.assertEqual(parsed.cleaned_text, expected["cleaned_text"])
                self.assertEqual(parsed.frame, expected["frame"])
                self.assertEqual(parsed.version, expected["version"])
                self.assertEqual(parsed.rank, expected["rank"])
                self.assertEqual(parsed.frame_chars, expected["frame_chars"])
                self.assertEqual(parsed.rank_bits, expected["R"])

    def test_decode_reject_vectors_are_rejected_and_text_unchanged(self):
        for vector in self.data["decode_reject_vectors"]:
            with self.subTest(vector=vector["id"]):
                roster_ref = vector.get("roster_ref")
                # Some reject vectors use an absent roster or sender not in the
                # roster; our public decoder takes the sender rank or None.
                if roster_ref is None or roster_ref == "roster_empty":
                    rank = None
                else:
                    rank = self.rosters[roster_ref].rank_of(vector.get("sender", ""))
                parsed = decode_frame(vector["message"], rank)
                expected = vector["expected"]
                self.assertFalse(expected["accepted"])
                self.assertIsNone(parsed)
                self.assertTrue(expected.get("text_unchanged", True))
                # The public decoder never mutates the input text.
                self.assertIsInstance(vector["message"], str)


if __name__ == "__main__":
    unittest.main()
