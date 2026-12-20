"""The day's commercial roster: a small pool that changes a little each day.

Like real TV, breaks keep airing the same group of commercials for a while,
and the group slowly changes as some leave and new ones arrive.

* The pool holds ``pool_size`` commercials, picked at random to start.
  Everything else waits in a line (shuffled to start). Commercials found
  later go to the front of the line.
* Breaks pick from the pool completely at random (never the same
  commercial twice in one break).
* A day runs 4:00 AM to 4:00 AM. The first time the roster is checked after
  a day ends, it changes once (however many days passed):

  - If nothing from the pool played, nothing changes; play counts carry on.
  - Otherwise choose ``i`` = 1 or 2 at random. Only commercials that played
    can leave (``z``). If ``z`` has exactly ``i`` members they all leave.
    Otherwise sort ``z`` by plays (most first, ties in random order), keep
    the top half rounded up, and remove ``i`` of those at random (fewer if
    the half is smaller).
  - The same number come in from the front of the line; those removed go to
    the back of it. Play counts start over for the new pool.
"""

import json
import math
import os
import random
from datetime import date, datetime, timedelta

DAY_STARTS_AT_HOUR = 4
DEFAULT_POOL_SIZE = 16


def roster_day(now):
    """The roster day ``now`` belongs to (a day runs 4 AM to 4 AM)."""
    return (now - timedelta(hours=DAY_STARTS_AT_HOUR)).date()


class CommercialRoster:
    def __init__(self, path, *, rng=None):
        self.path = path
        self.rng = rng or random.Random()
        self.pool = []
        self.waiting = []
        self.plays = {}
        self.day = None
        self._load()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _load(self):
        try:
            with open(self.path, encoding='utf-8') as handle:
                data = json.load(handle)
        except (OSError, ValueError, TypeError):
            return
        if not isinstance(data, dict):
            return
        self.pool = [str(p) for p in data.get('pool', []) if isinstance(p, str)]
        self.waiting = [str(p) for p in data.get('waiting', []) if isinstance(p, str) and p not in self.pool]
        plays = data.get('plays', {})
        if isinstance(plays, dict):
            self.plays = {str(k): int(v) for k, v in plays.items()
                          if k in self.pool and isinstance(v, int) and v > 0}
        try:
            self.day = date.fromisoformat(data['day']) if data.get('day') else None
        except (TypeError, ValueError):
            self.day = None

    def save(self):
        data = {'pool': self.pool, 'waiting': self.waiting, 'plays': self.plays,
                'day': self.day.isoformat() if self.day else None}
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as handle:
                json.dump(data, handle, indent=1)
            os.replace(tmp, self.path)
        except OSError:
            pass

    # ------------------------------------------------------------------
    # Keeping up with the files on disk and the pool size
    # ------------------------------------------------------------------

    def sync(self, files, pool_size, now=None):
        """Match the roster to the commercial files on disk and run the daily change.

        Returns the daily change as ``(removed, added)`` when one happened, else ``None``.
        """
        now = now or datetime.now()
        files = list(dict.fromkeys(str(f) for f in files))
        on_disk = set(files)
        before = (list(self.pool), list(self.waiting), dict(self.plays), self.day)

        self.pool = [p for p in self.pool if p in on_disk]
        self.waiting = [p for p in self.waiting if p in on_disk]
        self.plays = {p: n for p, n in self.plays.items() if p in self.pool}
        known = set(self.pool) | set(self.waiting)
        new = [p for p in files if p not in known]
        self.rng.shuffle(new)
        if not known:
            self.waiting = new          # First run: everything starts shuffled in line.
        else:
            self.waiting = new + self.waiting  # Newly found commercials go to the front.

        pool_size = max(1, int(pool_size))
        while len(self.pool) < pool_size and self.waiting:
            self.pool.append(self.waiting.pop(0))
        if len(self.pool) > pool_size:
            extra = self.rng.sample(self.pool, len(self.pool) - pool_size)
            self.pool = [p for p in self.pool if p not in extra]
            for p in extra:
                self.plays.pop(p, None)
            self.waiting.extend(extra)

        change = None
        today = roster_day(now)
        if self.day is None:
            self.day = today
        elif today > self.day:
            change = self._daily_change()
            self.day = today

        if (list(self.pool), list(self.waiting), dict(self.plays), self.day) != before:
            self.save()
        return change

    # ------------------------------------------------------------------
    # The daily change
    # ------------------------------------------------------------------

    def choose_removals(self, i):
        """Which commercials leave the pool when ``i`` (1 or 2) are to be replaced."""
        z = [p for p in self.pool if self.plays.get(p, 0) > 0]
        if len(z) == i:
            return list(z)
        shuffled = list(z)
        self.rng.shuffle(shuffled)  # Random order among equal play counts.
        ranked = sorted(shuffled, key=lambda p: self.plays[p], reverse=True)
        top_half = ranked[:math.ceil(len(ranked) / 2)]
        return self.rng.sample(top_half, min(i, len(top_half)))

    def _daily_change(self):
        if sum(self.plays.get(p, 0) for p in self.pool) == 0 or not self.waiting:
            return None
        removed = self.choose_removals(self.rng.choice((1, 2)))
        removed = removed[:len(self.waiting)]
        added = [self.waiting.pop(0) for _ in removed]
        self.pool = [p for p in self.pool if p not in removed] + added
        self.waiting.extend(removed)
        self.plays = {}
        return removed, added

    # ------------------------------------------------------------------
    # Breaks
    # ------------------------------------------------------------------

    def pick(self, count):
        """``count`` different commercials from the pool, completely at random."""
        count = min(max(0, int(count or 0)), len(self.pool))
        return self.rng.sample(self.pool, count)

    def note_played(self, path):
        path = str(path)
        if path in self.pool:
            self.plays[path] = self.plays.get(path, 0) + 1
            self.save()
