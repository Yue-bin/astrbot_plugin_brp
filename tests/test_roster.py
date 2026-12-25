import unittest

from brp_core.roster import Roster


class RosterTests(unittest.TestCase):
    def test_numeric_ids_sort_numerically_and_non_numeric_after(self):
        roster = Roster(["100", "20", "abc", "3", "007"])
        self.assertEqual(
            roster.members,
            ("3", "007", "20", "100", "abc"),
        )
        self.assertEqual(roster.rank_of("3"), 0)
        self.assertEqual(roster.rank_of("007"), 1)
        self.assertEqual(roster.rank_of("20"), 2)
        self.assertEqual(roster.rank_of("abc"), 4)

    def test_deduplicates_and_normalizes_ids(self):
        roster = Roster([100, "100", "101", " 101 "])
        self.assertEqual(roster.members, ("100", "101"))
        self.assertEqual(roster.rank_of(101), 1)

    def test_missing_member(self):
        roster = Roster(["1", "2"])
        self.assertIsNone(roster.rank_of("3"))
        self.assertNotIn("3", roster)
        self.assertIn("2", roster)
        self.assertEqual(len(roster), 2)

    def test_rank_is_stable_and_requires_same_roster(self):
        left = Roster(["5", "2", "9"])
        right = Roster(["2", "5", "9", "12"])
        self.assertEqual(left.rank_of("5"), 1)
        self.assertEqual(right.rank_of("5"), 1)
        # Adding a larger ID does not shift earlier ranks.
        self.assertEqual(left.rank_of("9"), 2)
        self.assertEqual(right.rank_of("9"), 2)
        # Adding a smaller ID does shift.
        self.assertNotEqual(left.rank_of("9"), Roster(["1", "2", "5", "9"]).rank_of("9"))


if __name__ == "__main__":
    unittest.main()
