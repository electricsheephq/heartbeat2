"""`/pulse` runs during a turn where Hermes can do that, and still registers where it can't."""
import pytest
from conftest import FakeCtx
from heartbeat2.registration import _register_surfaces


class Current(FakeCtx):
    """Hermes 1.0.2 and later."""
    def register_command(self, name, handler, description='', args_hint='', argument_mode=None, busy_policy=None):
        self.commands[name] = busy_policy


class Older(FakeCtx):
    def register_command(self, name, handler, description='', args_hint='', argument_mode=None):
        self.commands[name] = None


@pytest.mark.parametrize('ctx, policy', [(Current(), 'dispatch'), (Older(), None)])
def test_pulse_asks_to_run_during_a_turn_only_where_hermes_knows_how(ctx, policy):
    _register_surfaces(ctx, None)
    assert ctx.commands == {'pulse': policy}
