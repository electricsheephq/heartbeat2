# HeartBeat 2.0 vision

## What it is for

An agent that only acts when someone writes to it is a tool. HeartBeat 2.0 gives a Hermes agent time of its own between
messages: roles it owns and keeps working on, its own time to look over what it is responsible for, and follow-ups it
promised. Most of that work is silent. The agent speaks when it has something worth saying.

## Principles

- **Guardrails limit messages, spend and timing, never initiative.** Caps, quiet hours, daily cost limits and wake spacing
  decide how often the agent may speak and what it may spend. They don't decide whether it may think, check or prepare.
- **The owner stays in charge.** Every wake belongs to one chat and one owner. The owner can see it (`/pulse status`, the desk),
  pause it, cancel it, or stop all of it with `/pulse off` or "stop checking in". Only the owner raises a limit.
- **Truthful status.** A wake that couldn't run says why, and one that is waiting says what it is waiting for. Status
  reports what HeartBeat knows, and says when it can't know (Hermes doesn't yet tell plugins which messages were sent).
- **Nothing is lost silently.** A wake that can't reach its chat is held or ends with a reason the owner can see. It never
  disappears.
- **Thin plugin, real seams.** HeartBeat uses Hermes's own turns, models and tools, and asks Hermes for missing seams
  upstream instead of working around them.

## Where wakes run

| Surface | Status | Notes |
|---|---|---|
| Messaging DMs (Telegram, Discord, Slack, Signal, WhatsApp and the other gateway platforms) | Supported | The default target. |
| Messaging groups and topics | Supported when `dm_only` is off | Own time needs `/pulse owntime on` in each group. |
| Hermes Desktop app sessions | Supported on Hermes 0.23+ | Runs while the app window is open; a wake waits (held) while it is closed. A silent turn's text still shows in the window until Hermes filters it (upstream NousResearch/hermes-agent#156465). Nothing is pushed to a phone. |
| Hermes TUI sessions | Supported on Hermes 0.23+ | Same rules as Desktop, including optional `notify_via` notices after ten minutes held. |
| Hermes CLI | Refused | The CLI doesn't show plugin turns. |
| API-server sessions | Refused | Hermes drops plugin turns there today (upstream #156466). Planned: run silent, with an optional notify target. |

## Next

- Stabilization first: fixes and reliability for what already ships. The owned bugs #227 (HeartBeat side), #260 and #275
  shipped in v0.5.9; #227 stays open for its Hermes half (upstream NousResearch/hermes-agent#157810). v0.5.10 logs slow
  database writes and lock waits (#310); those logs decide the lock fix. Next: a wake queued behind other turns in
  a busy direct chat is sent once and counts when it runs (#327), and a group is private only on the owner's word
  that nobody else is in it (#330).
- Own time that keeps a thought across turns: the agent carries one chosen unfinished thread into its next own time and
  decides by judgement whether to keep it to itself, save it for the next conversation, or say it now, inside the owner's
  caps. Rest counts as a choice, not an empty run. v0.6.0 shipped the base: own-time spans, a private
  continuity bridge and postcards (#317). What comes on top, such as warm starts and a better rhythm, is #329.
- Owner grants shipped in v0.5.10: the owner turns HeartBeat on for one Telegram group or topic from chat, without the
  agent editing config (#97 part one). Next for #97: the owner sets a chat's time zone the same way.

## Later: waits on a Hermes change

- Run app-session wakes with the window closed, once Hermes can revive a closed local chat for a plugin turn
  (upstream NousResearch/hermes-agent#150831). Reviving a closed window changes what can appear on screen, so the
  design comes first.
- API-server sessions: roles that run silent with an optional notify target, once Hermes runs plugin turns there
  (#221, upstream NousResearch/hermes-agent#156466).
- One cache clock per chat: defer keep-warm to Hermes's own cache warmer once it can be read (#23).
- Per-wake feedback: a reaction marks a wake useful or annoying, once Hermes tells plugins which messages it sent (#60).

## Not goals

- Talking more. Initiative is measured by useful work done between messages, not by message count.
- A second scheduler, approval layer or message transport beside Hermes's own.
