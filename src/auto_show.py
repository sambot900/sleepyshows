"""Auto-Show: switch to a chosen show once per night.

The player button picks tonight's mode:

* ``'auto'``  - switch at the clock time from Settings (default: two hours
  before the auto sleep time). A switch time that passes before Auto-Show
  was armed and watching is skipped for the night.
* ``30/60/90/120`` - switch after that many minutes of playback (pauses,
  bumps and interludes do not count).
* ``'off'``   - no switch tonight.

The selection lasts until the nightly boundary, then returns to the Settings
default (AUTO when enabled, otherwise OFF).

Trigger timing (Settings):

* ``'immediate'`` - switch the moment the trigger point is reached.
* ``'queued'``    - never cut into an episode. A trigger reached mid-episode
  waits for that episode to end. At each episode boundary, if the next
  episode would run 30+ minutes past the trigger point, switch now instead
  of starting it. The main window plays the usual break (interlude/bump)
  before the switch.
"""

import math
import time
from datetime import datetime, timedelta

from PySide6.QtCore import QObject, QTimer, Signal

DEFAULT_LEAD_HOURS = 2
# Queued timing: switch early rather than overshoot the trigger by this much.
QUEUE_MAX_OVERSHOOT_SECONDS = 30 * 60


class AutoShowController(QObject):
    switch_requested = Signal(str)
    # Mode, settings or progress changed in a way worth persisting.
    state_changed = Signal()
    # Only the displayed countdown changed (no need to save settings).
    display_changed = Signal()

    STEPS = ('auto', 30, 60, 90, 120, 'off')
    TRIGGER_TIMINGS = ('immediate', 'queued')

    def __init__(self, main_window, *, enabled=False, show_name='', switch_time=None,
                 trigger_timing='immediate'):
        super().__init__(main_window)
        self._mw = main_window
        self.default_enabled = bool(enabled)
        self.show_name = str(show_name or '').strip()
        self.switch_time = self.parse_time(switch_time)
        self.trigger_timing = self.parse_trigger_timing(trigger_timing)
        self.mode = self.default_mode
        self._night_override = None
        self._reset_progress()
        self.reset_at = self._next_boundary(datetime.now())

        override = main_window._settings.get('auto_show_night_override')
        if isinstance(override, dict):
            try:
                until = datetime.fromisoformat(override['until'])
                mode = self.parse_mode(override.get('mode'))
                if mode is None and isinstance(override.get('enabled'), bool):
                    mode = 'auto' if override['enabled'] else 'off'  # Older format.
                if until > datetime.now() and mode is not None:
                    self._night_override = mode
                    self.mode = mode
                    self.reset_at = min(self.reset_at, until)
            except (KeyError, TypeError, ValueError):
                pass

        # Keep the boundary clock running even while stopped or paused.
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    # ------------------------------------------------------------------
    # Parsing and derived values
    # ------------------------------------------------------------------

    @classmethod
    def parse_mode(cls, value):
        if value in ('auto', 'off'):
            return value
        if isinstance(value, int) and not isinstance(value, bool) and value in cls.STEPS:
            return value
        return None

    @classmethod
    def parse_trigger_timing(cls, value):
        return value if value in cls.TRIGGER_TIMINGS else 'immediate'

    @staticmethod
    def parse_time(value):
        """Return ``"HH:MM"`` for a valid 24-hour time, else ``None`` (use the default)."""
        try:
            hours, minutes = str(value).strip().split(':')
            hours, minutes = int(hours), int(minutes)
        except (AttributeError, TypeError, ValueError):
            return None
        if 0 <= hours <= 23 and 0 <= minutes <= 59:
            return f"{hours:02d}:{minutes:02d}"
        return None

    @staticmethod
    def time_label(hours, minutes):
        suffix = "AM" if hours < 12 else "PM"
        return f"{hours % 12 or 12}:{minutes:02d} {suffix}"

    @property
    def enabled(self):
        return self.mode != 'off'

    @property
    def default_mode(self):
        return 'auto' if self.default_enabled else 'off'

    def default_switch_time(self):
        """Two hours before the auto sleep time, as ``(hour, minute)``."""
        timer = self._mw.sleep_timer
        total = (int(timer.auto_hour) * 60 + int(timer.auto_minute) - DEFAULT_LEAD_HOURS * 60) % 1440
        return divmod(total, 60)

    def effective_switch_time(self):
        if self.switch_time:
            hours, minutes = self.switch_time.split(':')
            return int(hours), int(minutes)
        return self.default_switch_time()

    def switch_label(self):
        return self.time_label(*self.effective_switch_time())

    def _next_switch(self, now):
        """The next occurrence of the switch time at or after ``now``."""
        hours, minutes = self.effective_switch_time()
        target = now.replace(hour=hours, minute=minutes, second=0, microsecond=0)
        if target < now:
            target += timedelta(days=1)
        return target

    def auto_skipped_tonight(self):
        """AUTO will not switch before the nightly reset."""
        if self.mode != 'auto' or self.switched:
            return False
        if self._auto_target > self.reset_at:
            return True
        return datetime.now() >= self._auto_target and not self._auto_armed

    def seconds_until_trigger(self):
        """Seconds until the trigger point (playback seconds for timeframes), or ``None``."""
        if isinstance(self.mode, int):
            return max(0.0, self.mode * 60 - self.elapsed_seconds)
        if self.mode == 'auto' and self._auto_armed and not self.auto_skipped_tonight():
            return max(0.0, (self._auto_target - datetime.now()).total_seconds())
        return None

    def should_switch_at_boundary(self, next_episode_seconds):
        """Queued timing: switch now, at the end of an episode, instead of starting the next?

        ``next_episode_seconds`` is the next episode's estimated length, or ``None``.
        """
        if (self.trigger_timing != 'queued' or self.switched or not self.show_name
                or self.mode == 'off'):
            return False
        if self.queued or self._is_due(False):
            return True
        remaining = self.seconds_until_trigger()
        if remaining is None or next_episode_seconds is None:
            return False
        return next_episode_seconds - remaining >= QUEUE_MAX_OVERSHOOT_SECONDS

    def mark_switched(self):
        """The main window is switching at an episode boundary."""
        self.switched = True
        self.queued = False
        self.state_changed.emit()

    def remaining_minutes(self):
        if not isinstance(self.mode, int):
            return None
        return max(0, math.ceil((self.mode * 60 - self.elapsed_seconds) / 60))

    # ------------------------------------------------------------------
    # Nightly boundary
    # ------------------------------------------------------------------

    def _next_boundary(self, now):
        if self._mw.auto_sleep_enabled:
            return self._mw.sleep_timer._compute_next_trigger(now)
        return now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)

    def _reset_progress(self):
        self.elapsed_seconds = 0.0
        self.switched = False
        self.error = ''
        self._last_tick = None
        self._was_playing = False
        self._auto_armed = False
        self.queued = False
        self._shown_remaining = None
        self._auto_target = self._next_switch(datetime.now())

    def _reset_if_due(self):
        now = datetime.now()
        if now >= self.reset_at:
            was_watching_auto = self.mode == 'auto' and self._was_playing
            self.mode = self.default_mode
            self._night_override = None
            self.reset_at = self._next_boundary(now)
            self._reset_progress()
            # A switch time that coincides with the reset (e.g. midnight) still
            # counts for someone who was already watching with AUTO selected.
            if was_watching_auto and self.mode == 'auto' and self._auto_target <= now:
                self._auto_armed = True
            self.state_changed.emit()

    def refresh_boundary(self):
        """Follow changes to the app's auto sleep setting and target time."""
        self._reset_if_due()
        now = datetime.now()
        self.reset_at = self._next_boundary(now)
        if now < self._auto_target:
            # The default switch time follows the auto sleep time.
            self._auto_target = self._next_switch(now)
        self.state_changed.emit()

    # ------------------------------------------------------------------
    # Settings and player selection
    # ------------------------------------------------------------------

    def configure(self, enabled, show_name, switch_time=None, trigger_timing=None):
        self.default_enabled = bool(enabled)
        self.show_name = str(show_name or '').strip()
        self.switch_time = self.parse_time(switch_time)
        if trigger_timing is not None:
            self.trigger_timing = self.parse_trigger_timing(trigger_timing)
        self.mode = self.default_mode
        self._night_override = None
        self.reset_at = self._next_boundary(datetime.now())
        self._reset_progress()
        self.state_changed.emit()
        self._tick()

    def select_for_night(self, mode):
        """Choose tonight's mode. Any new selection starts its count over."""
        mode = self.parse_mode(mode)
        if mode is None:
            return
        self._reset_if_due()
        self.mode = mode
        self._night_override = mode
        self._reset_progress()
        self.state_changed.emit()
        self._tick()

    def cycle_for_night(self):
        steps = self.STEPS
        self.select_for_night(steps[(steps.index(self.mode) + 1) % len(steps)])

    def export_override(self):
        if self._night_override is None:
            return None
        return {'mode': self._night_override, 'until': self.reset_at.isoformat(timespec='seconds')}

    # ------------------------------------------------------------------
    # Ticking
    # ------------------------------------------------------------------

    def _is_content_playing(self):
        mw = self._mw
        if not mw.sleep_timer._is_show_playing():
            return False
        if (getattr(mw, '_in_bump_playback', False)
                or getattr(mw, '_pending_bump_item', None) is not None):
            return False
        pm = mw.playlist_manager
        idx = pm.current_index
        if idx is None or not 0 <= idx < len(pm.current_playlist):
            return False
        if not pm.is_episode_item(pm.current_playlist[idx]):
            return False
        return pm._norm_path_key(getattr(mw, '_last_play_source_path', '')) == pm._norm_path_key(
            pm._episode_path_for_index(idx))

    def _is_due(self, playing):
        if self.mode == 'auto':
            if datetime.now() < self._auto_target:
                # Watching with AUTO selected before the switch time arms it.
                if playing:
                    self._auto_armed = True
                return False
            return self._auto_armed
        if isinstance(self.mode, int):
            return self.elapsed_seconds >= self.mode * 60
        return False

    def _tick(self):
        self._reset_if_due()
        now = time.monotonic()
        playing = self._is_content_playing()
        if (isinstance(self.mode, int) and not self.switched
                and self._was_playing and self._last_tick is not None):
            self.elapsed_seconds += max(0.0, now - self._last_tick)
        self._last_tick = now
        self._was_playing = playing

        remaining = self.remaining_minutes()
        if remaining != self._shown_remaining:
            self._shown_remaining = remaining
            self.display_changed.emit()

        if self.switched or not self.show_name or not playing or not self._is_due(playing):
            return

        if self.trigger_timing == 'queued':
            # Never cut into an episode: switch when this one ends.
            if not self.queued:
                self.queued = True
                self.state_changed.emit()
            return

        # Let a due sleep timer stop playback before attempting a show switch.
        self._mw.sleep_timer._tick()
        if not self._is_content_playing():
            self._was_playing = False
            return
        self.switched = True
        self.state_changed.emit()
        self.switch_requested.emit(self.show_name)

    def report_error(self, message):
        self.error = str(message)
        self.state_changed.emit()
