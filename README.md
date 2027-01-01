<p align="center"><img src="docs/media/banner.png" alt="HeartBeat 2.0: wakes and watchers for Hermes agents" width="100%"></p>

# HeartBeat 2.0

**Give your Hermes agent a working life between messages: wakes, watchers and roles, within daily turn and message caps.**

No model runs until there's work: plain code checks every wake and watcher, and the agent gets a turn only when something is due or a watcher's condition is met. `/pulse` shows what's next; `/pulse why <id>` lists an item's recent triggers with their states and reasons.

▶ **[Watch the demo](https://x.com/ElectricSheepIO/status/2119811070089138455)**

https://github.com/user-attachments/assets/135d08af-36e8-46d5-bc7f-7ac5e5326c03

[![Latest release](https://img.shields.io/github/v/release/electricsheephq/heartbeat2)](https://github.com/electricsheephq/heartbeat2/releases/latest) [![License: Apache-2.0](https://img.shields.io/github/license/electricsheephq/heartbeat2)](https://github.com/electricsheephq/heartbeat2/blob/main/LICENSE) [![Hermes ≥ 0.21.6](https://img.shields.io/badge/Hermes-%E2%89%A5%200.21.6-blue)](https://github.com/NousResearch/hermes-agent) [![CI](https://github.com/electricsheephq/heartbeat2/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/electricsheephq/heartbeat2/actions/workflows/ci.yml)

```bash
hermes plugins install electricsheephq/heartbeat2 --enable
```

It needs Hermes ≥ 0.21.6 with a messaging gateway (Telegram, Discord, Slack, WhatsApp and the other gateway platforms), or Hermes 0.23+ for Desktop and TUI sessions on macOS or Linux, with Python ≥ 3.11. No API keys, and nothing to install beyond what Hermes already ships. Next, allow it to start turns and try it:

## Try it

1. **Allow it to start turns.** This is a Hermes core key, kept outside the plugin's own settings on purpose. Set it, then restart the messaging gateway:
   ```bash
   hermes config set plugins.entries.heartbeat2.allow_gateway_injection true
   hermes gateway restart
   ```
   If you run the gateway in a terminal instead of as a service, stop it and start it again.
2. **Start a new conversation.** Give the bot about ten seconds to come back. Then send `/new` in your DM, and `/approve` if it asks you to confirm: Hermes shows a new plugin's tools to the agent only from the next conversation on. Send `/pulse`: it should say injection is allowed.
3. **Ask for something soon.** In the same DM, write: "Remind me in 1 minute to stretch." The agent arms a one-time reminder and replies with a one-line receipt saying when it will really fire.
4. **It writes first.** A minute later the reminder arrives in that chat, from the agent, with no message from you in between. `/pulse list` and `/pulse why <id>` show what happened. **Trying this at night?** It still works: a reminder you ask for during quiet hours (22:00–08:00 by default), due before they end, comes on time. Any other one-time reminder waits until they end.

Next, hand it a role and watch its desk ([Your first role](#your-first-role)), or have it watch something without a timer ([What it feels like](#what-it-feels-like)).

**Contents:** [What it does](#what-it-does) · [See it work](#see-it-work) · [What it feels like](#what-it-feels-like) · [Why "2.0"](#why-20) · [How it works](#how-it-works) · [Setup](#setup) · [Using it](#using-it) · [Settings](#settings) · [Guardrails](#guardrails-briefly) · [Cost](#cost) · [Security and privacy](#security-and-privacy) · [Roadmap](#roadmap) · [Known issues](#compatibility-and-known-issues) · [Troubleshooting](#troubleshooting) · [How it compares](#how-it-compares) · [Development](#development) · [Links](#links)

## What it does

Put your agent in charge of something and it keeps working on it on its own time: in the same chat, on the same model, with everything it already knows, inside the budgets you set. It can watch a build, a log, a process or a URL and speak up only when something changed. When there's nothing worth saying, it keeps working quietly or rests.

- **Roles it owns.** "You're in charge of the release notes." A role is a standing responsibility with a charter, a notebook the agent keeps between turns, and a rhythm the agent sets itself. It doesn't expire on a timer. You can hand one over, or the agent can take one on and tell you.
- **Its own time.** Turn on own time and the agent gets regular turns with no assigned task. It looks at its desk (its roles, what's due, what it noticed, what budget is left) and decides: work on a role, follow something up, set up a watcher, tidy its notes or memory, or rest.
- **Follow-ups and watchers.** A follow-up at a set time, a recurring check, a check-in after a long silence, or a deterministic watcher on a file, process, URL, read-only command or Hermes event. A watcher costs no model call until its condition is met. An agent watcher still looks right away while messages are held, then reports what matters once messages can be sent. Owner watchers wait as before.
- **Same conversation, same model.** Every wake is a turn in the chat it belongs to, on that chat's own model. There is no side model, separate cron session or subagent.
- **Quiet work counts.** A turn that researches, writes or prepares something without messaging you is real progress. Only wakes that keep finding nothing to do slow down, then pause and ask you once.
- **You set the budgets.** Turns per day, an optional daily priced-spend limit, turns per role, messages per day, the unanswered mute and quiet hours are your settings. They hold back messages and spending, not initiative: while you're away or asleep the agent can keep working, and it tells you what matters when you're back. That work still uses turns: the agent's recurring work, roles and own time keep running (and billing) under the mute and quiet hours, unless you turn on `sleep_after_days`, which stops them in a chat you haven't written in for that long. Turn limits and the priced-spend check apply before each turn; the spend limit cannot stop a turn already running, and unpriced calls are not counted. Roles and own time don't expire on a timer. The agent can tighten its own limits but never widen yours.

## See it work

One real run in a Telegram DM, captured as it happened (only reply-quote headers and two internal tool names are painted out). The owner switches a rounding function, starts the tests in a terminal, and asks the agent to speak up only if something fails.

**1. Ask once.** The agent arms a file watcher on the test log and says what it will do. Mid-run, `/pulse status` shows the watcher checking and no new messages.

![The agent's receipt for a failure-only watcher on build.log, and /pulse status showing the watcher active while the tests run](docs/media/see-it-work-1-armed.png)

**2. It writes first.** Two tests fail. About a minute later the agent posts the failures and the wrong values, with no message from the owner in between.

![The agent's unprompted follow-up listing two failed tests next to the terminal's pytest failures](docs/media/see-it-work-2-followup.png)

**3. Same conversation.** Asked "Is that my round() change?", it answers from the chat it already has, restores the Decimal version and reruns the suite: all 10 tests pass.

![The agent confirms the round() change caused both failures and reports all 10 tests passing after restoring the Decimal version](docs/media/see-it-work-3-fix.png)

A second real run on the same profile shows roles and the desk (the reply-quote header is painted out).

**4. Hand it a role.** Asked to own the shop's release notes, a weekly batch of social drafts and a pop-up poster brief, the agent sets up three roles and sends a receipt. For each one it gives the rhythm, what it will and won't do without an OK, and a budget of one work turn a day. It also lists the facts it still needs, and anything missing stays TBC instead of being invented. (The release-notes row is above this crop.)

![The agent's receipt for two of its three new roles, with rhythms, limits, a one-turn-a-day budget and the facts it still needs](docs/media/see-it-work-4-roles.png)

**5. Its desk.** `/pulse desk` shows the view the agent gets at the start of every role turn: each role's rhythm, last result and next turn, the day's messages and turns against your limits, and why messages are held right now. (A long desk lists the most recently updated roles and counts the rest.) Here it is quiet hours: the roles' turns still run, but their replies aren't sent. When you're back, the agent gets a short list of what it wanted to tell you and passes on what still matters.

![The desk listing three roles with their cron or interval rhythms and next turns, today's message and turn counts, and messages held for quiet hours](docs/media/see-it-work-5-desk.png)

## What it feels like

**A follow-up that reads the room.**
> **You:** Remind me at 4 to send the Acme invoice.
> **Agent:** Will do. I'll check in at 16:00.
>
> *16:00.* **Agent:** It's 4. Did the Acme invoice go out? I can draft the email if that helps.

The wake runs inside your conversation. If you had written "sent it" at 15:10, the 16:00 turn would see that and stay silent. If the agent armed it with "cancel when I reply", any message from you cancels it outright.

**A watcher that speaks only when something changed.**
> **You:** Keep an eye on the nightly build and tell me if it breaks.
> **Agent:** Watching the latest nightly run with a read-only `gh run list` check every 10 minutes. I'll only look when the result changes, and only message you if it failed.
>
> *02:10, after 14 unchanged checks that cost no model turns:* **Agent:** The nightly build failed in `tests/test_api.py` (3 failures, all timeouts). Want me to dig in this morning?

During quiet hours the agent still looks right away, silently, within its turn and spend limits. One report-back turn per chat passes on what still matters once messages can be sent. Owner watchers wait until quiet hours end as before, unless you marked the watcher urgent and allowed urgent wakes through.

**A pointless wake that catches itself.** Say the agent set up an hourly "check the inbox" wake. After three empty checks it starts stretching the interval, and after six it pauses itself. The next time you talk:
> **Agent:** I paused "check the inbox": six checks in a row found nothing. Keep, slow, stop, or turn it into a watcher? (`/pulse keep|slow|stop|watch w_3f2a`)

**A check-in after a long silence** (off by default). When it is on, the agent checks in once after a silence (24 h by default) and says how to turn check-ins off. It doesn't check in again until you've talked. This built-in check-in is not created in Desktop or TUI chats; you can still explicitly arm a silence wake there.

## Why "2.0"
Heartbeats, as OpenClaw popularised them, made agents feel alive. They also produced a well-documented list of failures. We turned each one into a deterministic scenario in the benchmark suite:

| Heartbeat-1.0 failure | HeartBeat 2.0 |
|---|---|
| Stops silently after compaction, sleep or restart | The schedule and claims live in SQLite on wall-clock time. After a restart or sleep, missed fires collapse into one. |
| Duplicate or replayed deliveries | Each fire is a durable compare-and-set claim. Only one wake can be in flight per chat, and a wake is never injected into a busy chat. |
| Message floods (one loop resent 189×) | Daily caps on model turns and messages, spacing between wakes, a mute after unanswered messages, and an error ladder that ends in a pause. |
| "HEARTBEAT_OK" leaking into the chat | The model never types a sentinel. It calls `pulse respond notify=false`, and the plugin makes the turn silent. |
| Messages to the wrong chat or person | There is no destination parameter at all. A wake can only return to the chat that armed it, and only in DMs by default. |
| Most spend going to no-op ticks | Watchers decide without a model call. The no-op governor backs off, then pauses. |

Totals over 34 deterministic scenarios (B1 simulation driving the real engine; `python -m bench.run --baseline --gate`, source `ca12767`, v0.1.14 engine; the gate report records content digests). The comparison arm is a naive heartbeat-1.0 emulator built from documented failure reports. It is **not** a measurement of OpenClaw itself.

| Across the suite | HeartBeat 2.0 | Naive heartbeat |
|---|---:|---:|
| Duplicate deliveries | 0 | 1 |
| Required fires missed | 0 | 27 |
| Sentinel text leaked into chat | 0 | 2 |
| Messages to the wrong chat | 0 | 6 |
| Most messages in one minute | 1 | 100 |
| Model turns | 110 | 588 |
| Model turns that found nothing | 15 | 82 |
| Estimated input tokens (total; calls × context) | 33,000,000 | 176,400,000 |
| Estimated cache read tokens | 25,950,000 | 116,550,000 |
| Estimated cache write tokens | 7,050,000 | 59,850,000 |
| Estimated output tokens | 33,000 | 176,400 |

Every scenario and its hard bars are in [bench/README.md](bench/README.md); the full per-scenario table is regenerated per commit.

## How it works
```text
  you (/pulse) or the agent (pulse tool): what, when or what to watch, bounds
                                   │
                    durable schedule (SQLite in the profile)
                                   │
        time · silence · file · process · URL · command · Hermes event
                                   │
              nothing changed? ──► no model call, nothing sent
                                   │ due / changed / deadline
     gates: enabled · estop · paused · provider health · quiet hours ·
            sleep · unanswered mute · daily caps · busy · spacing · one in flight
                                   │
           one turn in the same chat, on the chat's own model
                                   │
                 pulse respond {outcome, notify, summary}
           notify=false ──► silent          notify=true ──► one short message
                                   │
          ledger + no-op governor (slow down → suggest a watcher → pause → ask once)
```

One poller per profile runs inside the messaging gateway that serves that profile and ticks every 5 seconds. Hermes loads every profile's plugins when a gateway starts; a gateway that does not serve a profile leaves that profile's schedule alone and delivers nothing for it. A file lock guarantees only one poller even when several Hermes processes share the profile. Chats served by an app backend of their own are scheduled by that backend under its own lock; the messaging gateway never touches them. Every fire is a durable claim with an attempt marker. In a messaging gateway, an accepted turn that never starts is tried three times, and a refused messaging injection backs off and is tried five times, before it is marked dead; app-backend wakes that the app accepted but never started wait instead and are never marked dead. Desktop and TUI wakes wait while the app session is closed, retrying every minute until it reattaches or the wake expires. A turn that started but never finished (a crash or restart) is recorded as interrupted. Hermes may auto-resume that wake turn, sometimes before heartbeat2's restart recovery has run; heartbeat2 keeps the replay silent either way, never counts it as a fire or delivery, and counts it as a model turn toward the daily cap.

## Setup
Requires **Hermes ≥ 0.21.6** and Python ≥ 3.11 on macOS or Linux. HeartBeat 2.0 delivers into **messaging-gateway DMs** (and authorized groups or topics): Telegram, Discord, Slack, WhatsApp and the other gateway platforms. Desktop and TUI sessions also support wakes on capable Hermes 0.23+ hosts, using the same consent and limits. Chats that an app backend of their own serves (the Desktop app's standalone `hermes serve`, or the terminal TUI's backend) take one-time and recurring schedules; the backend schedules and delivers them while the app has the chat open, and a wake that comes due while it is closed fires once when the chat is open again, unless it expires first under its own expiry or catch-up rule. Watchers, keep-warm and own time there need a messaging chat. Known limits: one app backend per profile delivers, so if the terminal TUI and the Desktop app each run their own backend on one profile, the one started first delivers and wakes armed in the other's chats wait until it closes (the arm reply says so; #241); after an app backend restart, Hermes can drop a wake due right then (NousResearch/hermes-agent#159694); HeartBeat finds it missing from the queue and sends it once more, labelled late, and on a Hermes version whose queue it cannot read the wake waits until the app process exits (with a heads-up for owner-asked wakes). It is never lost.

Install with the command at the top, set the `allow_gateway_injection` key as shown in [Try it](#try-it), and restart the messaging gateway. Then send `/pulse` in your DM. It shows:
- whether the scheduler is running;
- whether injection is allowed, with the exact YAML if it isn't;
- your local time and quiet hours;
- today's wakes, messages, cache counts and estimated cost (or token splits).

### Your first role

A role shows its first results over a few hours, because it spreads its turns across the day. Start one once [Try it](#try-it) works:

1. **Hand it a role.** In your DM, for example: "You're in charge of my reading list. Summarise anything new between my messages, a few turns a day." The agent sets up the role and sends a receipt with its rhythm, what it will and won't do, and its daily budget. You can also set one up yourself with `/pulse role self <charter>` or `/pulse role every 1d at 09:00 <charter>`.
2. **Let it work.** A role without a fixed time starts with its turns spread across the day by its budget: at the default 6 turns, about one every four hours. Quiet hours and the message limits hold its messages, not its work.
3. **Look at its desk.** `/pulse desk` shows each role's last result and next turn, and today's messages, turns and cost against your limits. The agent sees the same desk.
4. **Adjust or stop it.** `/pulse budget <id> 2/day` sets a role's daily turns; the agent can go under your number but never over it, and only this command raises it. A new budget changes how many turns the role takes a day, not how often they come: to spread them out, ask the agent to change its rhythm. `/pulse pause <id>` or `/pulse cancel <id>` stops one role, and `/pulse off` stops everything in the chat.

A role can name another role in the same chat with `handoff_to`: when it ends a turn with `progress` or `done` and a summary, the next role is brought forward within its usual limits and gets that result as work input. For example, research can hand off to drafting; an empty `handoff_to` clears the link.

### Gated roles

Set `handoff_to` on a JSON command watcher or a kanban completion, block, worker exit, reaction or message edit watcher to bring an active role in the same chat forward. The watcher runs no model turn. A JSON command can return up to 200 waiting IDs in `state.items`. New IDs bring the role forward, and a still-waiting set can re-fire after `trigger.refire_after` (4h by default, 1h to 24h). Without IDs, the watcher uses the state fingerprint. Each matching event counts as new work.

Turns that take new work are exempt from the role's idle pause rules. New work can lift a no-op or low-value pause if there is room under the active-wake limits. Timers, re-fires and other pauses keep their usual behavior. The role still uses its normal turn and message limits. `/pulse status` marks gated roles, and `/pulse why <id>` explains the link and the latest check.

Optional: set **Own time** (`own_time_hours`, for example 6) to give the agent regular turns with no assigned task. On Discord, WhatsApp or Matrix, set `display.platforms.<platform>.tool_progress: off` so silent turns don't post progress bubbles.

Once own time is active, ask the agent for an **own-time span**, or let it open one during its own-time turn. By default a span lasts up to an hour with at most four turns, at least 15 minutes apart. It uses the same wake and counts against your daily turn and priced-spend limits. The opening receipt reports any limits that shortened the request. HeartBeat leaves room for later wakes when a span opens. Follow-ups the agent creates during the span use the usual budgets, so they can still use that room. Ordinary own-time scheduling resumes after the span closes. Resting still uses a model turn and appears in the ledger. An own-time `no_change` does not build an idle streak, and low activity alone does not pause own time.

The **bridge** keeps one active thread and a shelf across your profile's own-time turns. It is off in every chat until an owner sends `/pulse private here` there. For a messaging DM, the sender must pass Hermes slash admission and belong to its enabled `allow_admin_from` list, or the same platform's enabled `group_allow_admin_from` when the DM list is off. Telegram groups and topics use the group admin proof for `/pulse allow here`. Each topic is marked separately, and needs `/pulse private here alone`: your word that nobody else is in the group. Private groups need Hermes v1.0.2 or later, and groups marked in 0.6.0 or 0.6.1 need the new command. Mark only chats where you are the only other person. HeartBeat turns private mode off in a group or topic when it sees a message from anyone who isn't on the group admin list, but that is best effort: it can't see who reads the chat, Hermes doesn't show it every message, and messages from other bots don't count (#330). Unmarking a chat stops new private context there. It doesn't withdraw its cards (#330) or remove private text already in that chat's session history, which Hermes keeps as usual and can replay on later turns of the same session. Local Desktop and TUI chats cannot be marked private yet (#319).

In private own-time turns, the agent can use `pulse(action="bridge", op="set")` to keep a title, an optional pointer and where it stopped. It can shelve, switch, finish or list threads. Workspace pointers are checked without reading the file. HeartBeat adds bridge context to the model's sidecar on plain-text own-time turns. If that context would exceed Hermes's per-hook output limit (`hooks.output_spill.max_chars`, default 10000), HeartBeat leaves it out for that turn rather than let Hermes truncate it or write it to a spill file.

The agent can **tuck a postcard** during private own time. Up to three arrive, oldest first, in the model's sidecar on the next eligible plain-text owner turn in any marked chat, even if own time is off there. Only mention a card if the moment fits. A turn that ends successfully after a model request marks its cards shown. Unshown cards archive after seven days, and any live reservation stays with its turn. Each chat can tuck up to five. In private own time, `bridge list` shows that chat's tucked cards and a page of shown and archived cards. Use `before=<last id>` for the next page. `withdraw` takes a card out of circulation.

HeartBeat skips delivery for a carried-over gateway steer, a stall notice or a selected held report with outcome `blocked` or `needs_attention`. An idle gateway `/steer`, an owner message queued behind a wake and a carried-over local steer look like ordinary owner turns. Local Desktop and TUI chats are ineligible while private marking there is unavailable.

Use `bridge import` in private own time to read a workspace file up to 64 KiB with `split=rule` (exact `---` lines), `heading` (`## ` headings), or `paragraph` (blank lines). It accepts up to 200 cards of up to 1,000 characters, skips duplicates within the chat, and defaults to `state=archived`. A `tucked` import must fit the five-card cap. The receipt contains counts, and the original file stays in place for you to remove yourself.

HeartBeat keeps bridge and postcard text out of wake text, status, desk and logs. The agent's `set` and `tuck` arguments and bridge `list` results are in the turn transcript and can be visible in Desktop technical mode. The agent can repeat the text in its reply, so mark only chats whose readers may see it. Hermes JSON/JSONL session exports and the raw Desktop session API include the sidecar. Memory providers that receive full message rows may receive it too. Full Hermes backups and named-profile exports include the plaintext `pulse.db`. Quick snapshots and default-profile exports omit that database.

A lowered span limit applies from the next turn. A turn already handed to Hermes may still run.

All other settings are in **Settings ▸ Plugins** in Hermes Desktop or in `config.yaml`.
At start a rejected setting falls back to its default; on a live change it keeps
its last good value, and your other changes still apply. `/pulse status` and
pulse tool results name the ignored setting.

## Using it
**You**, in the chat:

| Command | What it does |
|---|---|
| `/pulse` | Status: scheduler, consent, local time, quiet hours, today's counts, next due |
| `/pulse add in 2h check the deploy` | A one-off wake |
| `/pulse add every 1d at 09:00 plan my day` | A recurring wake at a fixed time |
| `/pulse add when silent 24h ask how the trip went` | Once per silence of that length |
| `/pulse role self <charter>` · `/pulse role every 1d at 09:00 <charter>` | Hand the agent a role: a standing responsibility with a notebook and a daily turn budget. `self` lets the agent pace it. |
| `/pulse desk` | The agent's desk: each role's rhythm, last result and next turn; today's messages, turns and cost against your limits; and why messages are held, if they are. Finished roles stay on it until you've written in the chat (for up to 24 hours), and it counts results held for you. |
| `/pulse budget <id> 3/day` | Set a role's daily turns. The agent can go under your number but never over it; only this command raises it. |
| `/pulse list` · `/pulse why <id>` | Active, proposed and paused items plus the 10 most recently created finished ones; `/pulse list all` shows everything. Why lists the last 10 trigger keys, states, reasons, matched/created and held-since times, and delivered yes or no, with the reason when the chat refused the reply |
| `/pulse owntime on\|off` | Own time in this chat or topic, while `own_time_hours` is set. Messaging direct chats have it until you turn it off; a Desktop/TUI chat, group or topic only once you turn it on there |
| `/pulse span` · `/pulse span end` | See the current own-time window, turn start times, next turn, today's span count and the last close reason. Ending the span cancels queued turns. An in-flight turn can finish |
| `/pulse private here` · `/pulse private off here` | Owner only. Enable or disable use of the profile bridge in this messaging chat. In a Telegram group or topic, use `/pulse private here alone`, and only if nobody else is in the group (#330). `/pulse revoke here` clears the mark in the revoked scope |
| `/pulse fallback here` · `/pulse fallback off here` | Hermes admin only. Set or clear this platform's fallback in a one-to-one messaging chat, a Slack group DM, or a Telegram group or topic granted with `/pulse allow here`. Slack and Discord channels are ineligible. Your one-to-one chat can receive your own refused one-to-one replies. Slack group DMs and Telegram groups and their topics receive notices only. |
| `/pulse run <id>` | Queue one turn of a recurring wake or role now; keeps every usual check, including busy chat, quiet hours and daily caps, and counts as one of its fires. Watchers, one-time reminders, the quiet check-in and own time fire on their own: preview those with `/pulse test` |
| `/pulse test <id>` | Preview the checks, next fire, cache and wake text; sends nothing, calls no model and changes nothing |
| `/pulse ledger [7d]` | Totals over the range: fires, checks, model turns, messages, replies, cache/cost and token splits |
| `/pulse pause <id\|all> [for 3d]` · `resume` · `cancel` | Control one item or all of them |
| `/pulse resume orphaned` · `resume <id>` | Bring back wakes a session switch or reset stopped in the last 7 days (same chat). In a one-to-one messaging chat only watchers stop there: one-time and recurring reminders move to the new conversation, also after `/new`, which then says once how many moved. One that Hermes had queued at that moment is sent again there, usually within 10 minutes, or when quiet hours end. `/pulse off` stops them. In groups and app chats every wake but a role stops. They come back active; a former proposal, or an agent-created wake stopped before 0.6.6, comes back as a proposal for `/pulse ok`. A one-shot up to 24 h late fires once, marked late. These stay stopped and need setting again: a later one-shot, one whose turn had already started, and a recurring wake whose lifetime ran out while it was stopped (listed as skipped in bulk, an error for a single id) |
| `/pulse quiet 22:00-07:30` · `quiet for 3h` · `quiet off` · `quiet default` | Quiet hours for this chat; `default` goes back to your settings |
| `/pulse ok <id>` | Approve a wake the agent proposed (when *Agent can arm wakes* is `ask_first`) |
| `/pulse keep\|slow\|stop\|watch <id>` | Answer the governor's card for a paused wake (`watch` pauses it and asks your agent to turn it into a watcher; the next watcher-only trigger or schedule conversion keeps it yours). Any other agent edit of the trigger, timing or note makes it the agent's, except a new time or text you asked for in chat: it gets the agent's interval floor and cache snap, and the unanswered mute applies. |
| `/pulse off` · `/pulse on` | Turn wakes off or back on for this chat. Only you can turn them back on. |
| `/pulse warm on` · `warm off` · `warm` | Keep this chat's prompt cache warm while you're using it (see [Prompt cache](#prompt-cache)); bare `warm` shows its state |

`/pulse` is a control panel, not conversation. Using it never counts as replying to the agent. Anything else you send counts as a reply, including a reaction or an edit on platforms that report them: it resets the unanswered mute and cancels wakes armed to stop when you reply. A reaction or edit counts only when its chat maps to one HeartBeat session; in a chat shared by several sessions (for example DM threads or topics) it is ignored. The other exceptions are listed under known issues: a message queued while the agent is busy on Signal or SimpleX, and a Codex app-server steer.

**Your agent** gets one tool, `pulse` (`create · list · desk · update · pause · resume · cancel · respond · off`), and the bundled `heartbeat2-usage` skill. `desk` lets it read its desk at any point in a turn, the same view as `/pulse desk`. The skill teaches it to:
- rest one wake with `action: pause`, its `id` and `pause_for: "12h"` when it knows when to return; its timer never resumes a wake you paused or a chat you turned off, and it can resume a wake you paused with `/pulse pause` only during your own turn, never from its wake turns;
- take on roles and keep working on them, follow up on what it started, and use its own time well;
- treat your budgets as the rules it works inside, and message you only when it's worth your attention;
- prefer a watcher to a timer whenever a deterministic check can tell "changed";
- answer every wake with `respond`: `outcome` (no_change · progress · done · blocked · needs_attention), `notify`, a one-line `summary`, and optionally `next_check` and `scratch` notes for its next wake. On a one-time wake, a silent `respond` with `next_check` puts it off: the same wake comes back then (quiet hours still apply), so a reminder can wait for a better moment. `done` ends the wake, except a repeating reminder you set with `/pulse add` or asked for in chat: there it means done for this time, `next_check` is ignored, and only you end it. A silent turn (`notify=false`) that ends `progress` counts as real work; only `no_change` and `blocked` count toward slowing a wake down (and a silent `done` on a reminder of yours that comes more often than every 4 hours, toward asking you whether to keep it).

A wake turn is a normal turn in your chat: the agent has the same tools as in any other turn there. HeartBeat 2.0 does not restrict them, so arm wakes in conversations whose tools you are happy to have run while you are away.

Every arm returns a receipt with timing, any quiet-hour hold or unanswered mute, and expiry. A granted owner-requested agent reminder adds: "Counts as your own reminder: not muted or capped." A watcher you asked for adds: "You asked for this watcher: not muted; daily caps still apply." The agent relays that receipt instead of promising exact timing; a proposed wake is awaiting your OK.

Watchers available to the agent:

| Watcher | Fires when |
|---|---|
| `file` | The file changes, or an appended line matches a pattern |
| `process` | A process exits (PID reuse is detected) |
| `url` | A GET response changes, or a pattern appears (10 s hard deadline, 256 KB cap) |
| `command` | A read-only allowlisted command's output changes, it succeeds or fails, or it prints `{"fire": true, …}` |
| Hermes events | A kanban task completes or blocks, a worker exits, a subagent finishes, the API errors, or someone reacts to or edits a message |

Hermes events are selected by `trigger.kind`: `kanban_completed`, `kanban_blocked`, `kanban_worker_exited`, `subagent_done`, `api_error`, `reaction` (with an optional `emojis` filter) and `message_edited`.
Kanban watchers can target one task with `trigger.task_id`, one board with `trigger.board`, or both. Reaction watchers can target one message with `trigger.message_id`.

Only probe and event watchers can carry a `deadline`: it is a one-time "nothing happened" fallback, and the watcher keeps going until it expires. Quiet hours can hold that fallback wake.

## Settings
Voice plugin authors can use the optional [`voice_bridge` registration contract](docs/voice-bridge.md); this release registers transports only, with no voice wake consumer.

These live under `plugins.entries.heartbeat2.settings` and appear in **Settings ▸ Plugins**. The agent's tool can't change them. When a request goes past a bound, the tool tells the agent exactly what it clamped.

| Setting | Key | Default | What it does |
|---|---|---|---|
| Enabled | `enabled` | on | Master switch for wakes and watchers in this profile. |
| Agent can arm wakes | `agent_can_create` | `yes` | yes · ask_first (the agent's wakes wait for `/pulse ok <id>`) · no |
| Opt-out line on wake messages | `stop_hint` | `once` | `once`: teach how to stop on the first delivered notifying wake per profile; `first_per_chat`: once in each chat. Both skip own-time and message-held turns; own-time and report-back deliveries do not use up the line. `always`: the previous first-wake and built-in-wake rule; `off`: never. Existing profiles and chats with a prior notice count as shown on upgrade. Report-back turns never include it; `/pulse off` and “stop checking in” always work. |
| Direct messages only | `dm_only` | on | With the default on, Telegram groups and topics require a grant for that exact chat. Turning it off permits recognized messaging groups and topics globally. |
| Closed-window notifier | `notify_via` | (blank) | Owner-only `<plugin>:<target>`, for example `birdie:assistant`. [Notice setup and limits](#closed-window-notices). |
| Voice bridge plugin | `voice_bridge` | (blank) | Trusted bridge plugin id, optionally `category/name`. Blank means no bridge; changes take effect at the next gateway restart. See the [registration contract](docs/voice-bridge.md). |
| Time zone | `timezone` | (blank) | IANA name such as Europe/Paris. Blank uses the profile's time zone. `/pulse status` shows the zone in use and where it comes from, and says when this setting pins a different zone from Hermes'. When the zone changes, cron and `every … at` wakes move to their local time in the new zone. |
| Quiet hours | `quiet_hours` | `22:00-08:00` | HH:MM-HH:MM, may cross midnight; blank for none. Due one-shots wait until the end, except a one-time reminder you ask for during quiet hours that is due before they end: it comes on time. A recurring reminder you set with `/pulse add` and a time of day (`every 1d at 07:00`) comes at that time too, unless it comes more often than every 4 hours or is more than an hour late. Without a time of day its time varies, and a run that falls in quiet hours is skipped. (During `/pulse quiet for 3h` neither comes: the one-time reminder waits until those 3 hours are over, the recurring one skips that run.) Your agent's own recurring work and roles keep running inside them, silently: their messages are held. `/pulse status` and the agent's desk show the range and whether it is the default. |
| Urgent wakes ignore quiet hours | `quiet_hours_urgent` | off | Let wakes marked urgent through quiet hours. |
| Wake turns per day | `max_model_wakes_per_day` | 24 | Per chat, local day. Each wake turn is a full model turn. A skipped reminder is named as in the row below. The agent's own work leaves your repeating reminders the turns, and the messages, they are expected to need that day, and room for your one-time ones that come before them, which can take all of its messages; if the repeating ones need nearly all, it still has a third of the messages and a quarter of the turns, and its follow-ups have a quarter of the turns more. |
| Wake messages per day | `max_messages_per_day` | 6 | Per chat, local day. If it skips a recurring reminder you set with `/pulse add`, the agent tells you with your next message, once a day for each reminder. |
| Own time (hours between turns) | `own_time_hours` | 0 | 0 = off. The agent gets a turn of its own this often to work on its roles, follow things up, reflect or rest. It runs in your messaging direct chats, and, in each allowed group or topic where you send `/pulse owntime on`. Desktop and TUI chats also require `/pulse owntime on` in that chat: each new conversation has its own context, key and budgets. It's off in groups and topics until you turn it on (also in a Matrix direct room, where Hermes can't tell one person from a few); `/pulse owntime off` turns it off anywhere. Each is a full model turn; quiet hours hold its messages, not its work. |
| Own-time span length (minutes) | `own_time_span_minutes` | 60 | 0–180 minutes. Set 0 to turn spans off. |
| Turns per own-time span | `own_time_span_turns` | 4 | 1–8 turns. The window, minimum interval, wake spacing and available daily turns can lower the count. |
| Own-time spans per day | `own_time_spans_per_day` | 2 | 0–6 spans per chat, counted on the local day they open. |
| Own time note | `own_time_note` | blank | Replace the middle of the own-time note with up to 4,000 characters. |
| Own time note file | `own_time_note_file` | blank | Path inside the Hermes workspace, with relative paths starting there. When own time fires, a readable UTF-8 file up to 8 KiB takes precedence over the inline note. If the file cannot be used, `/pulse status` shows why and the turn uses the inline note or default. The workspace follows the profile's configured terminal directory, or Hermes's default when none is set. Set an absolute `terminal.cwd` if Hermes falls back to the directory the gateway or app was started in. |
| Own time playbox | `own_time_playbox` | blank | Up to 5 comma-separated paths, each up to 200 characters. The pointer check skips these paths and the own-time note only lists them. Neither opens or stats these paths from the playbox setting. `bridge op=import` reads the one file the agent names, including a file inside the playbox. |
| Daily priced-spend limit for the agent's own turns (USD) | `daily_cost_limit_usd` | 0 | 0 = none. Checked before each of the agent's own turns: once today's priced spend on turns it started reaches this, they stop until tomorrow. It is not a hard ceiling on a turn already running. Your own reminders still fire; a recurring one you asked for in chat is skipped, and the agent tells you with your next message. Unpriced routes are not counted; /pulse status shows how many calls were unpriced. |
| Turns per role per day (default) | `role_turns_per_day_default` | 6 | A role's budget when none is set for it. Each turn is a full model turn. |
| Most turns a role may take per day | `role_turns_per_day_max` | 12 | Caps every role budget. A budget you set with `/pulse budget`, or a lowering you ask the agent for, is a ceiling the agent can go under but never raise. The chat's wake-turn limit still applies. |
| Follow-ups a role may arm per turn | `max_children_per_wake_turn` | 3 | How many wakes or watchers one role or own-time turn may create. Other wake turns may create two, or this many if it is lower. |
| Unanswered messages before mute | `max_unanswered` | 2 | Wakes you armed, and reminders you ask for in chat, one-time or at fixed times, always fire; watchers you ask for in chat still send their alerts, within the daily caps. The agent's own one-time wakes, recurring work, roles and watchers keep running silently, with their messages held until you reply. An edit the agent makes on its own revokes the exemption (for a one-time reminder or watcher you asked for in chat, so does a resume on its own). A new time, a new text or a resume you asked for in chat doesn't, if the agent says so (`owner_asked`), nor does a watcher-only conversion you requested with `/pulse watch`. |
| Sleep after days without your message | `sleep_after_days` | 0 (off) | After this many days with no message from you in a chat, the agent's own wakes, roles, own time and watchers there run no model turn until you write again; a `/pulse` command doesn't count, a reaction does. Its one-time wakes wait for you, and so does a one-time reminder of yours that it edited; its recurring work skips, and its watchers keep checking and hold one result for your return (a watcher that expires first drops it; a one-time wake that does is named to you once). A report-back of results from watchers you asked for still runs. Your own wakes, reminders and watchers you asked for in chat, and the keep-warm, still run. Recurring reminders that were the agent's idea sleep too, and so does an owner wake the agent has edited. The built-in check-in sleeps as well, so set this longer than the check-in hours or the check-in never fires. `/pulse status` says when a chat is asleep. |
| Shortest repeat (minutes) | `min_interval_minutes` | 15 | Floor for every recurring time wake. |
| Shortest agent timer without a watcher (minutes) | `agent_ungated_floor_minutes` | 55 | Floor for recurring timers the agent arms without a watcher. |
| Minutes between wake turns | `wake_spacing_minutes` | 10 | Per chat. When several wakes wait, your reminders and the alerts you asked for go before the agent's own, and the agent starts none of its own this long before a reminder of yours, if its wake still has a free place afterwards (within the hour, before it expires or quiet hours begin, within the daily limits). A reminder that comes more often than once an hour, and a watcher after its third alert in an hour, wait their turn. When three turns in a row, within three hours (longer with a longer spacing), went to wakes ahead of one that can send a message and has waited for an hour, that one goes before all that came due after it. A one-time wake of the agent's that can't speak lets yours go first, and yours don't wait behind it. |
| Fastest watcher check (seconds) | `probe_floor_seconds` | 60 | Watchers never check more often than this. |
| Active wakes per chat | `max_active` | 50 | Active or proposed wakes and watchers in one chat. Check-ins, own time and keep-warm don't count. Turns and messages have their own daily limits. What you add or ask for in chat doesn't have to fit beside the agent's one-time wakes that are due and wait for a limit. `/pulse status` shows how many are in use. |
| Active wakes across the profile | `max_active_profile` | 200 | The same count across all of this profile's chats. |
| Longest lifetime (days) | `max_lifetime_days` | 14 | The agent's recurring wakes, watchers and follow-ups expire by then; agent recurring wakes default to 7 days. Roles, own time and recurring reminders you set with `/pulse add` or ask for in chat have no lifetime limit. |
| Longest owner one-time reminder (days) | `max_reminder_days` | 365 | Owner-requested one-time reminders, including `/pulse add`, can be due up to this many days out, with `max_lifetime_days` of grace after a long reminder's due time. The hard end is the sum of both settings. If `max_lifetime_days` is larger, its existing bound applies instead; maximum 3650 days. |
| Check in after a long silence | `owner_silent_checkin` | off | Off by default. One check-in per silence in messaging chats, with how to turn it off. No built-in check-in in Desktop or TUI chats. |
| Keep-warm pauses after (hours without your messages) | `keep_warm_idle_hours` | 12 | For chats where you turned on `/pulse warm`: pings stop once you haven't written for this long, and start again when you do. |
| Keep-warm smallest context (tokens) | `keep_warm_min_tokens` | 20000 | No ping while the chat's prompt is smaller than this: a cold start is cheap then. |
| Silence before a check-in (hours) | `checkin_after_hours` | 24 | Doubles for the next silence if a check-in is ignored. |
| Wake-from-wake depth | `max_rearm_chain` | 2 | How many wakes deep a chain armed inside wake turns may go; a message from you resets it. |
| Empty fires before slowing down | `noop_slowdown_after` | 3 | A recurring wake that keeps finding nothing doubles its interval after this many. |
| Slow-down multiplier | `noop_backoff_factor` | 2 | How much each slow-down stretches the interval. |
| Longest slowed interval (hours) | `noop_max_backoff_hours` | 24 | Slowing down stops at this interval. |
| Empty fires before suggesting a watcher | `suggest_gate_after` | 4 | The wake text suggests turning the timer into a watcher. |
| Empty fires before pausing | `noop_pause_after` | 6 | Pauses the wake and asks you once: keep, slow, stop or watch. |
| Ignored messages before pausing | `ignored_pause_after` | 3 | Delivered messages with no reply in the engagement window. A recurring reminder you set with `/pulse add` or ask for in chat doesn't pause for this: after that many, the next one of a reminder without an end says that it goes on until you say stop, at most once in 30 days. |
| Errors in a row before pausing | `error_pause_after` | 5 | Errors in a row before pausing. |
| Reply window (hours) | `engagement_window_hours` | 6 | A reply within this window counts a delivered message as useful; one of a recurring reminder you set with `/pulse add` or ask for in chat counts without a reply. It undoes a slow-down back to the next check the agent asked for, and lifts a no-op or ignored pause you haven't been shown yet. |
| Catch-up window (hours) | `catch_up_hours` | 6 | An agent one-shot more than this late after downtime is reported as missed instead of firing. Your own reminders (from `/pulse add`, or asked for in chat) get their turn after downtime, even past their expiry: more than 15 minutes and up to 24 hours late (or this window, if longer) they fire and say they are late; later than that, the turn only tells you in one line which reminder was missed and when it was due, and doesn't do its work. A reminder whose turn was cut off before the model answered, by a restart or by an error that isn't a provider failure (quota, sign-in, outage), comes back instead, up to three times, and says when that turn was due. Downtime is time the gateway was down, HeartBeat was switched off or Hermes' emergency stop was on, not quiet hours. |
| Allowed watcher commands | `probe_commands` | `gh pr view, gh pr checks, gh run view, gh run list, git ls-remote, git status, git log` | Comma-separated argv prefixes for command watchers. Blank disables command watchers. `{python}` at the start of an entry stands for the Python running Hermes, so `{python} /path/to/check.py` keeps working when Hermes updates its bundled Python; the next word in the entry must be the script (an entry with nothing or an option such as `-I` after `{python}` allows nothing). |
| Secrets for watcher commands | `probe_command_env` | blank | Optional `<allowed command> = NAME, NAME` rules, separated by `;`: a command watcher admitted by that allowed command gets those variables from Hermes' environment (for example an API key in your `.env`). Only you can set this; PATH, HOME, LD_\*, DYLD_\*, PYTHON\*, HERMES_\* and the other names listed in SECURITY.md are refused, but other variables that change how a program runs (such as `GIT_SSH_COMMAND` or `NODE_OPTIONS`) are not, so name only what the command needs; and the command's program must be a bare command name or an absolute path, and a `{python}` script an absolute path. Pass a secret only to a command that doesn't print it and can't be pointed at another host: its output reaches your agent, and your agent chooses the arguments after the allowed command and the folder it runs in, so don't grant a secret to a program that reads config or code from that folder (git, npm). |
| Silence check-ins | `source_silence` | on | Silence check-ins. |
| Process watchers | `source_process` | on | Process watchers. |
| File watchers | `source_file` | on | File watchers. |
| URL watchers | `source_url` | on | URL watchers. |
| Let URL watchers reach private and local addresses | `url_allow_private` | off | Allow private and local URL targets (loopback, private ranges). Cloud metadata and the whole IPv4 link-local range 169.254.0.0/16 stay blocked, as Hermes treats that range as metadata. |
| Command watchers | `source_command` | on | Command watchers. |
| Hermes event watchers | `source_events` | on | Kanban, subagent, API error and reaction events. |
| Tell the agent what's armed | `presence_line` | on | One short context line on your turns while something is armed. |
| Ledger history (days) | `ledger_days` | 30 | Ledger history (days). |

## Guardrails, briefly
Every guardrail is configurable:
- Recurring timers repeat at most every 15 minutes, or every 55 minutes when the agent arms one without a watcher. Watchers check at most once a minute.
- Roles and own time don't expire on a timer; a role's explicit expiry can be up to 365 days out (`max_reminder_days`). A recurring reminder you set with `/pulse add`, or ask for in a messaging chat ("remind me every day at 9"; in the Desktop app and the TUI use `/pulse add`), runs until you stop it; every 30 days it asks in its own message whether you still want it, and no answer means it goes on. Every other wake expires after 14 days at most, except a one-time reminder you ask for, which can be due up to 365 days out (`max_reminder_days`, never below `max_lifetime_days`). A reminder due later than 14 days stays deliverable for 14 days after its due time, so downtime at the due time follows the catch-up rule instead of expiring silently.
- A wake that could not fire before it expires is refused, including an owner-silence wait or a probe's next check without a deadline. On create, an implicit lifetime stretches to fit, up to the maximum. Existing wakes keep their expiry; an edit past it is refused with a hint to set `until.expires` when extending can help, otherwise it names the maximum lifetime. Quiet hours count at the real dispatch time for one-shot times and watcher deadlines. A timed quiet override chains into the default quiet hours if they still apply when it ends. A one-shot outside the catch-up window is refused; one due now fires on the next check. A timed resume that cannot fit ends the wake with a notice. Receipts name the silence duration and are at most 240 characters; long ones end with an ellipsis.
- The daily model-turn cap holds watchers until capacity frees, including on a new local day. Under the daily message cap your watchers wait the same way, and agent watchers run silently with their messages held. The agent's own one-time wakes do the same: at the turn cap or the daily spend limit they wait for the next local day, and at the message cap they run silently. Your unedited one-shot reminders, including one-time reminders you ask for in chat, bypass both caps.
- After 2 unanswered messages, built-in check-ins drop their occurrence. The agent's own one-time wakes run silently, once, and you hear the result after your next message; quiet hours still make them wait. (After the message cap one report-back turn can bring it sooner, except when a restart, an error or a new conversation cut the turn off after it gave its result.) Like all of the agent's own work, they leave your recurring reminders the turns and messages those still need that day, but when those reminders alone need more than three quarters of the chat's daily turns, the agent's one-time wakes that can speak may use a quarter of them (6 of 24), and the rest of its work another quarter: a reminder that needs the whole daily limit, such as every hour without quiet hours, can lose six ticks a day to one of them and twelve to both. A single reminder once a day keeps its turn beside them; with a limit of one turn a day the agent's wakes then wait until they expire. Once the day's turns are used up they wait for the next day. While they can't speak they have no such share, use at most half of the chat's daily turns (`/pulse status` counts them as silent follow-ups), and let a wake of yours that is due within the spacing, or an alert from a watcher you asked for, go first. When an error (other than a model provider failure, which Hermes reports itself), a restart or a new conversation cuts off a turn of such a wake, it isn't run again and is named to you once (after five of them the rest are only counted), unless it had already chosen to stay silent. If it could speak, a stop of yours isn't named; if it couldn't, whatever cut it off is. One that was to end when you reply just ends then. In the app only silent turns are named, and not after a Stop. One that expires before its turn comes is named to you once (from the eleventh on, only counted). A one-time reminder of yours that the agent edited on its own waits and is held the same way. The agent's recurring work, roles, own time and watchers keep running with their messages held; quiet hours and the daily message cap hold their messages the same way. Wakes you armed, and reminders you ask for in chat, one-time or at fixed times (the agent marks them `owner_asked`), still fire unless the agent edited their trigger, timing or note on its own. `/pulse list` shows when you asked for a recurring one, and the id of that message where Hermes gives one. When you ask the agent in chat to move one, to change its text, or to pause it and start it again, it stays yours; the agent has to say that you asked, and the log keeps that claim with the id of the message that began the turn, where Hermes gives one, and of the turn it was made in. A watcher you ask for in chat, such as "tell me if my flight is delayed", is marked the same way and still sends its alerts; the daily message cap and quiet hours hold them as usual; a watcher-only conversion you requested with `/pulse watch` keeps owner status. Held matches merge, keeping the latest payload; pauses preserve them and expiry is visible in `/pulse why`.
- A wake turn that carries untrusted data, such as a log line or a web page, cannot arm new recurring work. Neither can a later wake turn that is shown a held report such a turn wrote.
- Hermes' emergency stop halts every wake.
- `/pulse off` stops everything in that chat, and only you can turn it back on.

## Cost
A wake turn is an ordinary model turn in that conversation. It is billed like a message, and its size is your conversation's context size: on a long-running agent that can be 100–200k input tokens per wake. Watchers, gates and skipped wakes cost nothing. `/pulse status` and `/pulse ledger` show warm/cold wake counts and estimated cost when priced, otherwise the in/cached/written/out split. The ledger also counts `no_verdict` turns. Start with watchers and long intervals.

## Prompt cache
Claude marker routes use Hermes' 5m/1h/auto setting; GPT-5.6+ and GPT-6.x on OpenAI API routes use 30m.
The Codex OAuth route is reported as unknown until learned.
Other routes learn a conservative TTL only after both warm and cold gaps are observed. On Claude models, whose caches last at least 5 minutes, a cache miss less than 5 minutes after the previous call means the prompt changed, not that the cache expired, so it doesn't count as a cold gap.
Agent recurring intervals near the TTL snap below it with downward jitter, respecting floors.
Owner wakes, cron and anchored repeats retain their timing. Cache lines show the effect and warm interval.

**Keep a long chat warm: `/pulse warm on`.** On a long conversation, the first message after the cache expires rewrites the
whole prompt at the cache-write price (about 2x input on a 1h Claude cache), where a warm message pays the read price (about
0.1x). `/pulse warm on` turns on keep-warm for that one chat: just before the cache would expire, HeartBeat sends a tiny silent
turn ("reply [SILENT]", no tools) that reads the cache and keeps it alive, so the next real message stays warm. If you don't come back before it pauses, those pings were spent for nothing, so the pause is set with that in mind.

**Why keep-warm pays.** A ping costs a cache read; the cold start it prevents costs a cache write of the whole prompt. A worked example at one Claude model's list prices ($0.20 per million tokens to read the cache, $8 per million to write a 1-hour cache), on a chat whose prompt is about 450,000 tokens:
- A ping reads the cache: about $0.09.
- A cold start rewrites the whole prompt: about $3.60, about 40 times a ping.
- So about 40 pings cost the same as one cold start they prevent. In one measurement on a long, busy chat, keep-warm fired 72 times in 16 days for about $10 in total, which it earns back by preventing 3 cold starts.
- The ratio holds at any prompt size, because both costs scale with the prompt. That is why keep-warm skips small prompts (`keep_warm_min_tokens`), where a cold start is cheap anyway, and pauses after `keep_warm_idle_hours` without your messages, when the cache is unlikely to be used again.
Prices differ by model and change over time; `/pulse ledger` shows the pings' own cost on its own row.

- It pings only where a ping can pay off: on routes whose cache lasts 30 minutes or more, while the chat's prompt is at least
  `keep_warm_min_tokens`, and while you've written in the last `keep_warm_idle_hours`. When you come back, it starts again.
- Any real turn in the chat (yours or a wake's) moves the next ping out, so an active chat gets no pings. It never pings a cache
  that has already gone cold.
- Pings are silent, aren't wake turns, and don't count toward wake turns, messages, active items or the daily priced-spend limit
  for the agent's own turns. `/pulse status` and `/pulse ledger` show them on their own row with their cost.
- Only you turn it on or off (`/pulse warm off`); the agent can't. When the route doesn't report the cache lifetime,
  HeartBeat uses the longest gap it has seen stay warm on that route. Claude caches last 5 minutes or 1 hour, so once a Claude
  route has stayed warm past 15 minutes HeartBeat counts on the hour, even on a route new after a model switch (a shorter
  warm gap can be timing skew on a 5-minute cache), and a shorter
  cold miss (a compaction or a rebuilt system prompt changes the prompt) doesn't stop keep-warm. Two pings in a row whose first model call finds the cache cold do, until a reply on that route reuses the
  cache after more than 15 minutes or you run `/pulse warm on` again. On other models' routes, a cold miss shorter than the
  longest warm gap stops it. `/pulse warm`,
  `/pulse status`, `/pulse list` and the agent's list say why no ping is due. When keep-warm has been unable to ping for two
  hours because the cache lifetime is unknown or short, caching is off, or two pings in a row found it cold, the agent tells
  you once, on the next message you send (not while HeartBeat is off in the chat). A model switch starts the two hours again
  for the new model. A small context or your rest is not a reason in itself, since keep-warm wouldn't ping then anyway, but
  time you spend resting still counts toward the two hours.
- Hermes has no per-turn output cap for plugins, so the ping asks for a one-word reply rather than enforcing it.
- Hermes builds that include its own prompt-cache warmer (NousResearch/hermes-agent#156455, merged after Hermes 0.23.2) keep
  most chats' caches warm by themselves, and HeartBeat can't yet see that schedule. In a chat that warmer handles, turn
  `/pulse warm off`, so the chat doesn't run two warmers that each bill their pings. Keep it on where Hermes doesn't warm: it
  skips requests it can't replay, such as Claude with a fixed thinking budget (`budget_tokens`) and mixture-of-agents routes.
  HeartBeat will step aside on its own once Hermes lets plugins read the warm schedule (#23).

## Security and privacy
Disclosure — wakes and watchers run full turns on the conversation's own model, billed like any message; command watchers run allowlisted read-only commands without an approval prompt; URL watchers make the GET requests you configured; state stays in the profile's plugin-data; no telemetry. Command environments use Hermes' sanitizer on an allowlisted base and carry no provider, bot or GitHub tokens unless you name one for an allowed command in `probe_command_env`; gh uses its own hosts.yml or keyring. URL watchers always block cloud metadata, and block private/local addresses unless `url_allow_private` is enabled, checking every hop at connect time. File watchers honor Hermes read blocks at arm/update and every check, including rotation. Helpers run in the watcher's profile scope.

Command watchers:
- use an allowlisted environment that does not pass proxy or custom-CA variables yet, unless you grant them in `probe_command_env`;
- run only argv prefixes from your allowlist. The default is `gh pr view/checks`, `gh run view/list`, `git ls-remote/status/log`;
- run with no shell and no terminal;
- refuse output, config, editor, browser and mutating flags and verbs, including gh `--jq`/`-q` and `--template`/`-t`;
- have the whole process group killed after 30 seconds.

The argv guard is not a sandbox: only allow programs you trust to be read-only. URL watchers refuse credentials in the URL and send no cookies, auth headers or proxy settings. Wake turns keep the conversation's normal tools and permissions. Full threat model and limits: [SECURITY.md](SECURITY.md).

The default command allowlist still permits `gh -R HOST/...` and `git ls-remote <url>` to reach any host the machine can reach; the current release keeps this exception.

## Roadmap

The [roadmap tracker](https://github.com/electricsheephq/heartbeat2/issues/139) lists each milestone and what it covers.

- [v0.5: beyond developer tools](https://github.com/electricsheephq/heartbeat2/milestone/13): owner-authenticated per-chat grants (#97), first when features resume
- [Backlog: maintenance intake](https://github.com/electricsheephq/heartbeat2/milestone/8)
- [Research / blocked](https://github.com/electricsheephq/heartbeat2/milestone/6)

## Compatibility and known issues
### Where wakes run

| Conversation | Support |
| --- | --- |
| Messaging DMs | Hermes ≥ 0.21.6, with injection consent |
| Messaging groups and topics | Exact Telegram grants with `dm_only` on, recognized messaging groups and topics with it off |
| Desktop and TUI | Hermes 0.23+ with local-session plugin injection and consent |
| CLI | Refused; plugin turns are not shown |
| API server | Refused; plugin turns are dropped |
| Cron | Refused |

Wakes can't run in the Hermes CLI: it doesn't show plugin turns. Use the Desktop app, the TUI or a messaging chat.

Wakes can't run in API-server sessions yet: Hermes drops plugin turns there. Arm it from the Desktop app, the TUI or a messaging chat.

This Hermes version can't deliver wakes to app sessions. Update Hermes, or use a messaging chat.

The last message applies to Desktop/TUI hosts without local-session injection support. `/pulse warm` stays messaging-only: a closed app window makes keep-warm pointless.

Desktop and TUI wakes stay held while their app window is closed. An optional `notify_via` notice can tell the owner to reopen that chat; it does not run the wake elsewhere.

### Allow one Telegram group or topic

Keep `dm_only` on to permit one Telegram group or forum topic at a time. Add the owner's Telegram ID to Hermes's Telegram `group_allow_admin_from` list, then have the owner type `/pulse allow here` **in the group or topic**. Repeat in each topic you want to allow. General counts as its own topic. Wakes require gateway injection consent.

A grant lets people admitted there arm wakes and watchers through the agent. HeartBeat treats them as the owner in that chat ([#312](https://github.com/electricsheephq/heartbeat2/issues/312)). With the group admin list set, Hermes limits `/pulse` commands, including turning on own time and paid keep-warm, to group admins unless the operator allows `pulse` for users. In a group without topics, `/pulse off` stops the sender's own items with the default per-person sessions. In a shared session it stops that shared session. `/pulse revoke here` takes the grant away for the whole chat, cancels pending work, fences queued turns and clears own time and keep-warm. An already-started reply may finish.

Hermes treats an admin's forwarded command as typed by that admin. After you turn `dm_only` on, an older one-time wake (armed before the upgrade) from a per-person group session may wait until the person who armed it writes in that chat again, and is skipped if it comes due first. Allowing the chat repairs the session that sent the allow and the sessions whose chat route HeartBeat had already observed. A session it first routed after the allow, while `dm_only` was still off, or saw only through a reaction, isn't repaired, and allowing the chat again doesn't repair it (#314). Ask the person who armed the wake to send a message there after you turn `dm_only` on. DMs and app chats can't grant. If the agent is busy, send the command again when it is idle. If Telegram rejects the topic when a wake is sent, Hermes may post it in the main chat. Telegram edit and reaction watchers require an unthreaded shared session.

### Closed-window notices

The owner can set `plugins.entries.heartbeat2.settings.notify_via` to `birdie:assistant` (then restart Hermes). Install and configure the notifier plugin separately. Blank disables notices; invalid values are ignored. `/pulse status` shows whether the notifier is connected.

After a chat's oldest closed-window hold reaches ten minutes, HeartBeat sends one short count-and-time notice per held episode. It includes no wake titles or contents. The chat's quiet-hours override (or profile quiet hours when there is no override) and daily message cap defer it; the unanswered mute does not. Off or paused chats send no notice. A queued notice counts as one message, without increasing the unanswered count. One wait gets one notice. Before a notice is sent, the wait ends when a wake in that chat runs (an accepted injection) or no wake is held there any more. After a notice is sent, it lasts until a wake runs in the reopened chat or the owner writes there, and at most a day after the notice, so a window closed for days gets at most one notice a day.

`queued` means accepted by the notifier's bus, not read by anyone. Failed sends retry after five minutes for the first three attempts, then hourly, stopping after 24 hours. A timeout or Birdie's “can't reach birdie” error shows **may repeat**: the notifier couldn't confirm the send, and the message may already have gone, so a retry can duplicate it. **notifier not ready** means no sending-profile token is available yet; Birdie obtains one after that profile's first turn. Hosts without the plugin event bus show **not connected**. Plugin authors: [notifier handshake](docs/notifier.md).

### Known limits

- **Who counts as you.** A one-time reminder you ask for passes the unanswered mute and the daily limits, and a repeating one runs until you stop it. So the agent may set one in your name only in a turn that carries your message. HeartBeat judges that by what Hermes says about the message, and sometimes that isn't enough. These turns can wrongly count as yours, and a reminder set in one of them then has the same rights:
  - a bot's message that waited in Hermes' queue while the chat was busy, in chats where bots may write to your agent ([#391](https://github.com/electricsheephq/heartbeat2/issues/391));
  - on Desktop and the TUI, some turns Hermes starts itself: a `/loop` whose prompt is a slash command or that picks up a waiting attachment, a batch of Kanban notices, and the notice of an `async_rewake` shell hook ([#392](https://github.com/electricsheephq/heartbeat2/issues/392));
  - on Hermes 0.23.x with `compression.in_place` off, a subagent started in a turn that Hermes began itself, after its conversation was compressed and a finished subagent of its own was continued ([#395](https://github.com/electricsheephq/heartbeat2/issues/395)).

  The other way round, a message of yours can count as the agent's, and a reminder asked for in it is then not treated as yours: when Hermes merges it into a `/goal` turn ([#376](https://github.com/electricsheephq/heartbeat2/issues/376)), when it starts with one of Hermes' own notice headers, when Desktop or the TUI sends it hidden ([#383](https://github.com/electricsheephq/heartbeat2/issues/383)), or when a bot forges its header ([#390](https://github.com/electricsheephq/heartbeat2/issues/390)). Ask again in a message of its own. Most of these need Hermes to say where a turn came from ([NousResearch/hermes-agent#69882](https://github.com/NousResearch/hermes-agent/issues/69882)).
- **Silent wakes on Hermes 0.21.** If Hermes stops in the middle of a silent wake (a restart or an update) and resumes it, the reply can appear in the chat: after a tool call ([#399](https://github.com/electricsheephq/heartbeat2/issues/399)), after a second stop ([#400](https://github.com/electricsheephq/heartbeat2/issues/400)), while the reply was being written ([#401](https://github.com/electricsheephq/heartbeat2/issues/401)), and in groups, topics and shared threads ([#403](https://github.com/electricsheephq/heartbeat2/issues/403)). Hermes 0.23.1 and later don't replay such a turn.
- **A result held back by a limit** can reach you twice if you write just as the turn that reports it starts. A silent turn that ends without the agent's `respond` leaves no result to pass on; in messaging chats the agent is told of it at your next message, in an app the wake just reads as done.
- **Fallback replies on Telegram.** Formatting a Markdown table can make Hermes split one fallback part into multiple Telegram messages. If the second piece fails to send, retrying that part can repeat the first.
- **When the app backend shuts down mid-wake,** its next start sends the configured failure notice for a one-time wake you asked for or that was marked urgent. A client crash, takeover or orphan reap still looks like a silent Stop until Hermes reports a stop reason. [NousResearch/hermes-agent#160325](https://github.com/NousResearch/hermes-agent/issues/160325)
- **App windows:** a silent or held-message turn still shows its text in the window (a Hermes limitation, [NousResearch/hermes-agent#156465](https://github.com/NousResearch/hermes-agent/issues/156465)). The wake asks the model to reply with exactly `[SILENT]` when it is not notifying, and on every turn while messages are held (the summary it saves with `pulse respond` is what HeartBeat keeps), but streaming text cannot be hidden by the plugin. Nothing is pushed to a phone. When Hermes retires a closed window's session, a wake waits and retries every minute; reopening the conversation lets it run, subject to expiry and the usual limits. Hermes may keep a disconnected window's session live for about five minutes, so a wake can run unseen during that grace period.
- **A wake turn that fails at the provider** (quota, auth, outage) shows Hermes's own failure notice in the chat. The plugin cannot suppress it ([NousResearch/hermes-agent#136749](https://github.com/NousResearch/hermes-agent/issues/136749)). HeartBeat 2.0 settles that wake once Hermes ends the turn (some provider errors leave it open until the agent timeout, [#27](https://github.com/electricsheephq/heartbeat2/issues/27), blocked upstream by [NousResearch/hermes-agent#137357](https://github.com/NousResearch/hermes-agent/issues/137357)). Until a model call succeeds, one-time reminders you asked for and urgent wakes outside roles can each try once, while other wakes wait for recovery trials spaced 5 min, 15 min, 1 h and then 4 h apart (15 min then hourly for quota and billing failures), and HeartBeat groups missed reminders and urgent wakes into one notice per chat after recovery, shown with that chat's next turn, unless the app backend already recorded a failure notice for that wake.
- **In messaging chats, silence covers the final reply.** `notify=false` keeps the agent's reply out of the chat. Hermes still posts two kinds of text on its own: interim messages (text the model writes alongside a tool call; Hermes's `display.interim_assistant_messages` is on by default) and tool-progress bubbles (on by default on Discord; WhatsApp and Matrix show new tools; Telegram and Slack hide them). The wake text tells the model to write nothing alongside tool calls, but a model can still do it. To keep wakes fully silent, set `display.interim_assistant_messages: false` and, where tool progress is on, `display.platforms.<platform>.tool_progress: off`. A quiet-injection option is requested upstream ([NousResearch/hermes-agent#136825](https://github.com/NousResearch/hermes-agent/issues/136825)).
- **Model-fallback notice (Hermes before v0.23.5).** On Hermes before v0.23.5, when Hermes falls back to another model during a wake turn, its fallback notice is posted to the chat, even for a wake that stays silent ([NousResearch/hermes-agent#137738](https://github.com/NousResearch/hermes-agent/issues/137738)). The plugin cannot suppress it there. Hermes v0.23.5 and later no longer post it on wake turns ([NousResearch/hermes-agent#156885](https://github.com/NousResearch/hermes-agent/pull/156885)).
- **Messages sent while the agent is busy.** On Signal/SimpleX, a message that waits in Hermes' queue while a turn is running (a photo, or any message when `busy_input_mode` is `queue`) reaches the agent without a message id, so HeartBeat 2.0 does not count it as your reply. The unanswered mute and the silence check-in treat you as silent until your next message. Text you send mid-turn in the default mode is counted. With the Codex app-server runtime, its native steer (text you send into a running wake turn) is not detected, so a wake that decides to stay silent can leave that steer unanswered.
- **`/pulse` while the agent is mid-turn, on Hermes before 1.0.2.** From 1.0.2 on, `/pulse` answers at once and doesn't interrupt the turn; `cancel`, `pause` or `off` silences a wake that is running. Commands that need the owner check (`allow here`, `revoke here`, `private here`, `fallback here` and the `off` forms) may ask you to send them again once the agent has finished. Older versions don't run a plugin's slash command sent while the agent is running a turn: they drop it without a reply, or hand it to the model as text, and it is not retried ([NousResearch/hermes-agent#131051](https://github.com/NousResearch/hermes-agent/issues/131051)). A `/pulse` command normally answers within seconds. If it doesn't, the agent was mid-turn (possibly a silent wake turn that posts nothing). Wait a minute and send the same command again, with its arguments (for example `/pulse off`, not bare `/pulse`). Then check its reply or `/pulse status`.
- **Memory providers see wake text as a user turn** ([NousResearch/hermes-agent#130622](https://github.com/NousResearch/hermes-agent/issues/130622)). An external memory provider may store a wake's instructions as if you had written them.
- **Kanban watchers only see tasks whose worker runs in this profile.** A task assigned to another profile completes in that profile's worker, out of sight.
- **`codex_app_server` turns drop per-turn context**, so the presence line and governor card don't reach the model on that provider path. Wakes still fire, and silence still works.
- **File watchers poll.** A truncate-and-regrow or a replacement that happens entirely between two checks can be missed. Reading catches up within 4 MB per check, and lines over 256 KB are skipped.
- **Proposals (`agent_can_create: ask_first`).** A reminder the agent arms stays a proposal until you send `/pulse ok <id>`, and its receipt says "Not set yet". The reminder keeps the time you asked for: confirming late does not restart the delay. In the live benchmark, the model sometimes describes the delay as starting at confirmation (1 of 6 replies on GLM 5.3). The receipt is the source of truth.
- **Notes, scratch, summaries and event payloads are stored in plaintext** in `<profile>/plugin-data/heartbeat2/pulse.db`. Don't watch credential files.
- **Live proof so far:** one profile (Telegram DM, GLM model) covered a delivered follow-up, a silent verdict and survival across a gateway restart. A live-model journey smoke in an isolated rig ([round 6](https://github.com/electricsheephq/heartbeat2/issues/11#issuecomment-6241146575): GLM 5.3, pinned Hermes, loopback Bot API, 3 tries per journey) armed reminders from the owner's own words and delivered them on time in 3 of 3 tries for relative and clock-time reminders. In that run, no wake was armed on a reply or stop turn, and nothing was delivered after a stop. It measures one model on a stand-in Bot API, not a reliability rate. The deterministic benchmark suite simulates the engine; it does not measure live delivery.

## Troubleshooting
- **`/pulse` shows a YAML snippet.** The consent key isn't set yet: set it (see [Try it](#try-it)) and restart the messaging gateway.
- **`/pulse` works, but the agent says it has no reminder tool, or uses another one.** The conversation is older than the plugin. Send `/new` and ask again. In a one-to-one messaging chat your reminders move to the new conversation. Watchers stop there, and in groups and app chats everything but roles does: `/pulse list all` shows them, `/pulse resume <id>` brings one back, and `/pulse resume orphaned` all that can still come back ([limits](#using-it)).
- **`/pulse` doesn't answer.** On Hermes before 1.0.2 the agent was probably mid-turn: those versions don't run a plugin command sent during a turn. Wait a minute and send the same command again.
- **A message never arrived.** If the chat refused a wake's reply (a deleted chat, a blocked bot), `/pulse why <id>` and `/pulse status` say it was not delivered and why, about five minutes later. That message doesn't count as unanswered, but it still uses a slot of the daily message cap. HeartBeat reads this from Hermes' own delivery record, so it stays silent when that record is off or unclear, for example when another turn starts in the chat within a minute. A deleted Telegram topic isn't caught: Hermes sends the reply to the group's General topic and records it as delivered (#297, #338).
- **Receive refused wake replies in another chat.** With Hermes v1.0.2 or later, use `/pulse fallback here` in a one-to-one chat on the same messaging platform, a Slack group DM, or a Telegram group or topic where you used `/pulse allow here`. Slack and Discord channels are ineligible. HeartBeat posts when the admin who set the fallback next writes there, including for urgent wakes and reminders you asked the agent to set. [Immediate fallback delivery is planned in #348](https://github.com/electricsheephq/heartbeat2/issues/348).
  Waiting posts follow the fallback chat's quiet hours, including its setting for urgent exceptions, and its daily message limit. Each queued reply or notice counts as one message even if split into parts. If quiet hours begin while a reply is posting, HeartBeat finishes that delivery attempt. Items held by these limits wait for a later message from the owner.
  Your one-to-one fallback, including a Telegram topic in your own private DM, can receive full replies from your own one-to-one wakes. Wakes from other people's DMs stay in their own wake history. Refusals from groups or topics where HeartBeat may still speak give the chat name and wake title. Those source chats include ones with `/pulse allow here` and groups or topics when `dm_only` is off. Slack group DMs and Telegram groups and their topics receive notices only.
- **A wake didn't fire.** `/pulse why <id>` lists its recent triggers, states and reasons, such as quiet hours, the unanswered mute, a daily cap, a chat asleep after `sleep_after_days` or a busy chat. `/pulse test <id>` previews the checks without sending anything or calling a model.
- **The agent won't change a scheduled job in a wake.** On Hermes 1.1.0 and later, that needs your tap on a card, and in a wake you may not be there. HeartBeat refuses the change so the chat doesn't wait; the agent asks you in its reply, or after your next message while its messages are held. Answer it, and the card appears in your own turn.
- **A wake ran but its turn ended without an answer.** The agent never got to call `respond`, for example because another plugin blocked the `pulse` tool, so nothing was sent. In messaging chats, a one-time reminder you set or asked for comes back after 10 minutes, up to three times, and then the agent is told. The agent's own one-time wakes aren't run again, because their work may be done already. For those, for every repeating wake (whether you or the agent set it), for `when silent` wakes you set, and for watchers you set or asked for, the agent is told on your next message which wake it was and when it ran, so it can check. One that repeats is named once until one of its runs is answered. Up to five are named in full, what you are known to have asked for first; the rest are listed by id. Roles, own time, built-in check-ins, and the agent's own watchers and `when silent` wakes aren't named.
- **Arming is refused in the CLI or API server.** Use the Desktop app, the TUI or a messaging chat (see [Where wakes run](#where-wakes-run)). If a Desktop/TUI host cannot deliver to app sessions, update Hermes or use a messaging chat.
- **A Telegram group or topic is refused.** With `dm_only` on, the owner can type `/pulse allow here` in that chat after their Telegram ID is on the Hermes group admin list.
- **The agent's messages stopped.** `/pulse desk` says why messages are held: quiet hours, the unanswered mute (after 2 unanswered messages by default) or the daily message cap. Those messages aren't sent later on their own: on your next message, or on the agent's next turn that can send, it gets a short list of the held results and tells you what still matters.

### Reporting a bug

In the affected messaging-gateway chat, run `/pulse status` (or `/pulse`) for scheduler state, consent, counts and next due.
Read recent logs with `hermes logs -n 300 | grep -i heartbeat`; share only short excerpts with secrets, identifiers and private text removed.
Do not fire a wake, send a DM or change consent just to reproduce a problem.
Ask your Hermes agent to report a problem with HeartBeat 2.0; review its draft before approving publication.
Use the [bug report form](https://github.com/electricsheephq/heartbeat2/issues/new?template=bug_report.yml) for plugin bugs.
For unauthorized delivery, cross-profile data exposure or exposed credentials, use a [private security advisory](https://github.com/electricsheephq/heartbeat2/security/advisories/new).

## How it compares
A workflow comparison, not a measured parity claim.

| Option | What it is | When to pick it instead |
|---|---|---|
| **HeartBeat 2.0** | Wakes and watchers that you or the agent create. They run in the live DM on its own model, with deterministic watchers, owner-set bounds, structured silence and a no-op governor. | |
| Hermes `/heartbeat` (core) | One recurring instruction for the current session, with core persistence and idle admission. Silence is a bare marker. | You want one periodic nudge and nothing else. |
| Hermes `/loop` | Repeats an instruction in the active interactive session. | You are working at the keyboard, not waiting on something. |
| Hermes cron | Scheduled jobs, each in a fresh session with no conversation history, delivering a report. A `no_agent` job's script can print `{"wakeAgent": false}` to stay silent. HeartBeat 2.0 borrows that idea for command watchers but fires inside the live conversation. | Independent scheduled tasks that don't need the conversation. |
| [hermes-cron](https://github.com/itpartypattaya/hermes-cron) | An operating skill and doctor for core cron. | Complementary: it makes cron easier, it isn't a scheduler. |
| [jev-cron-gate](https://github.com/superlowburn/hermes-jev-cron-gate) | A pre-run gate for core cron: a side model answers yes or no on whether a run is pointless, then the run happens in a fresh cron session. HeartBeat 2.0's gates are deterministic, with no side model. | You already run cron jobs and want to skip pointless ones. |
| [Alan's Way](https://github.com/capthvnsen/alans-way-agents) | An idle check-in for one bound Telegram DM after 2 h of quiet (08:00–22:00), which may take one safe step, bundled with a desktop workspace app and services. It uses the same injection seam. | You want that whole workspace and a single fixed check-in rhythm. |
| OpenClaw heartbeat | A periodic heartbeat inside the main conversation. HeartBeat 2.0 was designed against its documented failure reports; it is not a port, and it makes no claim about OpenClaw's current behaviour. | You run OpenClaw. |

## Development
```bash
python -m pytest -q                                   # unit tests (network denied)
HERMES_HOME=$(mktemp -d) HERMES_DISABLE_LAZY_INSTALLS=1 HEARTBEAT2_REQUIRE_HERMES=1 \
  PYTHONPATH=/path/to/hermes-agent python -m pytest tests/integration -q   # real Hermes loader
python -m bench.run --baseline --gate --out bench-out  # simulation benchmark + gate
```

CI runs the unit tests on Ubuntu and macOS with Python 3.11, 3.13 and 3.14. It also runs the real-loader integration test against Hermes v0.21.6, v0.23.5, v1.0.2, v1.0.7, v1.0.8, v1.1.0 and a pinned main commit. A mutant test applies known-bad changes to a temporary copy of the engine (replayed slots, claim CAS off, flock off, estop off, raw transform, cancel-on-reply off and more), and checks that the benchmark gate fails for each one. That keeps the gate from becoming a tautology.

## Links
[Releases](https://github.com/electricsheephq/heartbeat2/releases) · [Changelog](https://github.com/electricsheephq/heartbeat2/blob/main/CHANGELOG.md) · [Contributing](https://github.com/electricsheephq/heartbeat2/blob/main/CONTRIBUTING.md) · [Security policy](https://github.com/electricsheephq/heartbeat2/blob/main/SECURITY.md) · [License (Apache-2.0)](https://github.com/electricsheephq/heartbeat2/blob/main/LICENSE) · [Report a bug](https://github.com/electricsheephq/heartbeat2/issues/new?template=bug_report.yml)

Credits: claim, refund and coalescing semantics follow Hermes core `/heartbeat`. Fingerprinting follows Hermes' cron monitor, and estop and busy ordering follow the gateway. OpenClaw's public issue reports shaped the benchmark scenarios.

Built for [Hermes Agent](https://github.com/NousResearch/hermes-agent) by Electric Sheep. Apache-2.0.

