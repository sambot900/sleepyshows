"""TV Vibe break planning: what plays between shows.

A break between episodes runs::

    interlude > commercial(s) > interlude > bump > (next show)

and the break before the first show of a session (or after a manual jump)::

    interlude > bump > (show)

How many commercials play depends on the length of the episode that just
ended, capped by how many commercial files exist. Without commercials, the
break uses a single interlude. Any part the user excludes is left out.
"""

MINUTE = 60


def commercials_for_episode(seconds):
    """Commercials after an episode of ``seconds`` length (``None``: unknown -> 0)."""
    if not seconds or seconds < 10 * MINUTE:
        return 0
    if seconds < 25 * MINUTE:
        return 1
    if seconds <= 40 * MINUTE:
        return 2
    return 3


def commercial_cap(file_count):
    """Most commercials per break for a library of ``file_count`` commercials."""
    if file_count <= 0:
        return 0
    if file_count <= 5:
        return 1
    if file_count <= 8:
        return 2
    return 3


def plan_break(*, last_episode_seconds=None, after_episode=True, include_interludes=True,
               include_bumps=True, include_commercials=True, commercial_files=0,
               skip_first_interlude=False):
    """Return the break as a list of ``'interlude'``, ``'commercial'`` and ``'bump'`` steps.

    ``after_episode``: the break follows an episode that just ended naturally
    (commercials only play then). ``skip_first_interlude``: a playlist
    interlude just played, so the break should not open with another.
    """
    commercials = 0
    if after_episode and include_commercials:
        commercials = min(commercials_for_episode(last_episode_seconds), commercial_cap(commercial_files))

    steps = []
    if include_interludes:
        steps.append('interlude')
    if commercials:
        steps.extend(['commercial'] * commercials)
        if include_interludes:
            steps.append('interlude')
    if include_bumps:
        steps.append('bump')
    if skip_first_interlude and steps and steps[0] == 'interlude':
        steps.pop(0)
    return steps
