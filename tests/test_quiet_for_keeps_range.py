"""`/pulse quiet for 3h` is a pause on top of this chat's own quiet hours: when it is over, they apply again."""
from dataclasses import replace

import pytest

from heartbeat2 import commands
from heartbeat2.policy import Policy

from test_v043_status_settings import KEY, engine, runtime  # noqa: F401


@pytest.fixture
def e(runtime):  # noqa: F811
    e = runtime.get_engine()  # the clock is 12:00 UTC
    e.policy = replace(e.policy, quiet_hours=Policy().quiet_hours)
    return e


def window(e):
    return commands.quiet_window(e.store, e.policy, KEY, e.clock.now())


@pytest.mark.parametrize(('own', 'shown'), [('off', ''), ('08:00-11:00', '08:00-11:00')])
def test_the_chats_own_hours_apply_again_afterwards(e, runtime, own, shown):  # noqa: F811
    commands.handle('quiet ' + own, runtime)
    assert commands.handle('quiet for 3h', runtime) == 'Quiet for this chat: for 3h, until 15:00.'
    assert window(e) == (shown, 'chat override', e.clock.now() + 3 * 3600)
    commands.handle('quiet for 1h', runtime)  # a second one only changes the end
    e.clock.advance(3600)
    assert window(e) == (shown, 'chat override', None)
    e.clock.advance(10 * 3600)  # 23:00, inside the default quiet hours
    assert commands.quiet_until(e, KEY) is None


def test_the_reply_says_when_quiet_hours_follow(e, runtime):  # noqa: F811
    e.clock.advance(8 * 3600)  # 20:00
    said = commands.handle('quiet for 3h', runtime)
    assert said == 'Quiet for this chat: for 3h, until 23:00. Then your quiet hours follow, until Mon 08:00.'
    commands.handle('quiet off', runtime)
    assert commands.handle('quiet for 3h', runtime) == 'Quiet for this chat: for 3h, until 23:00.'


def test_status_shows_the_hold_although_quiet_hours_are_off(e, runtime):  # noqa: F811
    commands.handle('quiet off', runtime)
    assert 'quiet: off for this chat (override)' in commands.handle('status', runtime)
    commands.handle('quiet for 3h', runtime)
    end = commands._time(e, e.clock.now() + 3 * 3600)
    assert f'quiet: off for this chat (override), on until {end}' in commands.handle('status', runtime)
    e.clock.advance(3 * 3600)
    assert 'on until' not in commands.handle('status', runtime)


def test_an_end_far_away_has_a_date(e, runtime):  # noqa: F811
    commands.handle('quiet off', runtime)
    end = commands._time(e, e.clock.now() + 10 * 86400)
    assert commands.handle('quiet for 10d', runtime) == f'Quiet for this chat: for 10d, until {end}.'


def test_joined_ranges_stay(e, runtime):  # noqa: F811
    e.store.set_meta('quiet:' + KEY, '{"range": "01:00-02:00", "ranges": ["09:00-10:00"]}')
    commands.handle('quiet for 3h', runtime)
    e.clock.advance(4 * 3600)
    assert window(e) == ('01:00-02:00, 09:00-10:00', 'chat override', None)


def test_default_still_clears_everything(e, runtime):  # noqa: F811
    commands.handle('quiet off', runtime)
    commands.handle('quiet for 3h', runtime)
    commands.handle('quiet default', runtime)
    assert window(e)[0] == '22:00-08:00' and window(e)[2] is None
