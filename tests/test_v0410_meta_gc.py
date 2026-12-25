"""#54: gc removes per-occurrence meta keys together with their occurrences, and nothing else."""
import pytest

from heartbeat2 import fallback
from heartbeat2.model import Session
from test_store import seed, store  # noqa: F401  (fixture)

# Every meta key the plugin writes as '<prefix><occurrence id>'. A new per-occurrence key belongs here and in the store's list.
PREFIXES = ('accepted:', 'back_at:', 'engaged:', 'governed:', 'handoff_shown:', 'gate_input:', 'held_since:', 'ignored:', 'inject_failures:', 'hermes_tools:', 'model_refunded:',
            'not_before:', 'provider_error:', 'provider_error_at:', 'provider_trial:', 'recovered:', 'report_shown:', 'spend:', 'stop_hint_offered:', 'supersede_on_refund:',
            'backend_reinject:', 'prompt_digest:', 'failure_notice:', 'first_accepted_at:', 'owner_holds:', 'headsup:', 'long_wait:',
            'delivery_obligation:', 'undelivered:', 'reply_copy:', 'worked:', 'still_asked:')


def missed(store, wake, n):
    key = f"t:{n}"
    store.add_occurrence(wake.id, key)
    store.cas_occurrence(wake.id, key, "pending", "missed")
    return store.get_occurrence(wake.id, key)


@pytest.mark.parametrize("prefix", PREFIXES)
def test_gc_prunes_markers_of_occurrences_it_removed(store, clock, prefix):
    wake = seed(store)
    old, kept = missed(store, wake, 1000), missed(store, wake, 1001)
    store.set_meta(prefix + old.id, "1")
    store.set_meta(prefix + kept.id, "1")
    store.set_meta(prefix + wake.id + "/gone:1.5", "1")
    clock.advance(3 * 86400)
    # seed() leaves one live occurrence, so two keep exactly the newest terminal one.
    store.gc(ledger_days=30, keep_occurrences=2)
    assert store.get_occurrence(wake.id, old.dedupe_key) is None and store.get_occurrence(wake.id, kept.dedupe_key)
    assert store.get_meta(prefix + old.id) is None
    assert store.get_meta(prefix + wake.id + "/gone:1.5") is None
    assert store.get_meta(prefix + kept.id) == "1"


def test_gc_keeps_every_other_meta_key(store, clock):
    wake = seed(store)
    gone = wake.id + "/gone:1.5"
    others = {
        # Replay guards and per-wake, per-session and per-day keys are never occurrence markers.
        "human:abc": "1", f"nonhuman:{wake.session_key}:42": "1", "card:" + wake.id: "noop",
        "resume_after:" + wake.id: "1", "owner_report:sid": "{}", "quiet:" + wake.session_key: "{}",
        # '_' is a LIKE wildcard: these look like prefixed keys to a LIKE match, not to an exact one.
        "notXbefore:" + gone: "1", "reportXshown:" + gone: "1", "model-refunded:" + gone: "1",
        # A prefixed key with no occurrence id after it isn't a marker.
        "accepted:no-slash": "1", "governed:": "1",
        "stop_hint_shown": "1",
        "stop_hint_chat:" + wake.session_key: "1",
    }
    for key, value in others.items():
        store.set_meta(key, value)
    clock.advance(3 * 86400)
    store.gc(ledger_days=30)
    for key, value in others.items():
        assert store.get_meta(key) == value, key


def test_store_prunes_exactly_the_listed_prefixes():
    from heartbeat2.store import OCCURRENCE_META_PREFIXES
    assert set(OCCURRENCE_META_PREFIXES) == set(PREFIXES)


def test_gc_keeps_child_counters(store, clock):
    """A recovered turn can stay bound to an old occurrence after gc removes its row; its child limit must still hold (#54 review)."""
    wake = seed(store)
    old, kept = missed(store, wake, 1000), missed(store, wake, 1001)
    counters = {f"children:{old.id}:1": "2", f"children:{kept.id}:3": "1", f"children:{wake.id}/gone:1.5:1": "1"}
    for key, value in counters.items():
        store.set_meta(key, value)
    clock.advance(3 * 86400)
    store.gc(ledger_days=30, keep_occurrences=2)
    assert store.get_occurrence(wake.id, old.dedupe_key) is None
    for key, value in counters.items():
        assert store.get_meta(key) == value, key


def test_fix1_gc_removes_fallback_hints_for_removed_chats(store, clock):
    wake = seed(store)
    store.upsert_session(Session(wake.session_key, 'telegram', 'dm', '61'))
    live = 'fallback_hint:' + wake.session_key
    gone = 'fallback_hint:agent:main:telegram:dm:gone'
    store.set_meta(live, wake.id)
    store.set_meta(gone, 'missing')
    fallback.expire(store, clock.now())
    assert store.get_meta(gone) is None
    assert store.get_meta(live) == wake.id
