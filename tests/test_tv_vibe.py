"""TV Vibe breaks: interlude > commercials > interlude > bump between shows."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from test_playback_regressions import APP  # noqa: F401  (creates the QApplication)
from test_auto_show import AutoShowWindow
from main import MainWindow
from playlist_manager import PlaylistManager
from tv_vibe import commercial_cap, commercials_for_episode, plan_break

MIN = 60


class BreakRuleTests(unittest.TestCase):
    def test_commercials_by_last_episode_length(self):
        cases = [(None, 0), (0, 0), (9 * MIN + 59, 0), (10 * MIN, 1), (24 * MIN + 59, 1),
                 (25 * MIN, 2), (40 * MIN, 2), (40 * MIN + 1, 3), (90 * MIN, 3)]
        for seconds, expected in cases:
            self.assertEqual(commercials_for_episode(seconds), expected, seconds)

    def test_commercial_cap_by_library_size(self):
        cases = [(0, 0), (1, 1), (5, 1), (6, 2), (8, 2), (9, 3), (40, 3)]
        for files, expected in cases:
            self.assertEqual(commercial_cap(files), expected, files)

    def test_break_shapes(self):
        long_episode = 45 * MIN
        self.assertEqual(plan_break(last_episode_seconds=long_episode, commercial_files=12),
                         ['interlude', 'commercial', 'commercial', 'commercial', 'interlude', 'bump'])
        self.assertEqual(plan_break(last_episode_seconds=long_episode, commercial_files=7),
                         ['interlude', 'commercial', 'commercial', 'interlude', 'bump'])
        self.assertEqual(plan_break(last_episode_seconds=long_episode, commercial_files=3),
                         ['interlude', 'commercial', 'interlude', 'bump'])
        self.assertEqual(plan_break(last_episode_seconds=22 * MIN, commercial_files=12),
                         ['interlude', 'commercial', 'interlude', 'bump'])
        # Under 10 minutes, no files, first show of the session: one interlude.
        self.assertEqual(plan_break(last_episode_seconds=8 * MIN, commercial_files=12), ['interlude', 'bump'])
        self.assertEqual(plan_break(last_episode_seconds=long_episode, commercial_files=0), ['interlude', 'bump'])
        self.assertEqual(plan_break(last_episode_seconds=long_episode, commercial_files=12, after_episode=False),
                         ['interlude', 'bump'])

    def test_excluded_parts_are_left_out(self):
        base = dict(last_episode_seconds=30 * MIN, commercial_files=12)
        self.assertEqual(plan_break(**base, include_commercials=False), ['interlude', 'bump'])
        self.assertEqual(plan_break(**base, include_bumps=False),
                         ['interlude', 'commercial', 'commercial', 'interlude'])
        self.assertEqual(plan_break(**base, include_interludes=False), ['commercial', 'commercial', 'bump'])
        self.assertEqual(plan_break(**base, include_interludes=False, include_bumps=False,
                                    include_commercials=False), [])
        self.assertEqual(plan_break(**base, skip_first_interlude=True),
                         ['commercial', 'commercial', 'interlude', 'bump'])


class CommercialRotationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = os.path.join(self.tmp.name, 'commercials')
        os.makedirs(os.path.join(self.folder, 'nested'))
        for name in ('a.mp4', 'b.mkv', 'c.avi', 'nested/d.mp4', 'notes.txt', 'cover.jpg'):
            Path(self.folder, name).write_text('x')
        with patch('playlist_manager.get_local_playlists_dir', return_value=self.tmp.name):
            self.pm = PlaylistManager()

    def test_scan_counts_only_videos(self):
        self.assertEqual(self.pm.scan_commercials(self.folder), 4)
        self.assertEqual(self.pm.scan_commercials(os.path.join(self.tmp.name, 'missing')), 0)

    def test_each_commercial_plays_once_before_repeats_and_never_twice_in_a_break(self):
        self.pm.scan_commercials(self.folder)
        first_round = self.pm.get_next_commercial_paths(3) + self.pm.get_next_commercial_paths(1)
        self.assertEqual(len(set(first_round)), 4)
        for _ in range(50):
            picks = self.pm.get_next_commercial_paths(3)
            self.assertEqual(len(picks), len(set(picks)))
        self.assertEqual(len(self.pm.get_next_commercial_paths(10)), 4)

    def test_rescan_keeps_rotation_unless_files_change(self):
        self.pm.scan_commercials(self.folder)
        self.pm.get_next_commercial_paths(1)
        queue = list(self.pm._commercial_queue)
        self.pm.scan_commercials(self.folder)
        self.assertEqual(self.pm._commercial_queue, queue)
        Path(self.folder, 'e.mp4').write_text('x')
        self.assertEqual(self.pm.scan_commercials(self.folder), 5)
        self.assertEqual(self.pm._commercial_queue, [])


class BreakSequenceTests(unittest.TestCase):
    """Run whole breaks through play_next with fake playback."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for module in ('main', 'playlist_manager'):
            folder_patch = patch(f'{module}.get_local_playlists_dir', return_value=self.tmp.name)
            folder_patch.start()
            self.addCleanup(folder_patch.stop)
        self.pm = PlaylistManager()
        self.pm.current_playlist = [{'type': 'video', 'path': f'show-E{i}.mkv'} for i in range(1, 5)]
        self.pm.get_next_index = Mock(side_effect=lambda: self.pm.current_index + 1)
        self.pm.interstitials = ['il-1.mp4', 'il-2.mp4', 'il-3.mp4']
        self.pm.get_next_interstitial_path = Mock(side_effect=['il-1.mp4', 'il-2.mp4', 'il-3.mp4', 'il-1.mp4'])
        self.pm.bump_manager.get_random_bump = Mock(return_value={'audio': 'bump.mp3'})
        self.window = AutoShowWindow(self.pm, self.tmp.name, {'auto_show_enabled': False})
        self.addCleanup(self.window.shutdown_timers)
        self.window.bumps_enabled = True
        self.window._refresh_commercials = Mock(return_value=12)
        self.window._get_playable_bump = Mock(return_value={'audio': 'bump.mp3'})
        self.pm.commercials = [f'ad-{i}.mp4' for i in range(12)]
        self.window.play_index(0, bypass_bump_gate=True)
        self.window._last_episode_duration = 22 * MIN

    def finish_episode(self):
        self.window._advancing_from_eof = True
        try:
            self.window.play_next()
        finally:
            self.window._advancing_from_eof = False

    def video_ends(self):
        """What on_playback_finished does when a break video ends."""
        self.window._advance_tv_vibe_break()

    def break_videos(self):
        return [(call.kwargs.get('kind'), call.args[0][:3])
                for call in self.window._play_preroll_interstitial.call_args_list]

    def test_full_break_after_an_episode(self):
        self.window._last_episode_duration = 45 * MIN
        self.finish_episode()
        for _ in range(5):  # Each of the 5 break videos ends in turn.
            self.video_ends()
        self.assertEqual([kind for kind, _ in self.break_videos()],
                         ['interlude', 'commercial', 'commercial', 'commercial', 'interlude'])
        self.window.play_bump.assert_called_once_with({'audio': 'bump.mp3'})
        self.assertEqual(self.window._pending_next_index, 1)  # The bump's end plays E2.
        self.assertIsNone(self.window._pending_bump_item)

    def test_short_episode_gets_one_interlude_then_bump(self):
        self.window._last_episode_duration = 8 * MIN
        self.finish_episode()
        self.assertEqual(self.break_videos(), [('interlude', 'il-')])
        self.video_ends()
        self.window.play_bump.assert_called_once()

    def test_without_bumps_the_show_follows_the_last_interlude(self):
        self.window.tv_vibe_include['bumps'] = False
        self.finish_episode()
        for _ in range(3):
            self.video_ends()
        self.assertEqual([kind for kind, _ in self.break_videos()], ['interlude', 'commercial', 'interlude'])
        self.window.play_bump.assert_not_called()
        self.window.player.play.assert_called_with('show-E2.mkv', start_position=0.0)

    def test_without_interludes_commercials_lead_into_the_bump(self):
        self.window.tv_vibe_include['interludes'] = False
        self.finish_episode()
        self.assertEqual(self.break_videos(), [('commercial', 'ad-')])
        self.video_ends()
        self.window.play_bump.assert_called_once()

    def test_everything_excluded_goes_straight_to_the_next_show(self):
        for part in ('interludes', 'bumps', 'commercials'):
            self.window.tv_vibe_include[part] = False
        self.finish_episode()
        self.window._play_preroll_interstitial.assert_not_called()
        self.window.play_bump.assert_not_called()
        self.window.player.play.assert_called_with('show-E2.mkv', start_position=0.0)

    def test_manual_start_has_no_commercials(self):
        self.window._play_index_last_idx = -1
        self.window.play_index(2)
        self.assertEqual(self.break_videos(), [('interlude', 'il-')])
        self.video_ends()
        self.window.play_bump.assert_called_once()
        self.assertEqual(self.window._pending_next_index, 2)

    def test_a_video_that_fails_to_start_is_skipped(self):
        self.window._play_preroll_interstitial.side_effect = [True, False, True]
        self.finish_episode()
        self.video_ends()   # Commercial fails to start; the second interlude plays.
        self.assertEqual([kind for kind, _ in self.break_videos()], ['interlude', 'commercial', 'interlude'])
        self.video_ends()
        self.window.play_bump.assert_called_once()

    def test_commercials_folder_is_found_next_to_interludes(self):
        tv_vibe = Path(self.tmp.name, 'TV Vibe')
        (tv_vibe / 'interludes').mkdir(parents=True)
        (tv_vibe / 'Commercials').mkdir()
        for i in range(3):
            (tv_vibe / 'Commercials' / f'ad{i}.mp4').write_text('x')
        window = self.window
        window._locate_commercials = MainWindow._locate_commercials.__get__(window)
        window._refresh_commercials = MainWindow._refresh_commercials.__get__(window)
        window._locate_commercials(str(tv_vibe / 'interludes'))
        self.assertEqual(Path(window._commercials_dir).name, 'Commercials')
        self.assertEqual(len(self.pm.commercials), 3)

    def test_include_choices_are_saved(self):
        self.window.set_tv_vibe_include('commercials', False)
        self.assertFalse(self.window.tv_vibe_include['commercials'])
        self.assertFalse(self.window._settings['tv_vibe_include_commercials'])


if __name__ == '__main__':
    unittest.main()
