"""Constrain bridge and postcard text readers and check live rendering surfaces."""
import ast
from dataclasses import replace
from pathlib import Path
import re
from types import SimpleNamespace as NS

from heartbeat2 import commands, own_time_file, tool
from heartbeat2.desk import held_report_lines
from heartbeat2.notifier import notice_text
from test_bridge import THREAD, bridge, mark, start_private
from test_engine import KEY, admit, arm, end, engine, pending
from test_own_time_spans import open_span
from test_postcards import finish, owner
from test_v03_u3 import own

READERS = {
    'bridge_threads_text': {('bridge.py', 'bridge_context'), ('bridge.py', 'bridge_op')},
    'postcards_text': {('bridge.py', 'bridge_context'), ('bridge.py', 'bridge_op'),
                       ('intake.py', '_pre_llm_call')},
    'postcard_select': {('store.py', 'postcards_text')},
}
PRIVATE_KEYS = {
    ('grants.py', 'private_chat'), ('commands.py', '_grant_command'),
    ('grants.py', 'close_private_group'),  # It only ever turns the mark off.
    ('grants.py', 'private_status'),  # It reads the flag, never private text.
    ('commands.py', '_private_command'), ('store.py', '_fold_chat_meta'),
}
# UPDATE needs a SET clause to distinguish SQL from the tool's command help.
SQL = re.compile(
    r'\b(?:SELECT|INSERT INTO|UPDATE(?=[^;]*\bSET\b)|DELETE FROM|CREATE TABLE|CREATE (?:UNIQUE )?INDEX)\b',
    re.I,
)
TABLES = re.compile(r'\b(?:spans|bridge_threads|postcards)\b', re.I)
COLUMNS = re.compile(r'\b(?:stopped_at|pointer|title|text)\b', re.I)


def violations(path, tree):
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    for node in ast.walk(tree):
        enclosing = parents.get(node)
        while enclosing is not None and not isinstance(enclosing, (ast.FunctionDef, ast.AsyncFunctionDef)):
            enclosing = parents.get(enclosing)
        function = enclosing.name if enclosing else None
        location = path, function
        symbol = (node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name)
                  else node.name.rsplit('.', 1)[-1] if isinstance(node, ast.alias) else None)
        if symbol in READERS and location not in READERS[symbol]:
            yield symbol, node.lineno
        if symbol in {'_private_command', '_grant_command', 'capture_invocation', 'take_invocation', 'authorize'}:
            if path not in {'grants.py', 'commands.py', 'registration.py'}:
                yield symbol, node.lineno
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        value = node.value
        if ('private_chat:' in value or 'private_message:' in value) and location not in PRIVATE_KEYS:
            yield 'private chat meta', node.lineno
        if SQL.search(value):
            if TABLES.search(value):
                parent = parents.get(node)
                schema = isinstance(parent, ast.Assign) and any(
                    isinstance(target, ast.Name) and target.id == '_SCHEMA' for target in parent.targets)
                method = function and function.startswith(('span_', 'bridge_', 'postcard_'))
                if path != 'store.py' or not (schema or method):
                    yield 'private table SQL', node.lineno
                if path != 'store.py' and COLUMNS.search(value):
                    yield 'private column SQL', node.lineno
            elif path != 'store.py' and re.search(r'\b(?:stopped_at|pointer|title)\b', value, re.I):
                yield 'thread column SQL', node.lineno


def test_private_text_readers_sql_and_flag_writers_are_confined():
    observed = set()
    for path in sorted(Path(tool.__file__).parent.rglob('*.py')):
        tree = ast.parse(path.read_text())
        assert not list(violations(path.name, tree)), path
        observed.update(node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute))
    assert 'bridge_threads_text' in observed
    # Guard the scanner as well as today's call sites, including the deferred postcard names.
    for source in [
        'def render(store): return store.bridge_threads_text()',
        'def render(store): return store.postcards_text()',
        'from heartbeat2.store import postcards_text as cards',
        'def render(store): return store.connection.execute("SELECT text FROM postcards")',
        'def render(store): return store.connection.execute("SELECT title, pointer, stopped_at FROM bridge_threads")',
        'def render(store): return store.connection.execute("SELECT id FROM spans")',
        'def render(store): return store.connection.execute("update bridge_threads set title = ?")',
        'def tool(store): store.set_meta("private_chat:" + key, "1")',
    ]:
        assert list(violations('desk.py', ast.parse(source))), source
    assert list(violations('store.py', ast.parse('def export(): return "SELECT * FROM postcards"')))
    assert 'private' not in tool.PARAMETERS['properties']['action']['enum']


def test_lowercase_private_sql_mutant_is_rejected():
    tree = ast.parse('def render(store): return store.connection.execute("select title from bridge_threads")')
    assert ('private column SQL', 1) in list(violations('desk.py', tree))


def test_thread_and_postcard_canaries_never_enter_operational_surfaces(engine, monkeypatch, caplog, tmp_path):
    e, s = engine, engine.store
    mark(e)
    card = 'Canary postcard body'
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    source = workspace / 'postcards.md'
    source.write_text(card + ' from import')
    monkeypatch.setattr(own_time_file, '_workspace', lambda _: workspace)
    w = own(e)
    thread = s.bridge_set(**THREAD)
    assert s.postcard_insert(KEY, [card], state='tucked', source='own_time')['ok']
    span, span_receipt = open_span(e, turns=2)

    watcher = arm(e, 'file', title='Held watcher')
    o = pending(e, watcher, 'held-watch')
    s.claim(watcher.id, o.dedupe_key, epoch=e.epoch, pid=1)
    s.start(watcher.id, o.dedupe_key, attempt=1)
    s.update_occurrence(watcher.id, o.dedupe_key, 'started', attempt=1,
                     held_reason='message_held:quiet_hours', notify=True, summary='Safe watcher result')
    s.finish(watcher.id, o.dedupe_key, attempt=1, outcome='progress', delivered=False, force_silent=True)
    held, _ = held_report_lines(s, KEY)
    assert 'Safe watcher result' in str(held)

    with caplog.at_level('DEBUG', logger='heartbeat2'):
        context = start_private(e, w, f'span:{span.id}:1')
        assert all(text in context['context'] for text in THREAD.values())
        assert card in context['context']
        assert bridge(e, 'list')['threads'][0]['title'] == THREAD['title']
        surfaces = {'wake': e.ctx.calls[-1][0], 'held': held, 'span receipt': span_receipt}
        surfaces['set'] = bridge(e, 'set', **THREAD)
        surfaces['shelve'] = bridge(e, 'shelve')
        surfaces['switch'] = bridge(e, 'switch', id=thread)
        surfaces['done'] = bridge(e, 'done', id=thread)
        surfaces['tuck'] = bridge(e, 'tuck', text=card + ' newly tucked')
        surfaces['tuck to withdraw'] = bridge(e, 'tuck', text=card + ' to withdraw')
        surfaces['withdraw'] = bridge(e, 'withdraw', id=surfaces['tuck to withdraw']['id'])
        surfaces['import'] = bridge(e, 'import', path=source.name, split='rule')
        assert surfaces['tuck']['state'] == 'tucked'
        assert surfaces['withdraw']['state'] == 'withdrawn'
        assert surfaces['import'] == {'ok': True, 'imported': 1, 'duplicates_skipped': 0}
        chat = s.get_session(KEY)
        e.arm_report_back(KEY)
        report = next(w for w in s.list_wakes(KEY) if w.trigger_json.get('report_back'))
        surfaces['report back'] = e.render_occurrence(report, pending(e, report, 'waiting'), chat,
                                                      held_reports='\n'.join(held))
        assert 'Safe watcher result' in surfaces['report back']
        surfaces['notifier'] = notice_text(e, replace(chat, platform='desktop'),
                                           [(w, o, {})], e.clock.now())
        assert 'app window is closed' in surfaces['notifier']
        monkeypatch.setattr(commands, 'session_env',
                            lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')
        runtime = NS(get_engine=lambda: e)
        for command in ('status', 'why ' + w.id, 'list', 'desk', 'test ' + w.id, 'ledger', 'span'):
            surfaces[command] = commands.handle(command, runtime)
            assert surfaces[command] and not surfaces[command].startswith('Error:')
        for action in ('desk', 'list'):
            surfaces['tool ' + action] = e.tool.handle({'action': action}, session_id='sid')
        surfaces['respond'] = e.tool.handle({'action': 'respond', 'outcome': 'no_change',
                                             'notify': False}, session_id='sid')
        assert surfaces['respond']['ok']
        end(e)
        admit(e, mid='owner-canary')
        context = owner(e, proof=False, stamp=False, mid='owner-canary')
        assert card + ' newly tucked' in context['context']
        finish(e)
        surfaces['logs'] = caplog.text
        surfaces['log records'] = [record.getMessage() for record in caplog.records]
        for surface, output in surfaces.items():
            for canary in (*THREAD.values(), card):
                assert canary not in str(output), surface
