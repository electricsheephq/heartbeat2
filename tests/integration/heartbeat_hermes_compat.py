"""Hermes API compatibility for the real integration fixtures."""
from importlib import import_module


def consecutive_user_merger():
    legacy = import_module('agent.agent_runtime_helpers')
    if hasattr(legacy, '_merge_consecutive_users'):
        return legacy._merge_consecutive_users
    return import_module('session_rules.turns')._merge_consecutive_users
