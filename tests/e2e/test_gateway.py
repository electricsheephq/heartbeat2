"""Acceptance scenarios against a real gateway and real Telegram adapter."""
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest


class Finding(AssertionError):
    """Only a reproduced named product defect may satisfy an expected-failure gate."""


# One Hermes tool-progress bubble for the pulse tool, nothing else.
PROGRESS_BUBBLE = re.compile(r"⚙️ pulse(?:\.\.\.|: [^\n]*)?")
# Hermes 0.23.x's own notice for an automated delivery a restart interrupted (gateway/delivery_ledger.py
# RECOVERED_MARKER + agent/turn_failure_copy.py); exact text, so any other recovered text still fails.
HERMES_INTERRUPTED_NOTICE = ("♻️ Recovered reply — the gateway restarted during delivery, so this may be a duplicate:\n\n"
                             "An automated delivery was interrupted and was not run again. Some actions may already "
                             "have run; verify their effects.")


def record_latency(rig, due_at, wall_offset):
    """Stand-in Call.at is monotonic; DB due/matched_at is wall time."""
    received = min(c.at for c in rig.driver.sends(rig.driver.user_id)
                   if c.at >= due_at-wall_offset and
                   'WAKE-DELIVERED' in str(c.params.get('text', '')).replace('\\', ''))
    row = {'cell': rig.name, 'due_or_match_at': due_at,
           'visible_at': received+wall_offset, 'raw_due_to_visible_s': received-(due_at-wall_offset)}
    print('E2E_LATENCY '+json.dumps(row, sort_keys=True))
    return row


def busy_case(make_rig, *, mode="queue", command=False, photo=False):
    rig = make_rig(busy=mode)
    # Queue mode makes a later owner turn; steer/redirect fold the owner into the
    # current wake, where even notify=false MUST allow the direct owner answer.
    rig.director.notify = mode == "queue" and not command and not photo
    rig.director.busy = mode
    rig.director.final = "WAKE-OWNER-ANSWER"
    before_events = len(rig.events())
    before_human = rig.session()["last_human_at"]
    rig.busy_action("/steer OWNER-BUSY" if command else "OWNER-BUSY", photo=photo)
    wid = rig.arm()
    row = rig.settled(wid)
    rig.assert_tools_ok()
    rig.human_once(before_events, before_human, unanswered=0)
    assert len(rig.director.wake_starts) == 1
    if mode == "interrupt" and rig.opener_retried():
        # The owner's interrupt can drop the wake turn's first model request mid-stream, and Hermes retries the same
        # request. HeartBeat still claimed and injected the wake once, and the owner sees one answer.
        assert row["attempt"] == 1, row
        assert rig.injections() == 1  # HeartBeat's own count, from the gateway log, whatever Hermes sends.
        assert sum("WAKE-OWNER-ANSWER" in t for t in rig.texts()) == 1, rig.texts()
    else:
        assert len(rig.wake_openers()) == 1
    if not photo:
        assert any("WAKE-OWNER-ANSWER" in t for t in rig.texts()), rig.texts()
    return rig, row


def test_owner_at_wake_delivers_once(make_rig):
    rig = make_rig()
    wall_offset = time.time()-time.monotonic()
    wid = rig.arm()
    due_at = next(w['next_due_at'] for w in rig.rows('wakes') if w['id'] == wid)
    before = rig.visible_ids()
    row = rig.settled(wid)
    shown = [s for s in rig.new_visible(before) if "HeartBeat 2.0:" not in s]
    assert len(shown) == 1 and "WAKE-DELIVERED" in shown[0], shown
    assert row["state"] == "done" and row["delivered"] == 1, row
    assert len(rig.director.wake_starts) == 1
    assert len(rig.wake_openers()) == 1
    record_latency(rig, due_at, wall_offset)
    rig.assert_tools_ok()


@pytest.mark.parametrize("loud", [False, True], ids=["default", "tool-progress-reasoning"])
def test_silent_verdict_shows_nothing(make_rig, loud):
    rig = make_rig(loud=loud)
    if loud:
        from tests.e2e.core.history._helpers import Script
        from tests.fakes.fake_llm_provider import Text, ToolCall

        before_control = rig.visible_ids()

        def progress_visible(record):
            rig.wait(lambda: any(PROGRESS_BUBBLE.fullmatch(t)
                                 for t in rig.new_visible(before_control)),
                     "owner tool-progress positive control", 20)
            return Text("PROGRESS-CONTROL-DONE")

        script = Script()
        script.actions = [ToolCall("pulse", {"action": "list"}), progress_visible]
        rig.llm._responder = script
        try:
            rig.owner("list wakes for display control", "PROGRESS-CONTROL-DONE")
            script.raise_errors("tool-progress positive control")
        finally:
            rig.llm._responder = rig.director
    rig.director.notify = False
    rig.director.reasoning = "E2E reasoning fixture"
    wid = rig.arm()
    before = rig.visible_ids()
    row = rig.settled(wid)
    rig.assert_tools_ok()
    assert row["state"] == "done" and row["outcome"] == "no_change", row
    assert row["notify"] == 0 and row["delivered"] == 0, row
    shown = [t for t in rig.new_visible(before) if "HeartBeat 2.0:" not in t]
    if loud:
        # README "Silence covers the final reply": with tool progress on, Hermes may
        # post its own progress bubble for the wake's pulse call (timing-dependent;
        # upstream NousResearch/hermes-agent#136825). No reply or reasoning text may show.
        shown = [t for t in shown if not PROGRESS_BUBBLE.fullmatch(t)]
    assert shown == [], shown


def test_owner_message_during_wake_queue(make_rig):
    busy_case(make_rig, mode="queue")


def test_owner_message_during_wake_interrupt(make_rig):
    busy_case(make_rig, mode="interrupt")


def test_owner_steer_during_wake(make_rig):
    busy_case(make_rig, command=True)


def hermes_runs_plugin_commands_mid_turn():
    """Hermes v1.0.2 lets a plugin command run during a turn (`busy_policy`, hermes_cli/plugins_context.py)."""
    path = Path(os.environ.get("HEARTBEAT2_E2E_HERMES", "")) / "hermes_cli" / "plugins_context.py"
    try:
        return "busy_policy" in path.read_text(encoding="utf-8")
    except OSError:
        return False


@pytest.mark.xfail(not hermes_runs_plugin_commands_mid_turn(), strict=True, raises=Finding,
                   reason="Hermes drops a plugin command sent during a turn (upstream NousResearch/hermes-agent#131051)")
def test_pulse_command_during_a_running_turn(make_rig):
    rig = make_rig()
    later = rig.arm("e2e-later", "2h")
    before_events, before_human = len(rig.events()), rig.session()["last_human_at"]
    during = {}

    def cancel(record):
        # Runs while the model request is open, so what it sees happened during the turn.
        before = rig.visible_ids()
        rig.driver.dm(f"/pulse cancel {later}")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not (during.get("answered") and during["status"] == "cancelled"):
            during["answered"] = any(later in t for t in rig.new_visible(before))
            during["status"] = rig.rows("wakes", "WHERE id=?", (later,))[0]["status"]
            time.sleep(0.2)
        return rig.director.respond()

    rig.director.action = cancel
    wid = rig.arm()
    row = rig.settled(wid)
    rig.assert_tools_ok()
    # On every version the command leaves the running turn alone and isn't a reply.
    assert row["state"] == "done" and row["delivered"] == 1, row
    assert len(rig.events()) == before_events and rig.session()["last_human_at"] == before_human
    if during["status"] != "cancelled":
        raise Finding("/pulse was not carried out while the turn ran")  # older Hermes hands it to the model as text
    assert not any("/pulse cancel" in json.dumps(r) for r in rig.llm.main_requests())
    assert during["answered"], "/pulse cancelled the wake but gave no answer during the turn"


def test_steer_in_setup_window(make_rig):
    rig = make_rig(barrier=True)
    before_events = len(rig.events())
    before_human = rig.session()["last_human_at"]
    wid = rig.arm()
    rig.wait(lambda: (rig.root / "barrier.entered").exists(), "pre_llm_call setup barrier", 90)
    # This hook runs before heartbeat2 sets busy_since, with the agent already published.
    assert rig.session()["busy_since"] is None
    before = rig.visible_ids()
    rig.driver.dm("/steer OWNER-SETUP")
    rig.wait(lambda: any("OWNER-SETUP" in t for t in rig.new_visible(before)), "setup steer accepted", 20)
    # Still before heartbeat2's pre_llm_call: an abandoned barrier would take the busy path.
    assert rig.session()["busy_since"] is None
    (rig.root / "barrier.release").touch()
    rig.settled(wid)
    rig.assert_tools_ok()
    rig.human_once(before_events, before_human)


def test_stop_during_wake(make_rig):
    rig = make_rig()
    before_events = len(rig.events())

    def stop(record):
        rig.driver.dm("/stop")
        rig.wait(lambda: any(o["state"] == "interrupted" for o in rig.rows("occurrences")),
                 "stop interrupts occurrence", 20)
        from tests.fakes.fake_llm_provider import Text

        return Text("STOPPED-WAKE-MUST-NOT-SHOW")

    rig.director.action = stop
    wid = rig.arm()
    rig.after_stop()
    row = rig.settled(wid, ("interrupted",))
    rig.director.wake_script.raise_errors("stop")
    assert not row["error"].startswith("provider_error"), row
    wake = next(w for w in rig.rows("wakes") if w["id"] == wid)
    assert wake["error_streak"] == 0
    assert sum(r["errors"] for r in rig.rows("ledger")) == 0
    rig.tick_barrier()
    assert len(rig.director.wake_starts) == 1
    assert len(rig.wake_openers()) == 1, "stopped wake was sent to the model again"
    assert not any("WAKE-DELIVERED" in t for t in rig.texts())
    # /stop is an owner action; it may clear mute, but must never add a provider error.
    assert len(rig.events()) == before_events + 1
    assert not any("STOPPED-WAKE-MUST-NOT-SHOW" in t for t in rig.texts())


def test_owner_photo_during_wake(make_rig):
    rig, row = busy_case(make_rig, photo=True)
    assert any(part.get("type") in {"image_url", "input_image"}
               for req in rig.llm.main_requests() for m in req["messages"]
               if isinstance(m.get("content"), list) for part in m["content"]), "model never saw image"


def test_owner_photo_interrupts_a_reminder_that_then_comes_again(make_rig):
    """With Hermes' default `busy_input_mode: interrupt` a photo or a voice note stops the running turn, under the same
    reason as /stop (#458). The reminder had said nothing yet, so it comes back ten minutes later."""
    rig = make_rig(busy="interrupt")
    rig.director.busy = "interrupt"
    rig.busy_action(photo=True)
    wid = rig.arm()
    row = rig.settled(wid, ("done", "interrupted"))
    wake = next(w for w in rig.rows("wakes") if w["id"] == wid)
    if row["state"] == "done":  # This Hermes let the turn finish first: then the reminder must have been said.
        assert row["delivered"] == 1, row
        return
    row = rig.occurrence(wid)  # Hermes before 0.23 shows HeartBeat the photo only after the turn's end.
    assert row["error"] == "owner_message", (row, wake)
    assert wake["status"] == "active" and wake["error_streak"] == 0, wake
    assert 0 < wake["next_due_at"] - time.time() <= 601, wake


def test_midturn_compaction_carrier(make_rig):
    from tests.fakes.fake_llm_provider import Text, ToolCall

    rig = make_rig(busy="steer", config={"compression": {
        "enabled": True, "threshold_tokens": 15000, "protect_first_n": 1, "protect_last_n": 8}})
    # Put compressible material BEFORE the owner row so the real compressor
    # carries that row in its lean tail instead of dropping it into the summary.
    for i in range(3):
        token = f"bulk{i}"
        rig.director.script(token, Text(f"BULK-{i} " + " ".join(f"detail-{i}-{j}" for j in range(1800)),
                                        chunk_chars=2000))
        rig.owner(f"earlier details [in:{token}]", f"BULK-{i}")
    # Establish an actual Hermes ORIGIN row BEFORE the wake. Compaction must carry it
    # without treating it as a new owner reply or un-silencing a later silent wake.
    def carried_owner(record):
        before = rig.visible_ids()
        rig.driver.dm("/steer OWNER-CARRIER")
        rig.wait(lambda: any("OWNER-CARRIER" in t for t in rig.new_visible(before)), "carrier steer ack", 20)
        return ToolCall("pulse", {"action": "list"})

    # Director's owner queues do not execute callbacks; Script supplies arrival timing.
    from tests.e2e.core.history._helpers import Script

    script = Script()
    script.actions = [carried_owner, Text("CARRIER-CREATED")]
    original = rig.llm._responder
    rig.llm._responder = script
    rig.owner("make a carried owner row [in:carrier]", "CARRIER-CREATED")
    script.raise_errors("carrier creation")
    rig.llm._responder = original
    assert any("OWNER-CARRIER" in str(r) and "Gateway message origin" in str(r) for r in rig.llm.main_requests())
    before_events, before_human = len(rig.events()), rig.session()["last_human_at"]
    rig.director.notify = False
    rig.director.wake_script.actions = [ToolCall("pulse", {"action": "list"}),
                                         ToolCall("pulse", {"action": "list"}), rig.director.respond()]
    rig.llm.prompt_tokens_fn = lambda body: 20000 if any("⟦pulse o:" in str(m.get("content"))
                                                        for m in body["messages"]) else 100
    wid = rig.arm()
    before = rig.visible_ids()
    aux_before = len(rig.llm.aux_requests())
    row = rig.settled(wid)
    rig.assert_tools_ok()
    assert len(rig.llm.aux_requests()) > aux_before, "midturn compaction did not run"
    assert "E2E-COMPACTION-SUMMARY" not in str(rig.director.wake_requests[0]), "compaction ran before the wake turn"
    assert any("E2E-COMPACTION-SUMMARY" in str(r) for r in rig.director.wake_requests), "no summary on wake wire"
    assert any("E2E-COMPACTION-SUMMARY" in str(r) and "OWNER-CARRIER" in str(r)
               for r in rig.director.wake_requests), "compaction dropped owner row; carrier path not exercised"
    assert len(rig.events()) == before_events, "carried owner row recounted"
    assert rig.session()["last_human_at"] == before_human
    assert row["delivered"] == 0 and not any("WAKE-DELIVERED" in t for t in rig.new_visible(before)), "false fold"


def test_restart_with_pending_wake(make_rig):
    from tests.fakes.fake_llm_provider import Hang

    rig = make_rig()
    wid = rig.arm()
    assert rig.rows("wakes")[0]["next_due_at"] > time.time()
    rig.gateway.stop(timeout=15)
    # Hermes deliberately returns 1 for an unplanned SIGTERM so supervisors revive it.
    assert rig.gateway.proc.returncode in {0, 1}
    rig.gateway.start(timeout=50)
    row = rig.settled(wid)
    assert row["attempt"] == 1 and len(rig.director.wake_starts) == 1
    assert sum("WAKE-DELIVERED" in t for t in rig.texts()) == 1
    arrived = threading.Event()

    def hanging(record):
        arrived.set()
        return Hang(seconds=40)

    rig.director.action = hanging
    second = rig.arm("crash-started", delay="5s")
    assert arrived.wait(30), "second wake never reached provider"
    assert rig.occurrence(second)["state"] == "started"
    rig.crash()
    visible_before = rig.visible_ids()
    rig.gateway.start(timeout=50)
    # A status command here can supersede Hermes's queued native auto-resume and
    # hide the replay. Observe recovery without any inbound control/model traffic.
    row = rig.wait(lambda: (o if (o := rig.occurrence(second)) and o["state"] == "interrupted" else None),
                   "crashed wake recovers as interrupted", 30)
    rig.tick_barrier(seconds=20)
    assert row["attempt"] == 1 and len(rig.director.wake_starts) == 2
    # Hermes may replay at the model (NousResearch/hermes-agent#137358).
    # heartbeat2 must silence the turn without adopting/delivering the occurrence.
    # Hermes 0.23.x's delivery ledger posts its own notice for an automated delivery that a
    # restart interrupted (gateway/delivery_ledger.py RECOVERED_MARKER). That copy is Hermes core's,
    # not the plugin's; anything else visible is a plugin leak.
    shown = rig.new_visible(visible_before)
    if rig.session_authority():
        shown = [t for t in shown if t != HERMES_INTERRUPTED_NOTICE]
    assert not shown, "crash-resumed turn emitted visible text"
    assert rig.occurrence(second)["delivered"] == 0
    # Older Hermes replays the interrupted turn and the plugin silences it (resumed_after_restart);
    # Hermes 0.23.x does not run it again and posts its recovered-reply notice instead.
    # Either way the model never answered, so nothing was done and the owner's reminder comes back later.
    wake = next(w for w in rig.rows("wakes") if w["id"] == second)
    assert wake["status_reason"] == ("" if rig.session_authority() else "resumed_after_restart"), wake
    assert wake["status"] == "active" and wake["next_due_at"] > time.time(), wake
    assert sum("WAKE-DELIVERED" in t for t in rig.texts()) == 1


def test_planned_restart_during_a_silent_wake(make_rig):
    """A planned stop marks the chat for resuming; the crash above doesn't get that far (#328)."""
    from tests.fakes.fake_llm_provider import Hang

    rig = make_rig()
    arrived = threading.Event()

    def hanging(record):
        arrived.set()
        return Hang(seconds=40)

    rig.director.action = hanging
    rig.director.notify = False
    wid = rig.arm("planned-restart", delay="5s")
    assert arrived.wait(60), "wake never reached provider"
    # Stop once the agent holds the turn, not in the first ~50 ms while Hermes still shows a placeholder: Hermes 0.21
    # then writes its failed-turn notice before the resume note, which is the path real restarts take (#345).
    time.sleep(0.5)
    assert rig.occurrence(wid)["state"] == "started"
    visible_before, requests_before = rig.visible_ids(), len(rig.llm.main_requests())
    rig.gateway.stop(timeout=30)
    rig.gateway.start(timeout=50)
    rig.wait(lambda: (o := rig.occurrence(wid)) and o["state"] == "interrupted", "wake recovers as interrupted", 30)
    rig.tick_barrier(seconds=20)
    # Hermes tells the chat itself that it is shutting down. Anything else visible is a plugin leak.
    shown = [t for t in rig.new_visible(visible_before)
             if t != HERMES_INTERRUPTED_NOTICE and not (t.startswith("⚠️") and "shutting down" in t)]
    assert not shown, "restart-resumed wake turn emitted visible text"
    assert rig.occurrence(wid)["delivered"] == 0
    reason = next(w for w in rig.rows("wakes") if w["id"] == wid)["status_reason"]
    if rig.session_authority():
        # Hermes settles the lost wake itself. If it ever runs it again, its resume note must match RESUME_NOTE.
        assert len(rig.llm.main_requests()) == requests_before, "Hermes replayed the interrupted wake"
    else:
        # Hermes 0.21 replays the interrupted turn. Its failed-turn notice proves the stop took the path of #345.
        with sqlite3.connect(f"file:{rig.gateway.hermes_home / 'state.db'}?mode=ro", uri=True, timeout=5) as con:
            notices = con.execute("SELECT count(*) FROM messages WHERE role='assistant' AND content LIKE ?",
                                  ("Your request was not processed.%",)).fetchone()[0]
        assert notices, "the stop landed before the agent held the turn"
        assert reason == "resumed_after_restart", reason


def hermes_settles_skipped_turns():
    """Hermes v1.0.7 fires on_session_end when an early return, exception or interrupt skips the turn finalizer
    (agent/turn_observer_lifecycle.py). Before it, a provider error left the wake started and the chat busy."""
    path = Path(os.environ.get("HEARTBEAT2_E2E_HERMES", "")) / "agent" / "turn_observer_lifecycle.py"
    try:
        return "observe_turn_completion" in path.read_text(encoding="utf-8")
    except OSError:
        return False


@pytest.mark.xfail(not hermes_settles_skipped_turns(), strict=True, raises=Finding,
                   reason="provider error leaves occurrence started and busy after gateway idle (#136749)")
def test_provider_error_backoff(make_rig):
    rig = make_rig()
    rig.director.error = True
    wid = rig.arm()
    rig.wait(lambda: any(r["key"].startswith("provider_error:") and r["value"] == "server"
                         for r in rig.rows("meta")), "wake provider failure recorded", 90)
    rig.gateway.wait_idle(timeout=30)
    row = rig.occurrence(wid)
    health = next(r["value"] for r in rig.rows("meta") if r["key"] == "provider_health")
    import json

    assert json.loads(health)["until"] > time.time(), health
    rig.tick_barrier()
    assert len(rig.director.wake_starts) == 1 and row["attempt"] == 1
    assert rig.injections() == 1
    # Hermes may omit on_session_end on API failure: settlement then waits for the
    # HERMES_AGENT_TIMEOUT fallback (default 30 minutes), outside this scenario's bound.
    assert row["state"] in {"started", "interrupted"}, row
    # Visible provider-failure copy is an upstream observation, not an assertion.
    after = rig.occurrence(wid)
    if after["state"] == "started" and rig.session()["busy_since"] is not None:
        raise Finding("provider error recorded backoff but omitted turn-end settlement; started/busy after idle")
    assert after["state"] == "interrupted" and after["error"] == "provider_error:server", after


def test_owner_reply_clears_mute(make_rig):
    rig = make_rig()
    # Create all timers in ONE owner turn, then allow two unanswered notifications.
    from tests.fakes.fake_llm_provider import Text, ToolCall

    rig.director.script("mute", *[ToolCall("pulse", {"action": "create", "note": f"mute-{i}",
                              "trigger": {"kind": "at", "at": f"in {10+15*i}s"}}) for i in range(3)],
                        Text("MUTE-ARMED"))
    rig.owner("arm three notifications [in:mute]", "MUTE-ARMED")
    wakes = sorted(rig.rows("wakes"), key=lambda w: w["next_due_at"])
    assert len(wakes) == 3 and all(w["creator"] == "agent" for w in wakes)
    for w in wakes[:2]:
        rig.settled(w["id"])
    assert rig.session()["unanswered_count"] == 2
    assert sum("WAKE-DELIVERED" in t for t in rig.texts()) == 2
    # The third is postponed, not dropped: it runs silently, and the owner's next turn has its result.
    third = rig.settled(wakes[2]["id"])
    assert third["held_reason"] == "message_held:unanswered" and third["delivered"] == 0, third
    assert len(rig.director.wake_starts) == 3 and rig.session()["unanswered_count"] == 2
    assert sum("WAKE-DELIVERED" in t for t in rig.texts()) == 2
    rig.owner("I am back [in:returned]", "reply to returned")
    assert rig.session()["unanswered_count"] == 0
    assert rig.occurrence(wakes[2]["id"])["held_reason"] == "reported:unanswered"
    fourth = rig.agent_arm("after-reply", {"kind": "at", "at": "in 5s"})
    row = rig.settled(fourth)
    assert row["delivered"] == 1 and len(rig.director.wake_starts) == 4
    assert sum("WAKE-DELIVERED" in t for t in rig.texts()) == 3
    rig.assert_tools_ok()


def test_new_session_carries_wake_over(make_rig):
    """A reminder due after /new arrives once in the new conversation, which says once that it moved (#417)."""
    rig = make_rig()
    wid = rig.arm()
    old_sid = rig.session()["current_session_id"]
    rig.owner("/new")
    rig.wait(lambda: rig.session()["current_session_id"] != old_sid, "new conversation", 20)
    wake = next(w for w in rig.rows("wakes") if w["id"] == wid)
    assert (wake["status"], wake["armed_session_id"]) == ("active", rig.session()["current_session_id"]), wake
    from tests.fakes.fake_llm_provider import Text

    phrase = "1 reminder from the previous conversation moved to this one"

    def notice(record):
        users = [m for m in record["body"]["messages"] if m["role"] == "user"]
        # Scripted model surfaces the notice supplied by the plugin, no invented notice.
        content = str(users[-1]["content"])
        assert phrase in content and "were orphaned after /new" not in content, content
        return Text(phrase)

    from tests.e2e.core.history._helpers import Script

    script = Script()
    script.actions = [notice]
    rig.llm._responder = script
    rig.owner("hello again [in:new-session]", phrase)
    script.raise_errors("moved notice")
    rig.llm._responder = rig.director
    row = rig.settled(wid)
    rig.tick_barrier()
    assert row["delivered"] == 1 and len(rig.wake_openers()) == 1, row
    assert sum("WAKE-DELIVERED" in t for t in rig.texts()) == 1
    assert sum(phrase in t for t in rig.texts()) == 1


def test_api_error_watcher_no_self_loop(make_rig):
    """One wake API error yields exactly one coalesced watcher occurrence, held by provider
    backoff. A self-loop spanning backoff periods is not observable in this window."""
    rig = make_rig()
    watcher = rig.agent_arm("watch-errors", {"kind": "api_error"})
    # A real wake errors while the API-error watcher is active. Never seed a fake
    # event or advance the provider's five-minute backoff with a clock/DB write.
    rig.director.error = True
    wid = rig.arm("self-error", delay="5s")
    rig.wait(lambda: any(r["key"].startswith("provider_error:") and r["value"] == "server"
                         for r in rig.rows("meta")), "wake error while watcher armed", 30)
    rig.gateway.wait_idle(timeout=30)
    rig.tick_barrier(seconds=20)
    assert len(rig.director.wake_starts) == 1
    watcher_rows = rig.rows("occurrences", "WHERE wake_id=?", (watcher,))
    assert rig.injections() == 1
    assert len(watcher_rows) == 1, watcher_rows
    assert watcher_rows[0]["state"] == "pending" and watcher_rows[0]["error"] == "provider_unavailable"
    assert any(r["key"] == "api_cooldown:" + watcher and float(r["value"]) > 0 for r in rig.rows("meta"))
    assert sum(r["fires"] for r in rig.rows("ledger")) == 1


def test_invalid_setting_does_not_halt_wakes(make_rig):
    # A rejected live setting must not halt wakes; /pulse status names it.
    import hermes_yaml as yaml

    rig = make_rig()
    wid = rig.arm("invalid-setting", delay="10s")
    path = rig.gateway.hermes_home / "config.yaml"
    config = yaml.safe_load(path.read_text())
    config["plugins"]["entries"]["heartbeat2"]["settings"]["quiet_hours"] = "10pm-6am"
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    row = rig.settled(wid)
    rig.tick_barrier()
    assert row["delivered"] == 1 and row["attempt"] == 1, row
    assert rig.injections() == 1 and len(rig.wake_openers()) == 1
    assert sum("WAKE-DELIVERED" in t for t in rig.texts()) == 1
    assert any(line.startswith("Setting ignored: quiet_hours")
               for text in rig.texts() for line in text.splitlines()), rig.texts()
    rig.assert_tools_ok()


def test_mute_lets_agent_watcher_work_silently(make_rig):
    from tests.fakes.fake_llm_provider import Text, ToolCall

    rig = make_rig()
    watched = rig.gateway.home / "watched.log"
    watched.write_text("baseline\n")
    # One owner turn arms both nudges and the watcher, without clearing the
    # unanswered count between deliveries. The file belongs to this rig only.
    rig.director.script("watcher-mute", *[
        ToolCall("pulse", {"action": "create", "note": f"watcher-mute-{i}",
                           "trigger": {"kind": "at", "at": f"in {10+15*i}s"}})
        for i in range(2)],
        ToolCall("pulse", {"action": "create", "note": "watch held file matches",
                           "trigger": {"kind": "file", "path": str(watched),
                                       "pattern": "MATCH-", "check_every": "1s"}}),
        Text("WATCHER-MUTE-ARMED"))
    rig.owner("arm nudges and file watcher [in:watcher-mute]", "WATCHER-MUTE-ARMED")
    wakes = rig.rows("wakes")
    assert len(wakes) == 3 and all(w["creator"] == "agent" for w in wakes), wakes
    watcher = next(w["id"] for w in wakes if w["kind"] == "file")
    nudges = sorted((w for w in wakes if w["kind"] == "at"), key=lambda w: w["next_due_at"])
    for wake in nudges:
        assert rig.settled(wake["id"])["delivered"] == 1
    assert rig.session()["unanswered_count"] == 2
    assert sum("WAKE-DELIVERED" in t for t in rig.texts()) == 2
    rig.wait(lambda: next(w for w in rig.rows("wakes") if w["id"] == watcher)["probe_state_json"],
             "file probe baseline", 20)
    before = rig.visible_ids()
    starts, openers = len(rig.director.wake_starts), len(rig.wake_openers())

    # Under the mute an agent watcher still looks right away; its turn is silent and its report is held (#137).
    with watched.open("a") as stream:
        stream.write("MATCH-FIRST\n")
    done = rig.wait(lambda: (o if (o := rig.occurrence(watcher)) and o["state"] == "done" else None),
                    "silent watcher turn done", 60)
    assert done["delivered"] == 0 and done["force_silent"] == 1 and done["notify"] == 1, done
    assert done["held_reason"] == "message_held:unanswered" and done["summary"] == "E2E verdict", done
    assert json.loads(done["payload_json"]) == [{"message": "MATCH-FIRST"}], done
    assert len(rig.director.wake_starts) == starts + 1
    opened = rig.wake_openers()[openers:]
    assert len(opened) == 1, opened
    text = rig.director._text(opened[0]["messages"][-1])
    assert f"watcher {watcher}" in text and "MATCH-FIRST" in text, text
    assert "Messages are held right now" in text, text
    # The report-back the turn set up is skipped under the mute; the report waits for the owner.
    back = rig.wait(lambda: next((w for w in rig.rows("wakes") if w["id"].startswith("report_")), None),
                    "report-back armed", 20)
    skipped = rig.wait(lambda: (o if (o := rig.occurrence(back["id"])) and o["state"] == "skipped" else None),
                       "report-back skipped", 30)
    assert skipped["error"] == "unanswered", skipped
    rig.tick_barrier()
    assert len(rig.director.wake_starts) == starts + 1
    assert rig.new_visible(before) == [], rig.new_visible(before)

    # The owner's next turn is handed the held report and answers for it; nothing else is sent.
    rig.owner("I am back [in:watcher-returned]", "reply to watcher-returned")
    turn = next(r for r in rig.llm.main_requests() if "watcher-returned" in json.dumps(r["messages"][-1]))
    handed = json.dumps(turn)
    assert "while the owner's limits held your messages" in handed and "E2E verdict" in handed, handed[-2000:]
    rig.tick_barrier()
    row = rig.occurrence(watcher)
    assert row["held_reason"] == "reported:unanswered" and row["delivered"] == 0, row
    assert len(rig.rows("occurrences", "WHERE wake_id=?", (watcher,))) == 1
    assert len(rig.director.wake_starts) == starts + 1
    assert sum("WAKE-DELIVERED" in t for t in rig.new_visible(before)) == 0
    rig.assert_tools_ok()


def test_wake_text_carries_cache_line(make_rig):
    rig = make_rig()
    before = rig.session()["last_cache_touch_at"]
    wid = rig.agent_arm("cache-line", {"kind": "at", "at": "in 10s"})
    # FakeLLMServer reports prompt usage for both tool calls and text. Verify
    # the real post-request hook stored a route and a new touch for this turn.
    session = rig.session()
    assert session["last_route"] and session["last_prompt_tokens"] > 0, session
    assert session["last_cache_touch_at"] is not None and session["last_cache_touch_at"] > before, session
    requests = rig.director.requests["cache-line"]
    usage = [r["usage"] for r in rig.llm.requests
             if r["kind"] == "main" and any(r["body"] is body for body in requests)]
    assert usage and all(u["prompt_tokens"] > 0 for u in usage), usage
    results = [json.loads(m["content"]) for body in requests
               for m in body["messages"] if m.get("role") == "tool"]
    created = [r for r in results if r.get("wake", {}).get("id") == wid]
    assert len(created) == 1, created
    cache_lines = [line for line in created[0]["cache"].splitlines() if line.startswith("Cache:")]
    assert len(cache_lines) == 1 and len(cache_lines[0]) <= 220, created
    provider = session["last_route"].split("|")[0]
    assert cache_lines[0].startswith(f"Cache: {provider} TTL unknown"), cache_lines

    row = rig.settled(wid)
    assert row["delivered"] == 1 and len(rig.wake_openers()) == 1, row
    text = rig.director._text(rig.wake_openers()[0]["messages"][-1])
    lines = [line for line in text.splitlines() if line.startswith("Cache:")]
    assert len(lines) == 1 and len(lines[0]) <= 220, text
    assert lines[0].startswith(f"Cache: {provider} TTL unknown"), lines
    rig.assert_tools_ok()


def _tool_names(body):
    return {(t.get("function") or {}).get("name") for t in body.get("tools", [])}


def test_role_takes_its_own_turn(make_rig):
    # The film's core feature: the owner hands the agent a role, and the role takes its own
    # turn in this chat, with its desk in the wake text. `/pulse run` queues that turn now.
    rig = make_rig()
    before = {w["id"] for w in rig.rows("wakes")}
    rig.owner(f"/pulse role every 1d at {half_a_day_away()} Keep the release notes current", "w_")
    new = [w for w in rig.rows("wakes") if w["id"] not in before]
    assert len(new) == 1 and new[0]["role"] and new[0]["creator"] == "user", new
    wid = new[0]["id"]
    rig.owner(f"/pulse run {wid}", "Queued")
    row = rig.settled(wid)
    rig.assert_tools_ok()
    assert row["state"] == "done" and row["delivered"] == 1, row
    assert len(rig.director.wake_starts) == 1
    opener = rig.director._text(rig.wake_openers()[0]["messages"][-1])
    assert f"[HeartBeat 2.0 · role {wid} · " in opener and "Your desk:" in opener, opener
    assert sum("WAKE-DELIVERED" in t for t in rig.texts()) == 1


def seed_job(rig):
    """A scheduled job of the owner's in this profile, made before any turn."""
    pin = os.environ["HEARTBEAT2_E2E_HERMES"]
    code = "from cron.jobs import create_job; print('JOB', create_job('Say good morning', 'every 2h', name='greeting')['id'])"
    env = {**os.environ, "HERMES_HOME": str(rig.gateway.hermes_home), "PYTHONPATH": pin}
    out = subprocess.run([sys.executable, "-c", code], env=env, cwd=rig.root, capture_output=True, text=True, timeout=60)
    found = re.search(r"^JOB (\S+)$", out.stdout, re.M)
    assert found, out.stdout + out.stderr
    return found[1]


def jobs_file(rig):
    return rig.gateway.hermes_home / "cron/jobs.json"


def job_minutes(rig, job):
    data = json.loads(jobs_file(rig).read_text())
    rows = data["jobs"] if isinstance(data, dict) else data
    return next(r for r in rows if r["id"] == job)["schedule"]["minutes"]


def test_a_job_change_in_a_wake_never_waits_on_a_card(make_rig):
    # From v1.1.0 Hermes asks the owner on a card before a model changes a job or adds one that can act. In a wake nobody may be there, and the
    # chat would wait for the whole approvals.timeout.
    from tests.fakes.fake_llm_provider import Text, ToolCall

    cards = (Path(os.environ["HEARTBEAT2_E2E_HERMES"]) / "tools/cronjob_consent.py").exists()
    rig = make_rig(config={"platform_toolsets": {"telegram": ["heartbeat2", "cronjob"]}, "approvals": {"timeout": 5}})
    job = seed_job(rig)

    def change(schedule):
        return ToolCall("cronjob_manage", {"action": "update", "job_id": job, "schedule": schedule})

    def results():
        return [str(m.get("content", "")) for r in rig.llm.main_requests() for m in r["messages"] if m.get("role") == "tool"]

    wid = rig.arm()
    before = rig.visible_ids()
    acting = ToolCall("cronjob_manage", {"action": "create", "name": "greeting-2", "prompt": "Tidy up", "schedule": "every 5h",
                                         "enabled_toolsets": ["terminal"]})
    rig.director.wake_script.actions = [acting, change("every 3h"), rig.director.respond()]
    row = rig.settled(wid)
    rig.director.wake_script.raise_errors("job change")
    assert row["state"] == "done" and row["delivered"] == 1, (row, results())
    shown = rig.new_visible(before)
    assert not any("greeting" in t for t in shown), shown
    if cards:
        refused = [r for r in results() if "Nothing was saved" in r and "ask the owner" in r]
        assert len(set(refused)) == 1 and "greeting-2" not in jobs_file(rig).read_text(), results()
        assert job_minutes(rig, job) == 120
    else:
        assert job_minutes(rig, job) == 180

    # The owner's own turn is untouched: Hermes shows its card there, or saves at once where it has none.
    before = rig.visible_ids()
    rig.director.script("own", change("every 4h"), Text("OWN-TURN-DONE"))
    rig.owner("change the greeting job [in:own]", "OWN-TURN-DONE")
    assert any("greeting" in t for t in rig.new_visible(before)) == cards, rig.new_visible(before)
    assert job_minutes(rig, job) == (120 if cards else 240)


def half_a_day_away():
    """A role's own time that a test can't run into. The rig's timezone is UTC."""
    return time.strftime("%H:00", time.gmtime(time.time() + 12 * 3600))


def test_role_hands_off_to_another_role(make_rig):
    # #138: a role names a follow-on role in this chat. Its silent progress summary is queued for
    # that role, which is brought forward and shows the summary in its own wake text.
    from tests.fakes.fake_llm_provider import Text, ToolCall

    rig = make_rig()
    roles = []
    # The source runs on its own minute: a /pulse run turn carries a payload, so it can't hand off.
    for rhythm, note in ((f"every 1d at {half_a_day_away()}", "Draft the release notes"), ("every 1m", "Research the changes")):
        before = {w["id"] for w in rig.rows("wakes")}
        rig.owner(f"/pulse role {rhythm} {note}", "w_")
        new = [w for w in rig.rows("wakes") if w["id"] not in before]
        assert len(new) == 1 and new[0]["role"], new
        roles.append(new[0]["id"])
    target, source = roles
    rig.director.script("handoff", ToolCall("pulse", {"action": "update", "id": source, "handoff_to": target}),
                        Text("SET-handoff"))
    rig.owner("hand research off to drafting [in:handoff]", "SET-handoff")
    rig.assert_tools_ok()
    assert rig.rows("meta", "WHERE key=?", ("handoff_to:" + source,))[0]["value"] == target
    target_due = rig.rows("wakes", "WHERE id=?", (target,))[0]["next_due_at"]

    rig.director.respond = lambda: ToolCall("pulse", {"action": "respond", "outcome": "progress", "notify": False,
                                                      "summary": "E2E research result"})
    shown_before = rig.visible_ids()
    row = rig.settled(source)
    rig.assert_tools_ok()
    assert row["state"] == "done" and row["outcome"] == "progress" and row["delivered"] == 0, row
    rig.owner(f"/pulse pause {source}", source)
    handed = rig.settled(target)
    rig.assert_tools_ok()
    assert handed["state"] == "done" and handed["delivered"] == 0, handed
    assert float(handed["dedupe_key"][2:]) < target_due, (handed, target_due)
    openers = [rig.director._text(r["messages"][-1]) for r in rig.wake_openers()]
    mine = [t for t in openers if f"· role {target} · " in t]
    assert len(mine) == 1, openers
    assert "Handed off to you by another role in this chat" in mine[0], mine[0]
    assert f"({source}): E2E research result" in mine[0], mine[0]
    assert rig.rows("meta", "WHERE key=?", ("handoff_in:" + target,))[0]["value"] == "[]"
    shown = [t for t in rig.new_visible(shown_before) if "HeartBeat 2.0:" not in t and source not in t]
    assert shown == [], shown


def test_pulse_through_tool_search_bridge(make_rig):
    # Hermes's default `tools.tool_search.enabled: auto` defers plugin tools behind the
    # tool_search / tool_describe / tool_call bridge. Arming and the silent verdict must work
    # when the model reaches `pulse` only through `tool_call`.
    from tests.fakes.fake_llm_provider import Text, ToolCall

    rig = make_rig(config={"tools": {"tool_search": {"enabled": "on"}}})

    def bridged(arguments):
        return ToolCall("tool_call", {"calls": [{"name": "pulse", "arguments": arguments}]})

    before = {w["id"] for w in rig.rows("wakes")}
    rig.director.script("bridge", bridged({"action": "create", "note": "bridge-wake",
                                           "trigger": {"kind": "at", "at": "in 10s"}}),
                        Text("ARMED-bridge"))
    rig.owner("arm the requested item [in:bridge]", "ARMED-bridge")
    new = [w for w in rig.rows("wakes") if w["id"] not in before]
    assert len(new) == 1 and new[0]["creator"] == "agent", new
    rig.assert_tools_ok()
    names = _tool_names(rig.director.requests["bridge"][0])
    if "pulse" in names or "tool_call" not in names:
        pytest.skip(f"tool search did not defer pulse on this Hermes pin: {sorted(n for n in names if n)}")

    rig.director.respond = lambda: bridged({"action": "respond", "outcome": "no_change", "notify": False,
                                            "summary": "E2E bridge verdict"})
    shown_before = rig.visible_ids()
    row = rig.settled(new[0]["id"])
    rig.assert_tools_ok()
    assert row["state"] == "done" and row["outcome"] == "no_change", row
    assert row["notify"] == 0 and row["delivered"] == 0, row
    assert "tool_call" in _tool_names(rig.wake_openers()[0])
    shown = [t for t in rig.new_visible(shown_before) if "HeartBeat 2.0:" not in t]
    assert shown == [], shown
