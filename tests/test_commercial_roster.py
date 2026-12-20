"""The daily commercial roster: pool, waiting line, and the 4 AM change."""
from datetime import datetime
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from commercial_roster import CommercialRoster, roster_day

ADS = [f'ad-{n:02d}.mp4' for n in range(83)]
NIGHT = datetime(2026, 12, 19, 22, 0)


class RosterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, 'commercial_roster.json')

    def roster(self, seed=1):
        return CommercialRoster(self.path, rng=random.Random(seed))

    def started(self, files=ADS, size=16, seed=1):
        roster = self.roster(seed)
        roster.sync(files, size, NIGHT)
        return roster

    def play(self, roster, counts):
        for path, n in counts.items():
            for _ in range(n):
                roster.note_played(path)

    def test_day_runs_from_4am_to_4am(self):
        self.assertEqual(roster_day(datetime(2026, 12, 20, 1, 30)), roster_day(NIGHT))
        self.assertEqual(roster_day(datetime(2026, 12, 20, 3, 59)), roster_day(NIGHT))
        self.assertNotEqual(roster_day(datetime(2026, 12, 20, 4, 0)), roster_day(NIGHT))

    def test_first_pool_is_random_and_the_rest_wait_in_line(self):
        roster = self.started()
        self.assertEqual(len(roster.pool), 16)
        self.assertEqual(len(roster.waiting), 67)
        self.assertEqual(set(roster.pool) | set(roster.waiting), set(ADS))
        self.assertNotEqual(roster.pool, ADS[:16])
        other = CommercialRoster(os.path.join(self.tmp.name, 'other.json'), rng=random.Random(2))
        other.sync(ADS, 16, NIGHT)
        self.assertNotEqual(other.pool, roster.pool)

    def test_breaks_pick_different_commercials_from_the_pool_at_random(self):
        roster = self.started()
        seen = set()
        for _ in range(200):
            picks = roster.pick(3)
            self.assertEqual(len(set(picks)), 3)
            self.assertTrue(set(picks) <= set(roster.pool))
            seen.update(picks)
        self.assertEqual(seen, set(roster.pool))
        self.assertEqual(len(roster.pick(99)), 16)
        self.assertEqual(roster.pick(0), [])

    def test_pool_holds_all_day_however_much_plays(self):
        roster = self.started()
        pool = list(roster.pool)
        self.play(roster, {p: 5 for p in pool})
        for when in (datetime(2026, 12, 19, 23, 59), datetime(2026, 12, 20, 1, 30), datetime(2026, 12, 20, 3, 59)):
            self.assertIsNone(roster.sync(ADS, 16, when))
        self.assertEqual(roster.pool, pool)

    def test_no_plays_means_no_change_after_4am(self):
        roster = self.started()
        pool = list(roster.pool)
        self.assertIsNone(roster.sync(ADS, 16, datetime(2026, 12, 20, 4, 0)))
        self.assertEqual(roster.pool, pool)

    def test_change_after_4am_swaps_played_commercials_first_in_first_out(self):
        roster = self.started()
        pool, waiting = list(roster.pool), list(roster.waiting)
        self.play(roster, {pool[0]: 6, pool[1]: 4, pool[2]: 2, pool[3]: 1})
        removed, added = roster.sync(ADS, 16, datetime(2026, 12, 20, 4, 0))
        self.assertIn(len(removed), (1, 2))
        self.assertTrue(set(removed) <= {pool[0], pool[1]})  # Top half of the 4 that played.
        self.assertEqual(added, waiting[:len(removed)])
        self.assertEqual(roster.waiting[-len(removed):], removed)
        self.assertEqual(len(roster.pool), 16)
        self.assertEqual(roster.plays, {})
        self.assertIsNone(roster.sync(ADS, 16, datetime(2026, 12, 20, 23, 0)))  # Once per day.

    def test_many_missed_days_change_only_once(self):
        roster = self.started()
        self.play(roster, {roster.pool[0]: 1})
        before = list(roster.pool)
        removed, _ = roster.sync(ADS, 16, datetime(2026, 12, 27, 20, 0))
        self.assertEqual(len(set(before) - set(roster.pool)), len(removed))

    def test_choose_removals_rules(self):
        roster = self.started()
        a, b, c, d, e = roster.pool[:5]
        roster.plays = {a: 3}
        self.assertEqual(roster.choose_removals(1), [a])
        self.assertEqual(roster.choose_removals(2), [a])        # Only one played: just that one.
        roster.plays = {a: 3, b: 1}
        self.assertEqual(sorted(roster.choose_removals(2)), sorted([a, b]))
        self.assertEqual(roster.choose_removals(1), [a])        # Top half of 2 is the most played.
        roster.plays = {a: 9, b: 7, c: 5, d: 3, e: 1}
        for _ in range(100):
            picks = roster.choose_removals(2)
            self.assertEqual(len(picks), 2)
            self.assertTrue(set(picks) <= {a, b, c})             # ceil(5 / 2) = 3 most played.

    def test_ties_at_the_cut_are_broken_at_random(self):
        roster = self.started()
        a, b, c, d = roster.pool[:4]
        roster.plays = {a: 5, b: 3, c: 3, d: 1}
        chosen = set()
        for _ in range(200):
            picks = roster.choose_removals(2)
            self.assertIn(a, picks)
            chosen.update(picks)
        self.assertEqual(chosen, {a, b, c})

    def test_unplayed_commercials_never_leave(self):
        for seed in range(30):  # Whether i is 1 or 2, only the one that aired leaves.
            roster = CommercialRoster(os.path.join(self.tmp.name, f'r{seed}.json'), rng=random.Random(seed))
            roster.sync(ADS, 16, NIGHT)
            aired, unaired = roster.pool[0], roster.pool[1:]
            roster.note_played(aired)
            removed, _ = roster.sync(ADS, 16, datetime(2026, 12, 20, 5, 0))
            self.assertEqual(removed, [aired])
            self.assertTrue(set(unaired) <= set(roster.pool))

    def test_new_files_go_to_the_front_and_missing_files_are_replaced(self):
        roster = self.started(files=ADS[:40])
        gone = roster.pool[0]
        files = [p for p in ADS[:40] if p != gone] + ['new-1.mp4', 'new-2.mp4']
        roster.sync(files, 16, NIGHT)
        self.assertNotIn(gone, roster.pool + roster.waiting)
        self.assertIn(roster.pool[-1], ('new-1.mp4', 'new-2.mp4'))  # Refilled from the front.
        self.assertIn(roster.waiting[0], ('new-1.mp4', 'new-2.mp4'))

    def test_pool_size_setting_grows_and_shrinks_the_pool(self):
        roster = self.started()
        roster.sync(ADS, 20, NIGHT)
        self.assertEqual(len(roster.pool), 20)
        roster.sync(ADS, 10, NIGHT)
        self.assertEqual(len(roster.pool), 10)
        self.assertEqual(len(roster.pool) + len(roster.waiting), 83)

    def test_small_library_airs_everything_and_never_changes(self):
        roster = self.started(files=ADS[:9])
        self.assertEqual(sorted(roster.pool), sorted(ADS[:9]))
        self.play(roster, {roster.pool[0]: 3})
        self.assertIsNone(roster.sync(ADS[:9], 16, datetime(2026, 12, 20, 5, 0)))

    def test_state_survives_restarts_and_bad_files_are_safe(self):
        roster = self.started()
        self.play(roster, {roster.pool[0]: 2, 'not-in-pool.mp4': 1})
        reloaded = self.roster(seed=99)
        self.assertEqual(reloaded.pool, roster.pool)
        self.assertEqual(reloaded.waiting, roster.waiting)
        self.assertEqual(reloaded.plays, {roster.pool[0]: 2})
        self.assertEqual(reloaded.day, roster.day)
        with open(self.path, 'w', encoding='utf-8') as handle:
            handle.write('{broken')
        self.assertEqual(self.roster().pool, [])
        with open(self.path, 'w', encoding='utf-8') as handle:
            json.dump({'pool': 'nope', 'plays': [], 'day': 'never'}, handle)
        fresh = self.roster()
        self.assertEqual(fresh.sync(ADS, 16, NIGHT), None)
        self.assertEqual(len(fresh.pool), 16)


if __name__ == '__main__':
    unittest.main()
