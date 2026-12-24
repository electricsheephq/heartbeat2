"""Hermes' own session rows for the tests that run against a real Hermes (#321).

Written and read through Hermes' storage interface. `hermes_state.SessionDB`, which Hermes 1.3 removes, is used only on
versions that don't have the interface yet."""
import os
from importlib.util import find_spec
from types import SimpleNamespace


def require_hermes():
    import pytest  # Not at the top: the bench scripts run without it.
    if find_spec('persistence_assembly') is None and find_spec('hermes_state') is None:
        if os.environ.get('HEARTBEAT2_REQUIRE_HERMES') == '1':
            pytest.fail('HEARTBEAT2_REQUIRE_HERMES=1 but Hermes is not importable')
        pytest.skip('Hermes is not importable')


class _Recorder:
    """Forwards to a store and notes each text Hermes attaches to a stored user message."""

    def __init__(self, target, stamps):
        self._target, self._stamps = target, stamps

    def __getattr__(self, name):
        return getattr(self._target, name)

    def set_message_api_content(self, session_id, row_id, content, api_content):
        self._stamps.append((row_id, content, api_content))
        return self._target.set_message_api_content(session_id, row_id, content, api_content)


class _Rows:
    def __init__(self, store):
        self.store, self.stamps = store, []

    def close(self):
        self.store.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class _Interface(_Rows):
    def create(self, sid, source, parent=None, config=None):
        from persistence.conversation.sessions import NewSession
        self.store.sessions.create(NewSession(session_id=sid, source=source, parent_session_id=parent, model_config=config))

    def end(self, sid, reason):
        self.store.sessions.end(sid, reason)

    def parent(self, sid):
        return self.store.sessions.get(sid).parent_session_id

    def tip(self, sid):
        return self.store.lineage.tip(sid)

    def append(self, sid, role, content):
        from persistence.conversation.messages import NewMessage
        return self.store.messages.append(sid, NewMessage(role=role, content=content))

    def last(self, sid):
        row = self.store.messages.read_transcript(sid)[-1]
        return SimpleNamespace(content=row.content, api_content=row.api_content)

    def agent_fields(self):
        """What an agent holds of its store."""
        handle = _Recorder(self.store, self.stamps)
        handle.messages = _Recorder(self.store.messages, self.stamps)
        return {'_session_db': handle, 'persistence': handle}


class _SessionDB(_Rows):
    def create(self, sid, source, parent=None, config=None):
        self.store.create_session(sid, source, parent_session_id=parent, model_config=config)

    def end(self, sid, reason):
        self.store.end_session(sid, reason)

    def parent(self, sid):
        return self.store.get_session(sid)['parent_session_id']

    def tip(self, sid):
        return self.store.get_compression_tip(sid)

    def append(self, sid, role, content):
        return self.store.append_message(sid, role, content)

    def last(self, sid):
        row = self.store.get_messages(sid)[-1]
        return SimpleNamespace(content=row['content'], api_content=row.get('api_content'))

    def agent_fields(self):
        return {'_session_db': _Recorder(self.store, self.stamps)}


def hermes_rows(home):
    """The session rows of the Hermes profile in `home`, to close or to use with `with`. Creates its database when needed."""
    if find_spec('persistence_assembly') is None:
        from hermes_state import SessionDB
        return _SessionDB(SessionDB(db_path=home / 'state.db'))
    from persistence_assembly import open_persistence, profile_scope
    return _Interface(open_persistence(profile_scope(home=home), eager=True))
