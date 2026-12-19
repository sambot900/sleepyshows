"""Auto-Show timing, nightly preferences, and production playlist integration."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from test_playback_regressions import PlaybackHarness, APP
from auto_show import AutoShowController
from main import MainWindow
from playlist_manager import PlaylistManager
from sleep_timer import SleepTimerController
from PySide6.QtCore import QObject


class AutoShowWindow(PlaybackHarness, QObject):
    for name in (
        '_switch_to_auto_show', '_update_auto_show_ui', '_on_auto_show_state_changed',
        'set_auto_show_settings', 'cycle_auto_show_for_night', '_save_user_settings',
        'load_playlist', 'on_sleep_timer', 'start_auto_sleep_timer', 'cancel_sleep_timer',
        'play_next', '_queued_auto_show_at_boundary', '_perform_queued_auto_show_switch',
    ):
        locals()[name] = getattr(MainWindow, name)

    def __init__(self, pm, folder, settings=None):
        QObject.__init__(self)
        PlaybackHarness.__init__(self, pm)
        self._settings = dict(settings or {})
        self._settings_path = os.path.join(folder, 'settings.json')
        self.current_playlist_filename = os.path.join(folder, 'Movie.json')
        self.playback_mode = 'web'
        self.edit_mode_widget = Mock()
        self.set_mode = Mock()
        self._show_mpv_osd_text = Mock()
        self.missing_media_recovery = Mock()
        self._load_resume_state = Mock(return_value={})
        self.lbl_sleep_status = Mock()
        self.player.mpv.pause = False
        self.player.mpv.core_idle = False
        self.sleep_timer = SleepTimerController(self)
        self.sleep_timer.expired.connect(self.on_sleep_timer)
        self._update_sleep_timer_ui = self.sleep_timer._update_ui
        self.update_sleep_menu_state = Mock()
        self.stop_playback = Mock(side_effect=self._stop)
        self._play_bump_with_optional_interstitial = Mock()
        self.auto_show = AutoShowController(
            self, enabled=self._settings.get('auto_show_enabled', True),
            show_name=self._settings.get('auto_show_name', 'Destination'),
            switch_time=self._settings.get('auto_show_time'),
        )
        self.auto_show.state_changed.connect(self._on_auto_show_state_changed)
        self.auto_show.display_changed.connect(self._update_auto_show_ui)
        self.auto_show.switch_requested.connect(self._switch_to_auto_show)

    def _stop(self):
        self.player.mpv.pause = True
        self.player.mpv.core_idle = True
        self.sleep_timer.pause()

    def shutdown_timers(self):
        self.auto_show._timer.stop()
        self.sleep_timer.pause()


DELAY = 30 * 60  # Shortest player timeframe, used by most tests.


class AutoShowFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = datetime(2026, 10, 12, 23)
        self.monotonic = 100.0
        for module in ('auto_show', 'sleep_timer'):
            datetime_patch = patch(f'{module}.datetime')
            fake_datetime = datetime_patch.start()
            fake_datetime.now.side_effect = lambda: self.clock
            fake_datetime.fromisoformat.side_effect = datetime.fromisoformat
            self.addCleanup(datetime_patch.stop)
        monotonic_patch = patch('auto_show.time.monotonic', side_effect=lambda: self.monotonic)
        monotonic_patch.start()
        self.addCleanup(monotonic_patch.stop)
        for module in ('main', 'playlist_manager'):
            folder_patch = patch(f'{module}.get_local_playlists_dir', return_value=self.tmp.name)
            folder_patch.start()
            self.addCleanup(folder_patch.stop)
        record_patch = patch('main._record_show_played')
        record_patch.start()
        self.addCleanup(record_patch.stop)
        self.pm = PlaylistManager()
        self.pm.current_playlist = [{'type': 'video', 'path': 'movie.mkv'}]
        self.window = AutoShowWindow(self.pm, self.tmp.name)
        self.addCleanup(self.window.shutdown_timers)
        self.controller = self.window.auto_show
        self.window.play_index(0, bypass_bump_gate=True)
        self.controller.select_for_night(30)
        self.controller._tick()
        self.switches = Mock()
        self.controller.switch_requested.connect(self.switches)
        self.write_destination()

    def write_destination(self, mode='standard'):
        with open(os.path.join(self.tmp.name, 'Destination.json'), 'w', encoding='utf-8') as handle:
            json.dump({'shuffle_mode': mode, 'playlist': [
                {'type': 'video', 'path': 'destination-S01E01.mkv'},
                {'type': 'video', 'path': 'destination-S01E02.mkv'},
            ]}, handle)

    def advance(self, seconds):
        self.monotonic += seconds
        self.controller._tick()


class AutoShowTests(AutoShowFixture):
    def test_switch_after_playback_delay_and_only_once_per_night(self):
        self.advance(DELAY - 1)
        self.switches.assert_not_called()
        self.advance(1)
        self.switches.assert_called_once_with('Destination')
        self.assertEqual(self.window.current_playlist_filename, os.path.join(self.tmp.name, 'Destination.json'))
        self.assertTrue(self.window.player.play.call_args.args[0].startswith('destination-'))
        self.advance(600)
        self.switches.assert_called_once()

    def test_pause_time_does_not_count(self):
        self.advance(20)
        self.window.player.mpv.pause = True
        self.controller._tick()
        self.advance(900)
        self.assertEqual(self.controller.elapsed_seconds, 20)
        self.window.player.mpv.pause = False
        self.controller._tick()
        self.advance(DELAY - 21)
        self.switches.assert_not_called()
        self.advance(1)
        self.switches.assert_called_once()

    def test_episode_changes_and_skips_do_not_restart_delay(self):
        self.advance(20)
        self.pm.current_playlist.append({'type': 'video', 'path': 'movie-part-2.mkv'})
        self.window.play_index(1, bypass_bump_gate=True)
        self.advance(DELAY - 21)
        self.switches.assert_not_called()
        self.advance(1)
        self.switches.assert_called_once()

    def test_bumps_interludes_idle_and_loading_do_not_count(self):
        self.advance(10)
        self.window._in_bump_playback = True
        self.controller._tick()
        self.advance(200)
        self.window._in_bump_playback = False
        self.window._last_play_source_path = 'interlude.mkv'
        self.controller._tick()
        self.advance(200)
        self.window._last_play_source_path = 'movie.mkv'
        self.window.player.mpv.core_idle = True
        self.controller._tick()
        self.advance(200)
        self.assertEqual(self.controller.elapsed_seconds, 10)
        self.switches.assert_not_called()

    def test_switch_keeps_remaining_sleep_countdown(self):
        self.window.sleep_timer.start(45)
        self.advance(DELAY)
        self.assertTrue(self.window.sleep_timer.active)
        self.assertEqual(self.window.sleep_timer.mode, 'countdown')
        self.assertEqual(self.window.sleep_timer.remaining_ms, 15 * 60 * 1000)
        self.switches.assert_called_once()
        self.window.stop_playback.assert_not_called()

    def test_switch_preserves_movie_progress_and_skip_exposure(self):
        self.window._last_time_pos = 300
        self.window.total_duration = 7200
        self.advance(DELAY)
        self.assertEqual(self.window._episode_positions['movie.mkv'], (300.0, 7200.0))
        self.assertEqual(self.pm.episode_exposure_scores['movie.mkv'], 80.0)

    def test_switch_keeps_nightly_sleep_target(self):
        self.window.auto_sleep_enabled = True
        self.window.sleep_timer.set_nightly_enabled(True)
        self.window.sleep_timer.start_auto()
        self.controller.refresh_boundary()
        target = self.window.sleep_timer._auto_next_trigger
        self.advance(DELAY)
        self.assertTrue(self.window.sleep_timer.auto_active)
        self.assertEqual(self.window.sleep_timer._auto_next_trigger, target)

    def test_sleep_expiry_wins_when_both_countdowns_are_due(self):
        self.window.sleep_timer.start(30)
        self.advance(DELAY)
        self.window.stop_playback.assert_called_once()
        self.switches.assert_not_called()
        self.assertFalse(self.controller.switched)

    def test_missing_destination_keeps_current_movie_and_attempts_once(self):
        os.remove(os.path.join(self.tmp.name, 'Destination.json'))
        self.advance(DELAY)
        self.advance(DELAY)
        self.assertEqual(self.window.current_playlist_filename, os.path.join(self.tmp.name, 'Movie.json'))
        self.assertEqual(self.window.player.play.call_count, 1)
        self.window.stop_playback.assert_not_called()
        self.window._show_mpv_osd_text.assert_called_once()
        self.assertTrue(self.controller.error)
        self.switches.assert_called_once()

    def test_empty_destination_keeps_current_movie(self):
        with open(os.path.join(self.tmp.name, 'Destination.json'), 'w', encoding='utf-8') as handle:
            json.dump({'playlist': []}, handle)
        self.advance(DELAY)
        self.assertEqual(self.window.player.play.call_count, 1)
        self.assertTrue(self.controller.error)

    def test_already_playing_destination_does_not_reload(self):
        self.window.current_playlist_filename = os.path.join(self.tmp.name, 'Destination.json')
        self.advance(DELAY)
        self.assertEqual(self.window.player.play.call_count, 1)
        self.assertTrue(self.controller.switched)

    def test_destination_chronological_mode_is_respected(self):
        self.write_destination('off')
        self.advance(DELAY)
        self.assertEqual(self.pm.shuffle_mode, 'off')
        self.window.player.play.assert_called_with('destination-S01E01.mkv', start_position=0.0)

    def test_night_off_with_default_on_resets_at_midnight_while_idle(self):
        self.controller.select_for_night('off')
        self.assertFalse(self.controller.enabled)
        self.assertTrue(self.controller.default_enabled)
        self.window.player.mpv.pause = True
        self.clock = datetime(2026, 10, 13, 0)
        self.controller._tick()
        self.assertTrue(self.controller.enabled)
        self.assertEqual(self.controller.elapsed_seconds, 0)
        self.assertIsNone(self.controller.export_override())
        self.assertNotIn('auto_show_night_override', self.window._settings)

    def test_night_on_with_default_off_resets_to_off_at_midnight(self):
        self.window.set_auto_show_settings(False, 'Destination')
        self.controller.select_for_night(60)
        self.assertTrue(self.controller.enabled)
        self.clock = datetime(2026, 10, 13, 0)
        self.controller._tick()
        self.assertFalse(self.controller.enabled)

    def test_auto_sleep_boundary_uses_setting_even_when_player_sleep_is_off(self):
        self.window.auto_sleep_enabled = True
        self.window.sleep_timer.set_auto_target('02:00')
        self.window.sleep_timer.set_nightly_enabled(True)
        self.window.sleep_timer.cancel()
        self.controller.refresh_boundary()
        self.controller.select_for_night('off')
        self.clock = datetime(2026, 10, 13, 0)
        self.controller._tick()
        self.assertFalse(self.controller.enabled)
        self.clock = datetime(2026, 10, 13, 1, 59)
        self.controller._tick()
        self.assertFalse(self.controller.enabled)
        self.clock = datetime(2026, 10, 13, 2)
        self.controller._tick()
        self.assertEqual(self.controller.mode, 'auto')
        self.assertEqual(self.controller.reset_at, datetime(2026, 10, 14, 2))
        self.switches.assert_not_called()

    def test_same_calendar_day_after_two_am_override_expires_next_morning(self):
        self.clock = datetime(2026, 10, 13, 2, 30)
        self.window.auto_sleep_enabled = True
        self.window.sleep_timer.set_auto_target('02:00')
        self.controller.refresh_boundary()
        self.controller.select_for_night('off')
        self.assertFalse(self.controller.enabled)
        self.assertEqual(self.controller.reset_at, datetime(2026, 10, 14, 2))
        self.clock = datetime(2026, 10, 13, 23)
        self.controller._tick()
        self.assertFalse(self.controller.enabled)
        self.clock = datetime(2026, 10, 14, 2)
        self.controller._tick()
        self.assertTrue(self.controller.enabled)

    def test_override_survives_restart_within_night_but_not_next_night(self):
        self.controller.select_for_night('off')
        with open(self.window._settings_path, encoding='utf-8') as handle:
            saved = json.load(handle)
        self.window._settings = saved
        restored = AutoShowController(self.window, enabled=True, show_name='Destination')
        self.addCleanup(restored._timer.stop)
        self.assertFalse(restored.enabled)
        self.clock = datetime(2026, 10, 13, 0)
        restored._tick()
        self.assertTrue(restored.enabled)
        expired = AutoShowController(self.window, enabled=True, show_name='Destination')
        self.addCleanup(expired._timer.stop)
        self.assertTrue(expired.enabled)

    def test_reset_rearms_next_night_and_does_not_restart_playback(self):
        self.advance(DELAY)
        self.clock = datetime(2026, 10, 13, 0)
        self.controller._tick()
        self.assertFalse(self.controller.switched)
        self.assertEqual(self.controller.mode, 'auto')  # Back to the Settings default.
        self.assertEqual(self.window.player.play.call_count, 2)
        self.controller.select_for_night(30)
        self.advance(1)
        self.advance(DELAY)
        self.assertEqual(self.switches.call_count, 2)
        self.assertEqual(self.window.player.play.call_count, 2)  # Target is already playing.

    def test_settings_are_persisted_and_player_toggle_preserves_default(self):
        self.window._settings['auto_show_delay_minutes'] = 60  # Old setting is dropped.
        self.window.set_auto_show_settings(True, 'Destination', '22:15')
        self.controller.select_for_night('off')
        with open(self.window._settings_path, encoding='utf-8') as handle:
            saved = json.load(handle)
        self.assertTrue(saved['auto_show_enabled'])
        self.assertEqual(saved['auto_show_name'], 'Destination')
        self.assertEqual(saved['auto_show_time'], '22:15')
        self.assertNotIn('auto_show_delay_minutes', saved)
        self.assertEqual(saved['auto_show_night_override']['mode'], 'off')
        self.window.play_mode_widget.btn_auto_show.setText.assert_called_with('AUTO-SHOW\nOFF')

    def test_changed_auto_sleep_settings_update_override_deadline(self):
        self.controller.select_for_night('off')
        self.window.auto_sleep_enabled = True
        self.window.sleep_timer.set_auto_target('03:15')
        self.controller.refresh_boundary()
        self.assertFalse(self.controller.enabled)
        self.assertEqual(self.controller.reset_at, datetime(2026, 10, 13, 3, 15))
        self.assertEqual(self.window._settings['auto_show_night_override']['until'], '2026-10-13T03:15:00')

    def test_invalid_time_mode_and_override_values_are_safe(self):
        for bad in ('bad', '25:00', '12:60', None, ''):
            self.assertIsNone(AutoShowController.parse_time(bad))
        self.assertEqual(AutoShowController.parse_time('7:05'), '07:05')
        for bad in (45, True, 'on', None):
            self.assertIsNone(AutoShowController.parse_mode(bad))
        for override in ({'enabled': False, 'until': 'bad'},
                         {'mode': 'bogus', 'until': '2026-10-12T23:30:00'}):
            self.window._settings['auto_show_night_override'] = override
            restored = AutoShowController(self.window, enabled=True)
            self.addCleanup(restored._timer.stop)
            self.assertEqual(restored.mode, 'auto')

    def test_old_on_off_override_format_is_still_read(self):
        self.window._settings['auto_show_night_override'] = {'enabled': False, 'until': '2026-10-13T00:00:00'}
        restored = AutoShowController(self.window, enabled=True)
        self.addCleanup(restored._timer.stop)
        self.assertEqual(restored.mode, 'off')

    # --- Player button timeframes -------------------------------------

    def test_button_cycles_auto_timeframes_and_off(self):
        self.controller.select_for_night('auto')
        seen = []
        for _ in range(6):
            self.window.cycle_auto_show_for_night()
            seen.append(self.controller.mode)
        self.assertEqual(seen, [30, 60, 90, 120, 'off', 'auto'])
        self.window.play_mode_widget.btn_auto_show.setText.assert_called_with('AUTO-SHOW\nAUTO')
        self.window.cycle_auto_show_for_night()
        self.window.play_mode_widget.btn_auto_show.setText.assert_called_with('AUTO-SHOW\n30m')
        self.window.cycle_auto_show_for_night()
        self.window.play_mode_widget.btn_auto_show.setText.assert_called_with('AUTO-SHOW\n60m')

    def test_button_label_counts_down_remaining_playback_minutes(self):
        self.advance(600)
        self.window.play_mode_widget.btn_auto_show.setText.assert_called_with('AUTO-SHOW\n20m')
        self.window.player.mpv.pause = True
        self.controller._tick()
        self.advance(900)  # Paused time does not count.
        self.window.play_mode_widget.btn_auto_show.setText.assert_called_with('AUTO-SHOW\n20m')
        self.window.player.mpv.pause = False
        self.controller._tick()
        self.advance(20 * 60)
        self.switches.assert_called_once()
        self.window.play_mode_widget.btn_auto_show.setText.assert_called_with('AUTO-SHOW\nDONE')

    def test_new_selection_restarts_the_count(self):
        self.advance(DELAY - 60)
        self.window.cycle_auto_show_for_night()  # 30 -> 60
        self.assertEqual(self.controller.elapsed_seconds, 0)
        self.advance(60 * 60 - 1)
        self.switches.assert_not_called()
        self.advance(1)
        self.switches.assert_called_once()

    def test_off_then_on_restarts_the_count(self):
        self.advance(DELAY - 60)
        self.controller.select_for_night('off')
        self.advance(600)
        self.controller.select_for_night(30)
        self.advance(DELAY - 1)
        self.switches.assert_not_called()
        self.advance(1)
        self.switches.assert_called_once()

    # --- AUTO: switch at a clock time ---------------------------------

    def use_auto_sleep(self, time_str='02:00'):
        self.window.auto_sleep_enabled = True
        self.window.sleep_timer.set_auto_target(time_str)
        self.controller.refresh_boundary()

    def test_default_switch_time_is_two_hours_before_auto_sleep(self):
        self.assertEqual(self.controller.effective_switch_time(), (0, 0))
        self.use_auto_sleep('03:30')
        self.assertEqual(self.controller.effective_switch_time(), (1, 30))
        self.use_auto_sleep('01:00')
        self.assertEqual(self.controller.effective_switch_time(), (23, 0))
        self.window.set_auto_show_settings(True, 'Destination', '22:15')
        self.assertEqual(self.controller.effective_switch_time(), (22, 15))
        self.window.set_auto_show_settings(True, 'Destination', None)
        self.assertNotIn('auto_show_time', self.window._settings)
        self.assertEqual(self.controller.effective_switch_time(), (23, 0))

    def test_auto_switches_at_the_set_time_when_already_watching(self):
        self.use_auto_sleep('02:00')
        self.controller.select_for_night('auto')
        self.advance(3600)  # Playback time is irrelevant in AUTO.
        self.clock = datetime(2026, 10, 12, 23, 59, 59)
        self.controller._tick()
        self.switches.assert_not_called()
        self.clock = datetime(2026, 10, 13, 0, 0)
        self.controller._tick()
        self.switches.assert_called_once_with('Destination')
        self.clock = datetime(2026, 10, 13, 1)
        self.controller._tick()
        self.switches.assert_called_once()

    def test_auto_is_skipped_when_playback_starts_after_the_time(self):
        self.use_auto_sleep('02:00')
        self.window.player.mpv.pause = True
        self.controller.select_for_night('auto')
        self.clock = datetime(2026, 10, 13, 0, 30)
        self.window.player.mpv.pause = False
        self.controller._tick()
        self.advance(1800)
        self.switches.assert_not_called()
        self.assertTrue(self.controller.auto_skipped_tonight())
        # Next night it works again.
        self.clock = datetime(2026, 10, 13, 2)
        self.controller._tick()
        self.clock = datetime(2026, 10, 13, 23)
        self.controller._tick()
        self.assertFalse(self.controller.auto_skipped_tonight())
        self.clock = datetime(2026, 10, 14, 0)
        self.controller._tick()
        self.switches.assert_called_once()

    def test_choosing_auto_after_the_time_does_not_switch_immediately(self):
        self.use_auto_sleep('02:00')
        self.clock = datetime(2026, 10, 13, 0, 30)
        self.controller.select_for_night('auto')
        self.advance(1)
        self.advance(1)
        self.switches.assert_not_called()
        self.assertTrue(self.controller.auto_skipped_tonight())

    def test_auto_at_midnight_works_when_midnight_is_also_the_reset(self):
        # Auto sleep off: the night resets at midnight, and the default
        # switch time (02:00 - 2h) is also midnight.
        self.controller.select_for_night('auto')
        self.assertFalse(self.controller.auto_skipped_tonight())
        self.advance(1)
        self.clock = datetime(2026, 10, 13, 0)
        self.controller._tick()
        self.switches.assert_called_once()

    def test_custom_time_is_used_and_follows_settings(self):
        self.use_auto_sleep('02:00')
        self.window.set_auto_show_settings(True, 'Destination', '23:30')
        self.controller._tick()
        self.clock = datetime(2026, 10, 12, 23, 29)
        self.controller._tick()
        self.switches.assert_not_called()
        self.clock = datetime(2026, 10, 12, 23, 30)
        self.controller._tick()
        self.switches.assert_called_once()



MIN = 60


class QueuedAutoShowTests(AutoShowFixture):
    """Trigger timing 'queued': switches only at natural episode boundaries."""

    def setUp(self):
        super().setUp()
        self.window.set_auto_show_settings(True, 'Destination', trigger_timing='queued')
        self.pm.current_playlist = [{'type': 'video', 'path': f'show-E{i}.mkv'} for i in range(1, 5)]
        self.pm.shuffle_mode = 'off'
        self.pm.get_next_index = Mock(side_effect=lambda: self.pm.current_index + 1)
        self.lengths = {}  # path -> header seconds
        header = patch('main.read_duration', side_effect=lambda path: self.lengths.get(path))
        header.start()
        self.addCleanup(header.stop)
        self.monotonic += 1  # Past play_index's duplicate-call guard.
        self.window.play_index(0, bypass_bump_gate=True)
        self.window._last_episode_duration = 22 * MIN
        self.controller._tick()

    def finish_episode(self):
        """Natural end of the current episode (mpv EOF -> play_next)."""
        self.window._advancing_from_eof = True
        try:
            self.window.play_next()
        finally:
            self.window._advancing_from_eof = False

    def finish_break(self):
        """The interlude/bump before the next item ended."""
        self.window._advancing_from_bump_end = True
        self.window._bypass_bump_gate_once = True
        try:
            self.window.play_next()
        finally:
            self.window._advancing_from_bump_end = False

    def playing(self):
        return self.window.player.play.call_args.args[0]

    def on_destination(self):
        return self.window.current_playlist_filename == os.path.join(self.tmp.name, 'Destination.json')

    def test_setting_is_saved_and_defaults_to_immediate(self):
        self.assertEqual(self.window._settings['auto_show_trigger_timing'], 'queued')
        self.window.set_auto_show_settings(True, 'Destination')  # Keeps the current timing.
        self.assertEqual(self.controller.trigger_timing, 'queued')
        fresh = AutoShowController(self.window, enabled=True, show_name='Destination')
        self.addCleanup(fresh._timer.stop)
        self.assertEqual(fresh.trigger_timing, 'immediate')
        self.assertEqual(AutoShowController.parse_trigger_timing('sometimes'), 'immediate')

    def test_trigger_mid_episode_waits_for_the_episode_to_end(self):
        self.controller.select_for_night(30)
        self.advance(30 * MIN + 5)
        self.assertFalse(self.on_destination())
        self.assertTrue(self.controller.queued)
        self.window.play_mode_widget.btn_auto_show.setText.assert_called_with('AUTO-SHOW\nNEXT')
        self.assertEqual(self.playing(), 'show-E1.mkv')
        self.finish_episode()
        self.assertTrue(self.on_destination())
        self.assertTrue(self.playing().startswith('destination-'))
        self.assertTrue(self.controller.switched)
        self.window.play_mode_widget.btn_auto_show.setText.assert_called_with('AUTO-SHOW\nDONE')

    def test_switches_early_when_next_episode_would_overshoot_by_30_minutes(self):
        self.controller.select_for_night(60)
        self.advance(40 * MIN)              # 20 minutes until the trigger.
        self.lengths['show-E2.mkv'] = 50 * MIN  # Would end 30 minutes past it.
        self.finish_episode()
        self.assertTrue(self.on_destination())
        self.window._log_event.assert_any_call(
            'auto_show_queued_boundary', show='Destination', next_index=1, next_seconds=50 * MIN,
            duration_source='file', seconds_until_trigger=20 * MIN, trigger_reached=False)

    def test_plays_next_episode_when_overshoot_is_under_30_minutes_then_queues(self):
        self.controller.select_for_night(60)
        self.advance(40 * MIN)
        self.lengths['show-E2.mkv'] = 49 * MIN  # 29 minutes past: keep watching.
        self.finish_episode()
        self.assertFalse(self.on_destination())
        self.assertEqual(self.playing(), 'show-E2.mkv')
        self.controller._tick()
        self.advance(20 * MIN)  # Trigger reached during E2: wait for its end.
        self.assertTrue(self.controller.queued)
        self.assertFalse(self.on_destination())
        self.finish_episode()
        self.assertTrue(self.on_destination())

    def test_wrong_estimate_still_queues_instead_of_cutting_in(self):
        # Only the current episode's length (22m) is known for E2, so the
        # overshoot looks small; E2 is really much longer.
        self.controller.select_for_night(60)
        self.advance(40 * MIN)
        self.finish_episode()
        self.assertEqual(self.playing(), 'show-E2.mkv')
        self.controller._tick()
        self.advance(45 * MIN)
        self.assertTrue(self.controller.queued)
        self.assertEqual(self.playing(), 'show-E2.mkv')  # Not cut off mid-episode.
        self.finish_episode()
        self.assertTrue(self.on_destination())

    def test_duration_estimate_prefers_file_then_last_seen_then_current_episode(self):
        key = self.pm._norm_path_key('show-E2.mkv')
        self.assertEqual(self.window._estimate_episode_seconds(1), (22 * MIN, 'current_episode'))
        self.window._episode_duration_store.set(key, 25 * MIN)
        self.assertEqual(self.window._estimate_episode_seconds(1), (25 * MIN, 'last_seen'))
        self.lengths['show-E2.mkv'] = 27 * MIN
        self.window._header_duration_cache.clear()
        self.assertEqual(self.window._estimate_episode_seconds(1), (27 * MIN, 'file'))
        self.window._last_episode_duration = None
        self.assertEqual(self.window._estimate_episode_seconds(2), (None, 'unknown'))

    def test_player_durations_are_remembered_for_episodes_only(self):
        self.window.update_duration(1312.5)
        key = self.pm._norm_path_key('show-E1.mkv')
        self.assertEqual(self.window._episode_duration_store[key], 1312.5)
        self.assertEqual(self.window._last_episode_duration, 1312.5)
        self.window._in_bump_playback = True
        self.window.update_duration(14.0)  # Bump music on the shared player.
        self.assertEqual(self.window._episode_duration_store[key], 1312.5)
        self.window._in_bump_playback = False
        self.window._last_play_source_path = 'interlude.mkv'
        self.window.update_duration(9.0)
        self.assertEqual(self.window._last_episode_duration, 1312.5)

    def test_tv_vibe_plays_the_usual_break_before_switching(self):
        self.window.bumps_enabled = True
        self.pm.bump_manager.get_random_bump = Mock(return_value={'audio': 'bump.mp3'})
        self.controller.select_for_night(30)
        self.advance(30 * MIN)
        self.finish_episode()
        self.window.play_bump.assert_called_once_with({'audio': 'bump.mp3'})
        self.assertFalse(self.on_destination())
        self.assertIsNone(self.window._pending_next_index)
        self.finish_break()
        self.assertTrue(self.on_destination())
        self.assertTrue(self.playing().startswith('destination-'))
        self.window.play_bump.assert_called_once()

    def test_unavailable_destination_after_break_continues_the_show(self):
        os.remove(os.path.join(self.tmp.name, 'Destination.json'))
        self.window.bumps_enabled = True
        self.pm.bump_manager.get_random_bump = Mock(return_value={'audio': 'bump.mp3'})
        self.controller.select_for_night(30)
        self.advance(30 * MIN)
        self.finish_episode()
        self.finish_break()
        self.assertEqual(self.playing(), 'show-E2.mkv')
        self.assertTrue(self.controller.error)
        self.window.play_bump.assert_called_once()  # No second break.

    def test_manual_or_user_started_playback_clears_a_pending_switch(self):
        self.window.bumps_enabled = True
        self.pm.bump_manager.get_random_bump = Mock(return_value={'audio': 'bump.mp3'})
        self.controller.select_for_night(30)
        self.advance(30 * MIN)
        self.finish_episode()
        self.assertTrue(self.window._pending_auto_show)
        self.window.play_index(3, bypass_bump_gate=True)  # User picks an episode.
        self.assertFalse(self.window._pending_auto_show)

    def test_immediate_timing_still_switches_mid_episode(self):
        self.window.set_auto_show_settings(True, 'Destination', trigger_timing='immediate')
        self.controller.select_for_night(30)
        self.advance(30 * MIN)
        self.assertTrue(self.on_destination())

    def test_auto_mode_switches_early_before_a_long_next_episode(self):
        self.window.auto_sleep_enabled = True
        self.window.sleep_timer.set_auto_target('02:00')
        self.controller.refresh_boundary()
        self.controller.select_for_night('auto')  # Switch at 12:00 AM.
        self.clock = datetime(2026, 10, 12, 23, 30)
        self.controller._tick()
        self.lengths['show-E2.mkv'] = 45 * MIN  # Would end 12:15 AM: only 15 past.
        self.finish_episode()
        self.assertEqual(self.playing(), 'show-E2.mkv')
        self.clock = datetime(2026, 10, 12, 23, 40)
        self.controller._tick()
        self.lengths['show-E3.mkv'] = 50 * MIN  # Would end 12:30 AM: 30 past.
        self.finish_episode()
        self.assertTrue(self.on_destination())

    def test_auto_mode_skipped_tonight_never_switches_at_boundaries(self):
        self.window.auto_sleep_enabled = True
        self.window.sleep_timer.set_auto_target('02:00')
        self.controller.refresh_boundary()
        self.clock = datetime(2026, 10, 13, 0, 30)
        self.controller.select_for_night('auto')
        self.lengths['show-E2.mkv'] = 90 * MIN
        self.finish_episode()
        self.assertEqual(self.playing(), 'show-E2.mkv')


if __name__ == '__main__':
    unittest.main()
