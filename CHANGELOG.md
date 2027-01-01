# Changelog

## Unreleased

- **The agent no longer makes room for reminders that don't come today.** One-time reminders of yours that quiet hours move to the next morning kept messages and turns free the evening before. And in the seconds while a repeating reminder was starting, one of the agent's roles could be left out without need. (#514)
- **"Thursday at 6, leave for the airport" comes at 6.** With the default quiet hours (22:00 to 08:00) it came at 08:00. A one-time reminder you ask for at a clock time you name, in chat or with `/pulse add`, now comes at that time, also in quiet hours, and the confirmation says so: "06:00 is in your quiet hours; it comes anyway." "In 26 hours" still waits until quiet hours end, and so do the agent's own wakes and a reminder for a named time that is over an hour late, for example because Hermes was down. `/pulse quiet for 3h` still holds everything. A reminder you set before the update keeps what its confirmation said; to change it, ask for it again. (#487)
- **New quiet hours tell you what still comes.** The answer to `/pulse quiet 22:00-08:00` and `/pulse quiet default` names your reminders that come during those hours anyway: three by name, and how many more. (#487)
- **A wake that never got its turn is named.** When Hermes refused a one-time reminder five times (over about 20 minutes), the reminder ended and nobody was told. When Hermes took a wake three times and never began its turn, the agent only heard that "a wake" had failed. Now the agent hears which wake it was, what it is about and, for a one-time wake, when it was due, and tells you with your next message. A refused watcher alert is named too. A repeating wake that was refused is not, because it runs again. (#436, #442)
- **Putting a wake off tells the truth and counts right.** If the agent cancelled its one-time wake and then put it off in the same turn, it was told the wake would come back; now it hears that it won't, and for a paused wake that it comes back only once resumed. A repeating wake turned into a one-time one no longer starts with its put-offs used up. (#430)
- **A fault in own time no longer stops your reminders.** Two app chats that Hermes treated as one conversation can become separate again. If own time had been on in both and you turned it on again in the one that split off, every scheduler round ended early, and no reminder in the profile came. We know of no real case. Such a chat now gets its own schedule, and a fault in own time, spans, postcards or keep-warm is logged and leaves reminders alone. (#429)
- **You hear before a chat is full.** A chat holds up to 50 open wakes (`max_active`), and after that every new reminder is refused, yours too. From nine tenths on (45 of 50), setting one now also says how many places are taken, to you after `/pulse add` and to the agent when it sets one, so it can combine or cancel some of its own. What you set or asked for it is told to leave alone. The same goes for the limit of the whole profile. The limits stay as they are. (#469)
- **Your reminders can follow you to another time zone.** When you confirm in another plugin that you are somewhere else, it can call `registry.get_entry("pulse").handler.follow_timezone(zone)` once. From then on your "every day at 18:05" comes at 18:05 there, and quiet hours and daily limits go by the same clock. The answer names what moved. One-time reminders keep their moment. The way home is the same call; `/pulse timezone default` takes it back, and `/pulse status` names the zone. The `timezone` setting still wins, and a later change of Hermes' own zone replaces it. The direction of the move decides which day comes next, so each calendar day still gets one after a flight across twelve time zones. (#443)
- **Quiet hours that change free what they no longer hold.** After a change of the time zone or of the `quiet_hours` setting, a held reminder still waited until the old end of quiet hours. (#415)
- **After a move west a repeating reminder doesn't come twice that day.** If its turn was still running at the move, or its message stayed unanswered for six hours, it was scheduled again for the same local time that day.
- **A held message says when it was for.** Messages held by quiet hours, or while you hadn't replied, reach the agent at your next message. Until now without a time, so "take your tablet" from Monday evening could be passed on days later as if it were due now. Each one now carries its day and time and how long ago that was, and the agent is told that it may be out of date.
- **`/pulse quiet for 3h` keeps this chat's own quiet hours.** It deleted them without a word: after `/pulse quiet 08:00-15:00` or `/pulse quiet off`, the hours from your settings (22:00 to 08:00 by default) applied again from then on. Now your own hours, or none, apply again when the time is over, and the reply says until when it is quiet. If you used it before, check with `/pulse status`.
- **"Later" keeps a reminder yours.** If you wrote "tomorrow at 2" while a one-time reminder you had asked for in chat was just being delivered, the agent moved it, but from then on it counted as the agent's own: after two unanswered messages it could stay silent or be skipped, and nobody said so. It now stays yours if your message reached that turn and the agent says you asked. Otherwise it still becomes the agent's, and the agent is now told so. One set with `/pulse add` still can't be changed in that turn; the refusal now says what to do instead. (#480)
- **"Every day at 9", asked for at 8:10, starts today.** HeartBeat left at least 55 minutes between setting, resuming or running a daily reminder and its next time. Set at 8:10 it started tomorrow, and a pause that ended at 8:50, or `/pulse run` at 8:30, dropped the 9:00 one of that day without a word. The 55 minutes now lie between two of its own times. This helps reminders asked for in chat from 0.8.0 on; have an older one cancelled and set up again. (#481, #498)
- **A reminder comes at the time HeartBeat just named.** After silent runs, times are left out ahead of time. If you then resumed the reminder, answered `/pulse keep` or gave it another time, the reply named the next time, but it could still be one of those left out, and nothing came. (#497)
- **A reminder that had to wait says what time it was for.** When quiet hours, a busy chat or another reminder held one of yours for more than 15 minutes, the agent heard only that it had been held, not since when. "Leave for the airport" for 6:00 could then arrive at 8:00 as if it were on time. The agent now gets the time it was due and how late it is, except after it put the reminder off itself. (#488)
- **"Stop all reminders" says what it does.** When the agent turned HeartBeat off for a chat, neither you nor the agent heard that this covers only that chat, that a one-time reminder due meanwhile is lost, or that only `/pulse on` turns it on again. The answer now says so, and that repeating reminders stay set and go on afterwards; `/pulse off` says it too. Asking for a reminder while it is off now names the way back. (#485)
- **`/pulse add` takes weekdays.** `/pulse add every Monday at 18:00 Put the bins out` works, and so do `every second Friday at 9am`, `every Mon, Wed and Fri at 07:30`, `every weekday at 09:00` (Monday to Friday), `every day at 09:00` and `every second day at 09:00`. The first one comes on the next such day; the answer names its date. With several days, `/pulse list` shows them. `6:30 p.m.` is understood, and a second time ("at 9:00 and 21:00") is refused with a hint instead of ending up in the reminder's text. Before, the answer was "invalid duration 'Monday'". The same works for `/pulse role`. (#486)
- **"Remind me every morning at 7" comes at 7.** With the default quiet hours (22:00 to 08:00), a repeating reminder you had asked for in chat ran at 7:00 but kept its message until you next wrote. It now comes at the time you named, like one set with `/pulse add`, and the confirmation says so. As there, one that comes more often than every 4 hours, has no time of day or is more than an hour late still holds its message, and so does the agent's own work. (#475)
  - **After the update** a reminder you asked for in chat under 0.8.0 also starts to come at its night times, such as 03:00 or 23:00. `/pulse list` shows what you have.
- **In a fresh install, reminders in messaging chats come from HeartBeat.** "Remind me every morning at 7" went to Hermes' own job tool, whose jobs run apart from the conversation, because our tool's text began with "your own time" and named reminders only much later. It now begins with them. Work that needs no conversation, such as a nightly export, still goes to the job tool. (#477)
- **A wake that Hermes runs right after a crash keeps its answer.** If Hermes crashed while a wake was still in its queue and ran it before HeartBeat's first tick, HeartBeat took the running turn for one the crash had cut off and dropped its answer.
- **An end can be taken away again.** "Until 31 January" for a repeating reminder of yours couldn't be undone; the agent had to set the reminder up anew. Now you can say that it should go on after all, as long as it hasn't ended yet. `/pulse list` and `/pulse why` show when such a reminder ends or how many runs are left, and an end you name is no longer mistaken for the automatic one of older versions. (#514)
- **The notice about an unanswered wake misses fewer.** A repeating wake whose run answered a message of yours starts a new streak, so the next run without an answer is named again. And when the list of 30 waiting notices is full, the newest unanswered wake no longer pushes out the ids of others. (#507)
- Known limits:
  - After a move, a cron wake due within about a day of a clock change in the new zone comes at its old time first and can come again at the new one that day; `every … at` wakes don't.
  - After a long flight west, almost two days can lie between two daily reminders: each calendar day gets one. With several times a day, one can repeat or be left out on the travel day, and after a very long flight east a daily one can come twice on the day you land.
  - The limits listed for 0.8.0 still apply, except those about changed quiet hours (#415) and a repeating reminder asked for in chat at a time in quiet hours (#475).

## 0.8.1 — 2027-01-01

**Your repeating reminders come on full days too.** 0.8.0 could skip them when the agent's own work had used up the day's turns or messages. No daily limit changes, no new Hermes hook and no change to the database. Going back to 0.8.0 needs no extra step, but brings that fault back.

- **Your repeating reminders keep their place on a full day.** The agent's own work (roles, recurring wakes, follow-ups, reports) could use up the day's turns or messages before your "every day at 18:00" came, and it was skipped. In 0.8.0 this happened more often, because the agent's follow-ups wait instead of being dropped. Now the agent's own work leaves your repeating reminders the turns and messages they are expected to need that day. The limits stay as they are (24 turns and 6 messages by default). (#427)
  - With the default limits, up to four messages a day of your reminders are safe from the agent's own work. Your one-time reminders that come before the last repeating one count too. A reminder that said nothing in its last five runs has one message kept, not one for each run.
  - If the repeating ones alone need nearly all, the agent still has a third of the messages and a quarter of the turns, and its follow-ups that can speak a quarter of the turns more (with fewer than four turns a day they share one quarter). On a day with many one-time reminders of yours it may get no message of its own.
  - Your one-time reminders and the alerts of watchers you asked for still count toward the limits, so on a full day one of those can take the place of a repeating reminder. That one is then skipped, or runs without a message if you asked for it in chat, and the agent tells you at your next message.
  - `/pulse why`, and the desk, say when work was left out for this.
- **What you asked for is told first.** When messages were held, the agent hears at your next message what it couldn't tell you, five results at a time and the oldest first. A reminder of yours could wait behind the results of the agent's roles. Now the results of your reminders and of watchers you asked for come first.
- **Less writing while wakes wait.** A wake that waits for room is no longer written to the database at every check.
- Two notes on 0.8.0:
  - The change to "every 8h at 22:00" (#492) also holds for the agent's roles: one set to `every 4h at 22:00` now runs round the clock, six times a day instead of two. Check the rhythm of your agent's roles in `/pulse desk`.
  - A conversation that was already open at the update keeps the old description of the tool until you start a new one with `/new`. Until then a repeating reminder asked for there can still get an end after 7 days.

## 0.8.0 — 2026-12-31

**Your reminders stay yours.** One you set or ask for runs until you stop it, comes at the times it was set for, survives `/new`, and if one can't come, you are told.

**What you may notice after the update:** repeating reminders come more often than before where they used to be skipped, some of them at night, and each message counts toward the 6 a day (`max_messages_per_day`). `/pulse list` shows what you have. One that went without a reply under an older version may sit on another day than you set (`every 2d`, `every 7d`): check it in the list. No new Hermes hook and no change to the database, so if you are on 0.7.1, automatic updates bring this version.

- **A recurring reminder you set runs until you stop it.** One set with `/pulse add every ...` used to end after 14 days (`max_lifetime_days`), and nobody was told. Now it has no end date, and the confirmation says "Runs until you stop it." Every 30 days the reminder itself ends with one line asking whether you still want it. No answer means it goes on; a clear no ends it. An end you choose still counts, and asking your agent for one no longer makes the reminder count as the agent's. An end further away than 14 days that you chose under an older version was cut to 14 days there and is gone now, so set it again. If you changed `max_lifetime_days` after setting a reminder, that reminder keeps the end it got then, and `/pulse` doesn't show it: cancel it and set it again. The agent's own recurring wakes, watchers and one-time reminders keep their limits. **If you go back to an older version:** it gives such a reminder a 14-day limit again, counted from the day you set it, so one older than that ends without a word. (#452)
- **No reply is not a no.** A recurring reminder you set with `/pulse add` used to pause after three messages without a reply, or later because too few of its messages counted as useful. Now it goes on. After three without a reply, the next one adds that it keeps reminding you until you say stop, at most once in 30 days. Still in force: the daily and spending limits, the pause after errors, after six runs in a row in which there was nothing to do, and after six in a row that were already settled for a reminder that comes more often than every four hours. The agent's own wakes pause as before. A reminder the agent changed by itself counts as the agent's: after two messages without a reply, the next ones are held until you write. (#427)
- **"Remind me every day at 9" in chat now lasts.** A recurring reminder you asked your agent for counted as the agent's own: it ended after 7 days, 14 at most, and went quiet after two messages without a reply. Now it runs until you stop it, like one set with `/pulse add`, and the agent tells you so when it sets it. This needs a fixed rhythm or time, and the agent has to say that you asked, which only counts in a turn you started. `/pulse list` shows when you asked, and the id of that message where Hermes gives one. Asking for a new text ("make it two tablets") no longer makes a reminder the agent's. If its time is in quiet hours, or the day's messages are used up, its message waits for you, as before. What the agent sets up on its own keeps its limits, and what a reminder asked for in chat costs still counts as the agent's spending. Reminders asked for under an older version keep their end; ask again to renew them. If you go back to an older version, it gives such reminders an end again, and one older than 14 days ends there at once. This works in messaging chats. In the Desktop app and the TUI, Hermes doesn't tell HeartBeat which turns you typed, so use `/pulse add` there. (#467)
- **You hear when a recurring reminder of yours is paused or a daily limit skips it.** This is for reminders you set with `/pulse add` or asked for in chat. If an older version paused one because nobody replied, the agent asks with your next message whether to keep it going; before, it only got a line listing commands. When a daily limit skips one, the agent tells you with your next message, once a day for each reminder; before, only `/pulse` showed it. The limits stay as they are, and no extra message is sent. (#427)
- **A reminder you resume stays on.** After a pause because nobody replied, `/pulse resume`, `/pulse slow` or a yes to the agent brought a wake back for one run only: the count of unanswered messages stayed at its limit, so it paused again before you could reply. Your word now counts as the reply to all its earlier messages, and the count starts again. `/pulse keep` already restarted the count, but messages sent shortly before could still count and pause the wake again. A wake the agent resumes on its own keeps its count. (#450)
- **The agent's own one-time wake is postponed by a limit, not dropped.** A follow-up the agent promised by itself used to end as failed, and nobody was told, when a limit held it. Now:
  - While you haven't answered its last messages, or at the daily message limit, it does its work silently, and you hear the result after your next message.
  - At the daily turn or spend limit it waits for the next day. In a chat asleep after `sleep_after_days` it waits for your next message.
  - If it expires while it waits, or its silent turn is cut off, you are told once (a Stop in the app says nothing). The turn isn't run again.
  - In messaging chats you are also told once when an error (other than a model provider failure, which Hermes reports itself) or a restart cuts off its turn while it could speak. Before, only `/new` was named. A turn that was interrupted without a reason, or whose end nobody reported, is named too, also for your own reminders. If you stopped the turn yourself, nothing is said, as for your own reminders. After five such lines the rest are only counted.
  - While it can't speak, your own wakes and the alerts you asked for go first. One that can speak leaves your recurring reminders most of the turns they still need that day. No daily limit changes, but such a wake now uses a turn where it used none; `/pulse status` shows how many were silent today. The README has the exact shares.
  - A one-time reminder of yours that the agent edited on its own is postponed the same way. Built-in check-ins are still dropped at these limits.
- **Other plugins can ask what became of a wake.** `registry.get_entry("pulse").handler.wake_status([ids])` answers for any chat of the profile with each wake's status, due time, the reason it is held or ended, and whether its turn is running. An active wake has the reason `session_paused` while its chat is paused and `paused_all` during Hermes' emergency stop, a one-time wake that is paused while it waits keeps its due time, and one whose queued turn no longer counted says `stale_turn`. `done` with the reason `message_held` means you haven't been told the result yet, and with `unreported` that its last turn gave no answer. It only reads. An id nobody has is `None`, one that belongs to the profile's other host is left out, and it raises when it can't tell.
- **A reminder asked for during quiet hours comes on time.** "Remind me in 20 minutes" at 23:00 used to wait until quiet hours ended at 08:00. A one-time reminder you ask for during quiet hours, due before those same quiet hours end, now comes at its time, and the receipt no longer says it is held. One asked for in the afternoon for 23:00 still waits, and so do the agent's own wakes and watchers. `/pulse quiet for 3h` still holds a one-time reminder until it ends. (#418)
- **A daily reminder at a time in quiet hours comes.** With the default quiet hours (22:00 to 08:00), `/pulse add every 1d at 07:00 Take the tablet` never came: every run was skipped, and nobody was told. A recurring reminder you set with `/pulse add` and a time of day now comes at that time, also in quiet hours, and the confirmation says so: "07:00 is in your quiet hours; it comes anyway." (#475)
  - **After the update** such a reminder starts to come, also the night times of one like `every 8h at 07:00`. `/pulse list` shows what you have.
  - Without a time of day (`every 1d`) the time varies, and a run that falls in quiet hours is still skipped. Add a time to be sure.
  - One that comes more often than every 4 hours still pauses during quiet hours. During `/pulse quiet for 3h` no reminder comes; a recurring one skips that run.
  - If the reminder is more than an hour late, because HeartBeat was down or the chat was busy, quiet hours still skip that run.
  - A message at night counts toward the day's message limit like any other.
  - Recurring reminders that the agent set, also at your request, still hold their messages in quiet hours.
- **A reminder that used up its turn's model calls counts as delivered.** If the agent had already answered, Hermes still sent the reply, but HeartBeat recorded the wake as failed.
- **The agent can't move your repeating reminder with `next_check`.** This part of its answer in a reminder's own turn could move your daily reminder days or weeks out, and you weren't told. For a repeating reminder you set or asked for, `next_check` is now ignored, and the agent hears why. To skip the next one of a daily reminder, send `/pulse pause <id> for 1d` or ask the agent in the chat. (#473)
- **A repeating reminder that was cut off is named.** If a restart, an error (other than a model provider failure, which Hermes reports itself) or a new conversation cut off its turn, that day's reminder was gone without a word; only a message of yours that did so was named. Now, in messaging chats, the agent hears at your next message which one it was and tells you. After `/new` that works only if Hermes reports the new conversation before the end of the turn, as it normally does. If you stopped the turn yourself, nothing is said. (#489)
- **A daily reminder doesn't skip a day because the agent was silent before.** "Remind me every day at 9", asked for in chat, dropped one day after three runs in a row in which the agent had nothing to say, and nobody was told. Such runs can still make a reminder that comes several times a day come less often, but never less than once a day. After six in a row it still pauses and the agent asks you. This holds for reminders you ask for from this version on: have an older one cancelled and set up again. (#494)
- **"Make it every day at six" is every day.** If you had asked for a reminder every few days or every week and then, in chat, wanted it at fixed times of day or on weekdays, it could go on coming only every few days or once a week, and nobody was told. The old interval is now dropped. A reminder changed that way before the update keeps the old interval: have it cancelled and set up again. (#496)
- **"Every 8h at 22:00" comes three times a day.** It came at 22:00 and 06:00, but never at 14:00, and nobody was told: between midnight and its time of day, a reminder that comes every few hours only waited for that time. `every 6h at 20:00` came twice a day instead of four times. Now it goes on through the next day. `every 8h at 07:00` always was complete. **After the update** such a reminder comes more often than you may be used to, also at night unless it comes more often than every four hours (`every 8h at 22:00` at 06:00), and each time counts toward the 6 wake messages a day (`max_messages_per_day`): with `every 4h` and another reminder in the same chat, later ones that day are skipped, and the agent tells you at your next message. (#492)
- **A repeating reminder keeps its days and times when you don't reply.** HeartBeat planned the next time again six hours after a message you hadn't answered. An evening reminder every two days or every week then came every day until it was paused, and `every 1d` without a time slid six hours later each time. The next time now stands (without a time of day it still varies a little).
  - Whole days count from the day the reminder was due. A turn that comes or ends after midnight, a pause, `/pulse keep` or `/pulse resume` no longer moves it to another day.
  - The same goes for the agent's own wakes: a next check it chose stands when you don't reply. If you or the agent give a wake a new schedule, it starts from that day, as before.
- **A repeating reminder no longer ends because one day was already done.** If you wrote "already took my tablet" before the reminder came, the agent could answer `done`, and that ended the reminder for good without a word. A reminder that ended this way before has to be set again.
  - One you set with `/pulse add` now ends only when you say so (`/pulse stop`, or ask the agent). `done` means done for this time.
  - If it comes more often than every 4 hours ("every 30 minutes until I've called") and was already done six times in a row, it pauses and you are asked whether to keep it. Until then no time is skipped.
  - One the agent set on its own still ends with `done`, but its wake text now says what that means and what to answer when only this time is settled.
- **A voice note or a photo no longer makes a reminder disappear.** With Hermes' default settings such a message stops the turn that is running. If that was a reminder's turn, the reminder was gone without a word. Now a one-time reminder comes back about ten minutes later if it hadn't begun, and otherwise the agent is told that it was cut off. `/stop` still ends it silently.
- **"At 14:00 send the report" can't send it four times.** If the agent did the work of a one-time reminder but ended its turn without an answer, the reminder came back every ten minutes, up to three times, for the same work. Now it comes back once: the agent looks at what was done, does it only if it certainly wasn't, and tells you. If no tool had run, it comes back as before.
- **`/pulse quiet off` frees everything quiet hours held.** If the model provider was down or the chat was paused in the meantime, an alert of your own watcher or a wake of the agent's still waited until the old end of quiet hours.
- **A reminder you ask the agent to move stays yours.** A reminder set with `/pulse add` became the agent's as soon as the agent gave it a new time, even when you had asked for that, so it could be muted or dropped. Now it stays yours when you ask in chat for a new time and the agent says so (`owner_asked`), as reminders asked for in chat already did. The agent is now told to say so when you ask it to move, pause or resume a reminder. A change the agent makes by itself still makes it the agent's. Asking the agent to pause or resume everything keeps what was yours yours, and doesn't make the agent's own wakes yours. Each such claim is logged with the id of the message that began the turn, where Hermes gives one, and of the turn. (#364)
- **Reminders survive `/new`.** Starting a new conversation in a one-to-one messaging chat used to stop every reminder there, and the agent often didn't say so. One-time and recurring reminders now move to the new conversation, also when Hermes resets the chat by itself. The new conversation says once how many moved, how to see them (`/pulse list`) and how to stop them (`/pulse off`). A moved reminder shows the agent its title and the date it was set. One that was queued in Hermes at that moment is sent again in the new conversation, because no supported Hermes version (0.21.6 to 1.1.0) carries it over. If `/new` cuts off a one-time reminder you asked for before the model answered, it comes back after 10 minutes, or when quiet hours end; if it may have done its work already, the agent is told instead. Watchers still stop, and groups and app chats behave as before. (#417)
- Known limits:
  - If you write just as a report-back turn starts, you can hear a held result twice.
  - Many of the agent's one-time wakes that can speak can still delay a reminder of yours, or an alert you asked for. If your recurring reminders alone need more than three quarters of the day's turns, they can lose up to a quarter to those wakes.
  - The limits listed for 0.7.1 and 0.7.0 still apply, except the one about `/new` (#417) and the pause of your own repeating reminders after three messages without a reply (#427).
- Going back to 0.7.1 needs no database step, but the old rules apply again from its first tick: repeating reminders at a time in quiet hours are skipped, `done` can end a repeating reminder, no reply can pause one, and reminders without an end get one (see the entries above). It also drops the agent's waiting one-time wakes, as before, and loses the result of a silent turn that had answered but not ended.

## 0.7.1 — 2026-12-26

**Automatic updates stop at this version until you run `hermes plugins update heartbeat2` once** (answer `y` if it asks). HeartBeat now uses one more Hermes hook, `pre_tool_call`, and Hermes doesn't apply such an update by itself. Later releases wait too until you have done it.

- **A job change in a wake no longer holds the chat on Hermes 1.1.0.** There, Hermes asks you on a card before the agent changes a scheduled job. In a wake nobody may be there to tap it, and the chat waited until the card timed out, five minutes by default. In turns HeartBeat started, creating, changing or resuming a job is now refused at once, and the agent asks you in its reply instead. In your own turns the card appears as before. Older Hermes versions have no such card, and nothing changes there. (#433, PR #434)
- **A wake whose turn ends without an answer is no longer lost silently.** If the agent never got to call `respond`, for example because another plugin blocked the `pulse` tool, nothing was sent and only one-time reminders the owner asked for were tried again. Now, in messaging chats, the agent is told at the owner's next message about its own one-time wakes, every repeating wake (whoever set it), the owner's `when silent` wakes, and watchers the owner set or asked for: which wake, when it ran, and that its work may be done already. A one-time wake isn't run again; a repeating one is named once until one of its runs is answered. Roles, own time, built-in check-ins, and the agent's own watchers and `when silent` wakes aren't named.
- **A watcher's pattern check ends by itself.** Patterns are matched in a separate process that HeartBeat stops after 5 seconds. If the gateway was killed in those seconds, the process could run on for hours and keep a CPU core busy. It now ends itself after a few seconds. (On Windows only the gateway's own limit applies.)
- **A desktop service without chats of its own no longer writes to the shared database all the time.** The app's background service runs a scheduler of its own beside the gateway's. Even with no app chat it took the database lock about ten times every five seconds. Where the system gives that service little processor time (on macOS, one that launchd runs as a background process), a busy machine could stop it in the middle of a write, and the gateway waited for seconds. Now it writes one sign of life a minute until the profile has an app chat. With app chats it works as before, so there the service still needs a normal priority. The log lines about slow writes, write waits, wall gaps and deferred ticks now end with whose chats the work was for and the process: `(gateway pid=…)` or `(app pid=…)`. (#447)
- Known limits:
  - The agent also asks in the chat for a few job changes that Hermes would allow without a card, such as a plain new reminder job or a new name. On Desktop and the TUI this also applies while you are steering a running wake.
  - A reminder that couldn't be answered isn't on time: the agent hears of it at your next message, and whether it passes it on is up to the model.
  - With `max_fires` above 1, only the first unanswered run in a row is named, not that the last one was the last.
  - The limits listed for 0.7.0 still apply.
- Rolling back to 0.7.0 needs no database step.

## 0.7.0 — 2026-12-25

- **A reminder can wait for a better moment.** When a wake lands in a live conversation, the agent now first decides whether it has to be said at this moment. If not, it can put a one-time wake off with `respond` (`notify=false`, `next_check`): the same wake comes back 5 minutes to 24 hours later, up to six times, and still counts as the owner's. If quiet hours would hold it longer, or it can't be put off any more, the agent is told so and can still say it in the same turn. Ending an owner's reminder without a word is pointed out too. (#408)
- **A reminder moved at the last moment isn't lost.** When the agent gave a one-time wake a new time from that wake's own turn, or while it was queued behind another message, the tool said armed but the wake ended with the turn. Now it comes at the new time, and a queued one isn't also sent at the old time. (#408)
- **A reminder whose turn ends without an answer comes back.** If the agent never got to call `respond`, for example because another plugin blocked the `pulse` tool, a one-time wake used to end silently as done. In messaging chats, one the owner asked for now comes back after 10 minutes, up to three times, with a note to check what is already done, and then leaves the agent a notice. (#408)
- **A reminder cut off by a gateway restart or an error isn't lost silently.** In messaging chats, a one-time wake the owner asked for comes back after 10 minutes, up to three times, if a restart or an error cut its turn off before the model answered. Provider failures (quota, sign-in, outage) keep their own handling: one try, then a notice once the provider is back. If the turn may have begun its work, or its model provider runs its own tools (the Codex app server, ACP agents), it isn't run again, because the work could happen twice; the agent gets a notice at the owner's next message, unless the turn had already chosen to end without a message. One gap is left: an ordinary stop during a Codex app server turn still ends the wake without a notice. (#408)
- **An earlier `next_check` on an `every` wake says it is ignored.** Before, the tool answered ok and nothing changed. (#407)
- **`/pulse` works while the agent is busy.** On Hermes 1.0.2 and later, a `/pulse` command sent during a turn runs at once and doesn't interrupt it; `cancel`, `pause` or `off` silences a wake that is running. Before, `/pulse cancel` or `/pulse off` could be dropped or read by the model as text, and the wake still ran.
- **A repeating reminder no longer goes silent because its words are the same.** HeartBeat doesn't send a reply whose summary equals one of the last 24 hours. That also stopped the owner's own repeating reminders, such as a tablet in the morning and in the evening, and nobody was told. The words of a repeating reminder set with `/pulse add every …` no longer matter. The daily limits still apply, and so does the pause after three messages without a reply. On other repeating wakes and watchers, the agent is told in the same turn that the reply won't be sent, and can word it differently. (#425)
- **The scheduler no longer blocks a busy gateway for seconds.** Its regular housekeeping held the database lock for the whole round, which could take many seconds with many chats and other busy threads, while model calls and message hooks waited. Now each chat and each wake is handled in its own short write, and finished wakes are no longer read on every tick. Thanks to @sakbark for the report, the measurements and the patch this builds on. The reply window (`engagement_window_hours`) now has a maximum of 8760 hours (one year); a larger value counts as invalid and the default of 6 applies. (#424)
- **A stuck scheduler stays visible after it was replaced, on Desktop and the TUI.** The replacement couldn't get the lock but still recorded each pass as a finished tick, so the stall check saw a healthy scheduler while no wake ran. Now only the scheduler that holds the lock records its ticks. (#388, PR #406)
- **Stopping a watcher's command on macOS no longer hides its real error.** Ending a process group that is just exiting can fail there with a permission error, which replaced the original one. Thanks to @yuga-hashimoto. (#370, PR #371)
- **The README's first reminder takes one minute.** "Try it" gives one command for the consent key, starts a new conversation and asks for a reminder in one minute. (PR #412)
- Known limits:
  - A database locked for more than five seconds, or a clock changed by hours, while a reminder's turn starts or ends can still make a reminder late, repeat it or lose it (#414).
  - `/new` still stops the reminders of a chat; `/pulse resume orphaned` brings back what can still come (#417).
  - Your own repeating reminders still count toward the daily message limit, and pause after three without a reply (#427).
  - Quiet hours changed in the settings don't free a reminder that is already held; `/pulse quiet` does (#415).
  - If two gateway processes serve one profile and the one that runs the scheduler hangs, the other no longer reports it (since 0.6.9).
  - The limits listed for 0.6.9 still apply, except #388.
- CI now also loads the plugin and runs the gateway E2E suite against Hermes v1.1.0. (PR #431)
- Rolling back to 0.6.9 needs no database step. A reminder that is waiting for a better moment, or that 0.7.0 has already set to come back, still comes once. The exception is a reminder limited to one run (`max_fires` 1) that has already run and is set to come again: 0.6.9 and 0.6.8 end it without a word, so set such a one again after you go back. Stop the gateway normally first: if it crashes during a reminder's turn and 0.6.9 starts next, that reminder ends as failed without a notice, as it always did on 0.6.9.

## 0.6.9 — 2026-12-24

- **Only the process that runs the scheduler reports or restarts a stall.** A process that no longer serves the profile, or that waits for another process's scheduler lock, looked stalled after 3 minutes. It could restart its idle scheduler and tell the owner about a stall that wasn't there. Now it does neither; a scheduler stuck in its own process still shows as stalled. The restart also runs after the hook's database transaction instead of inside it, and two turns at once can't both restart. (PR #402)
- **A silent wake stays silent when a planned stop interrupts its model call on Hermes 0.21.** Hermes writes a failed-turn notice after the wake's prompt and then resumes the chat. HeartBeat didn't recognise the resumed turn as the wake's, so its reply was shown and the extra model call went uncounted. It now does, if the stored prompt is exactly the one it sent; for that it keeps a SHA-256 of each gateway wake's prompt, not the text. Hermes 0.23.1 and later don't replay the turn. (PR #398)
- Known limits:
  - On Hermes 0.21, the resumed reply still shows when the wake was stopped after a tool call (#399), stopped twice (#400), or stopped while its reply was streaming (#401), and in shared threads, forum topics and groups (#403).
  - On Desktop and the TUI, a replacement scheduler can hide that its predecessor is stuck (#388).
  - The limits listed for 0.6.8 under #383, #390, #391, #392 and #395 still apply.
- CI now also loads the plugin and runs the gateway E2E suite against Hermes v1.0.8. (PR #404)
- Rolling back to 0.6.8 needs no database step.

## 0.6.8 — 2026-12-23

- **Bot messages are recognised in more places.** A bot's message is recorded as a bot's whatever its text says, under both message ids Hermes gives (plain, and hashed as redacted ORIGIN headers use). A bot's message that reaches a busy chat skips the dispatch hook; on Hermes 0.23.2 and later its `from_bot` ORIGIN header now marks it. A bot's steer folded into a running wake no longer counts as the owner replying or as owner activity. (PR #389)
- **More turns Hermes starts itself are agent turns on Desktop and the TUI.** A `/loop` wakeup and the poller's single process notices (a process exit, a watch match, a process heartbeat, and the watch-disabled and overflow messages) arrive there with no display kind. They are now recognised by their fixed Hermes text, as goal continuations are. (PR #393)
- **Agent turns create under wake-turn limits.** A turn Hermes starts itself, with its delegates and across compression, creates at most 2 non-role wakes, and a role it creates is capped at the default daily budget. (PR #394)
- **Stall recovery restarts once per stall and tells the owner once.** Each process restarts a stalled scheduler at most once every 10 minutes, in any non-wake turn, and retries a restart that never ticks. The owner hears of a stall once: a full notice queue can't push it out, a compacted chat keeps it, and the scheduler's own "Some wakes were late" note is folded into it for the hour after. (PR #387)
- **A compressed delegate of an agent turn stays an agent turn.** With `compression.in_place` off, a delegate of a goal, heartbeat or notification turn passed the owner-only gates and the creation limit once it compressed, because Hermes's tip lookup skips a delegate's own compression continuations. HeartBeat now follows Hermes's verified compression lineage back to the delegate. (PR #396)
- Known limits:
  - A bot message queued while the chat is busy still gets owner credit (#391). A forged `from_bot` header can deny an owner steer its credit (#390).
  - An owner message that starts with a Hermes `/loop` or process-notice header is treated as an agent turn for that one message.
  - Hidden Desktop sends stay agent turns (#383). Attachment-wrapped `/loop` ticks, slash-command loops and Kanban batches need a Hermes signal (#392).
  - On Hermes 0.23.x with `compression.in_place` off, a finished sub-delegate that is continued after its parent delegate compressed can take over the parent's agent record, so the parent then passes as the owner. Hermes 1.0.2 fixed the cause (#395).
  - A process that no longer serves the profile can still report a stall (#388).
  - On Hermes 0.21, a silent wake that a planned stop interrupts can show its reply when Hermes resumes the chat (#345, #399, #400, #401). Hermes 0.23.1 and later don't replay the turn.
- Rolling back to 0.6.7 needs no database step.

## 0.6.7 — 2026-12-22

- **Turns Hermes starts itself no longer count as the owner's.** HeartBeat now treats these as agent turns wherever it decides what the owner asked for: a standing-goal continuation, a goal blocker check, a kanban goal-loop prompt, a Hermes heartbeat, an internal notification, and any delegate one of them starts.
  - Three more Hermes goal prompts are recognised: the paused-goal blocker check and both kanban goal-loop templates. (PR #372)
  - Such a turn never counts as the owner asking for a wake, even when an owner message waiting in the queue marked the chat. `owner_asked` arming in it is refused with `owner_asked_ignored: not_owner_turn`. The owner's own turn still counts. (PR #374)
  - Owner-only actions refuse it, as they already refused a wake turn. That covers:
    - editing, pausing or cancelling a wake the owner created;
    - resuming a wake the governor or `/pulse pause` paused;
    - setting babysit, or clearing or resuming a babysit wake;
    - raising a role's budget (it is clamped).
    A delegate keeps this for its whole run, including after its own compression or after the parent is interrupted. Wake turns also can no longer clear babysit with `babysit: false`. (PR #377)
  - It leaves the owner's held reports and notices for the owner's own turn instead of taking them and marking them reported. While an owner message is pending for the chat, a stalled scheduler is still restarted in it and the owner hears of the stall in their own turn; otherwise an alive but stalled scheduler waits for the owner's next message, as before (a stopped scheduler thread is always restarted). (PR #381)
- **A known bot's message never counts as the owner's.** Once the gateway has marked a message as from a bot, its turn gets no owner evidence. That holds whether the bot is identified by the message's own id or, for a row without one, by the ids in its ORIGIN header, and even when an owner message waiting in the queue marked the chat. A bot's turn also leaves held reports for the owner. A pending owner stamp counts only within its one-hour window. (PR #380)
- Known limits:
  - An owner who types a message starting with one of Hermes's reserved goal or heartbeat headers loses owner status for that one message; typing the request normally works.
  - Hidden Desktop and TUI sends the owner starts are also treated as agent turns for now (#383).
  - Some bot messages are never marked (#384).
  - Stall recovery is still keyed per chat (#385).
- CI now also loads the plugin and runs the gateway E2E suite against Hermes v1.0.7. (PR #369)
- Rolling back to 0.6.6 needs no database step.

## 0.6.6 — 2026-12-18

- **A wake that lands mid-conversation triages instead of taking the thread over.** When the owner wrote in the last 30 minutes, after the wake was armed and after the chat's last wake turn, the wake's contract changes:
  - A reminder for the owner, or something they asked to be told, goes in one line in the flow of the conversation, and the agent carries on.
  - Work the owner asked for at this time: the agent parks the thread in one line, does the work, then returns to the thread.
  - Other work: the agent does it now only if it is urgent; otherwise it says in one line what came up and asks whether to do it after the current task, now, or hand it to a subagent.
  - Roles, own time and the agent's own watchers don't take the thread over: they work quietly unless the owner must hear it now, then say it in one line.
  - Outside a live conversation, and for held messages, report-back turns and other built-in wakes, the contract is unchanged.
- HeartBeat counts, per local day for 14 days, how many accepted wake turns landed in a live conversation out of all wake turns (pulse.db meta `wake_live_thread_counts`; counts only, no content).
- In a prompt-level check (one model, real wake text, no live install), 0 of 5 live-conversation scenarios were mis-sorted. A live round follows the install.
- Rolling back to 0.6.5 needs no database step; the counts key is simply ignored.

  (PR #358)
- **A process that never served the profile can no longer end a chat's conversation.** A script that loads the plugins and fires their hooks, or a one-shot CLI started from a chat's terminal, inherits the chat's session variables. HeartBeat used to treat such a hook call like `/new`: it orphaned the chat's one-shots, crons and command watchers and rebound its roles. Now a process with no gateway that has never served the profile ignores `pre_llm_call` for a messaging chat, and doesn't start the poller. A serving gateway still treats a new session in the chat as `/new`. (PR #360)
- **Wakes orphaned at a false session boundary can be brought back.**
  - The owner: `/pulse resume <id>` or `/pulse resume orphaned`, from the same chat, for wakes orphaned by a session switch or reset in the last 7 days. They come back active, including ones that were paused before the boundary. Two exceptions come back as proposals that need `/pulse ok` before they run: a former proposal, and an agent-created wake orphaned before 0.6.6, since its earlier status wasn't recorded.
  - The agent: only when the wake was active and is still armed in the chat's live conversation.
  - A one-shot that came due while orphaned fires once, marked late, if it is at most 24 h late. Later ones, and turns that had already started, are listed, not fired.
  - Wakes orphaned before 0.6.6 have no recorded orphan time or status: their 7-day window counts from the row's last update, and only the owner can resume them. (PR #361)
- Rolling back to 0.6.5: orphaned wakes stay orphaned; the `orphaned_from:` meta records are ignored.

## 0.6.5 — 2026-12-17

- **A role can wake only when there is work.** A JSON command watcher (`fire_on: json`) can set `handoff_to` to a role in the same chat, and so can a `kanban_completed`, `kanban_blocked`, `kanban_worker_exited`, `reaction` or `message_edited` watcher. That watcher is then a gate:
  - When it fires it runs no turn of its own and costs nothing. It adds its message to the role's handoff inbox (the role's turn shows the first 240 characters) and makes the role due, within the role's normal limits.
  - A JSON gate's command can list `items` in the `state` it prints (`"state": {"items": [...]}`, up to 200 string ids). Only items that weren't in its last handoff wake the role, and a list with nothing new in it does nothing. The exception is a re-fire after `refire_after` (default 4 hours, 1 to 24 hours). Without `items`, any change in that `state` counts as new. For an event gate, each matching event is new.
  - A role turn that takes in new gate work never counts toward the idle pause or the low-value pause. New gate work also lifts an idle or low-value pause, if the active-wake limits allow, and the role starts its idle count afresh. A pause from `/pulse`, from errors or from ignored messages stays. Re-fires and the role's own timer turns count as before, so a backlog the role can't act on can still pause it.
  - Gate messages reach the role as outside text: the turn is fenced like a watcher turn. A gate hands over only within the conversation it was armed in, and `/new` drops gate work still queued from the old one.
  - Work a paused role couldn't take is offered again: a JSON gate's items while its check still lists them, and up to 10 held events per event gate, with a count of the rest. When a role's inbox is full, unchanged re-fires make room first, so one gate's re-fires can't push out another gate's new work.
  - `until.max_fires` counts handoffs, and a gate that reaches it drops the events it still holds. Adding, changing or removing `handoff_to` needs your word again to keep a watcher's owner-requested standing.
  - `/pulse why <role>` lists its gates, with each gate's last check, items, new items and next re-fire. `/pulse why <gate>` names its role and its last check, and `/pulse status` marks gated roles. A `message_id` filter now also works on `message_edited` watchers.
  - Known limits (#356): an event that overflowed the held list and matches only after the filter is narrowed is not delivered. After a dispatch that failed for good, the role takes waiting gate work at its next ordinary turn rather than on a re-fire. A rare race can leave a gate on the old conversation when its role moves on. A role's handoff inbox holds 10 items, so if more than 10 pieces of new work arrive while the role can't run (daily limit, busy turn), the oldest is dropped and isn't counted; a dropped JSON receipt comes back only on that gate's next re-fire.

  (PR #355; follow-ups #356)
- Rolling back to 0.6.4 needs no database step. Rolling back can lose gate work, so first lift any pause on the session or policy, resume each paused gated role (`/pulse resume <id>`), let each gated role take its waiting gate work, then cancel your gates: 0.6.4 ignores the gate link, so a gate would become an ordinary watcher with turns of its own. This is best effort. Gate work still waiting when you roll back can be lost: work a JSON gate holds until its next check, events a gate still holds when it is cancelled or reaches `until.max_fires`, and anything that arrives during these steps. On 0.6.4, gate work left in a role's inbox shows as a placeholder line, never its text, and is counted as taken. Gate work 0.6.5 already showed in a turn still in progress can show again on 0.6.4. 0.6.4 also ignores a `message_id` filter on `message_edited` watchers, so such a watcher fires on every edit in the chat.

## 0.6.4 — 2026-12-16

- **A reply Hermes will still send is no longer called refused.** Some Hermes builds resend a reply when a dropped relay reconnects. On those, a reply that failed only with `relay transport not connected` now counts as waiting, like flood control: `/pulse why` doesn't show it as `delivered no`, it still counts as unanswered, and it isn't posted to a fallback chat. HeartBeat checks once per start whether the running Hermes does this. On Hermes that doesn't (v1.0.2 gives up after two retries), such a reply still counts as refused and can go to the fallback chat. An abandoned reply, and `relay transport closed`, count as refused as before.

  (#351; PR #353)
- Rolling back to 0.6.3 needs no database step.

## 0.6.3 — 2026-12-15

- **A wake reply that Hermes couldn't deliver can reach you in another chat.** Since 0.6.2 HeartBeat knows when Hermes gave up delivering a wake's reply. Now an admin can name a fallback chat for those replies:
  - Send `/pulse fallback here` in the chat you want: a one-to-one chat on the same messaging platform, a Slack group DM, or a Telegram group or topic where you already used `/pulse allow here`. It needs Hermes v1.0.2 or later and the same admin check as `/pulse allow here`, rechecked before each batch of posts. `/pulse fallback off here` removes it. Nothing changes until one is set.
  - There is one fallback per platform. Setting a new one, yours or another admin's, replaces it and drops what was waiting.
  - The admin who set it gets the full reply only from their own one-to-one wakes, and only if the fallback is itself a one-to-one chat. A refusal in a group or topic where HeartBeat may speak sends a notice with just the chat name and the wake title. Wakes from other people's one-to-one chats never go there. A group or topic fallback only gets notices.
  - HeartBeat posts on that admin's next message in the fallback chat (an ordinary message, not a `/pulse` command), with no model turn. Urgent wakes and wakes the owner asked for wait too; an immediate relay is planned (#348).
  - Waiting posts follow the fallback chat's quiet hours (urgent wakes go through only when `quiet_hours_urgent` is on) and its daily message limit; each reply or notice counts once. Long replies arrive in up to 8 labelled parts, and anything longer is cut.
  - The first time a chat's reply is refused and can't go to a fallback, that chat's `/pulse status` and `/pulse why <id>` each say once how to set one.
  - Held reports whose carrier message was refused take the same path (#340).
  - While a one-to-one fallback is set, pulse.db keeps a plaintext copy of that admin's eligible one-to-one wake replies until HeartBeat has settled their delivery, so a refused one can be posted later (details in SECURITY.md). After 24 hours a waiting reply is posted as a notice only, and the next cleanup deletes the copy. HeartBeat still never reads the message text in Hermes' delivery record.
  - Known limits: a wake from a Telegram private-chat topic or a Slack DM (which Hermes threads by default) sends a notice instead of the full reply; as in 0.6.2, if another turn starts within a minute of the wake, HeartBeat can't tell whether it was refused and nothing is queued; a part interrupted by a gateway stop can be posted again; a Markdown table that Telegram splits can repeat one piece if the next piece fails; with more than 5 waiting for one chat, the oldest drop out and the next post says how many; a reply that started posting finishes that delivery attempt even if quiet hours begin meanwhile.

  (#297, #340; PR #346)
- Rolling back to 0.6.2 needs no database step. 0.6.2 ignores the fallback setting and its queue, so waiting replies are not posted, and reply copies stay in pulse.db until a later version's cleanup removes them.

## 0.6.2 — 2026-12-14

- **A group or topic is private only on the owner's word that nobody else is in it.** No check inside HeartBeat can keep private text out of a group where others write: Hermes drops, buffers or queues some messages before a plugin sees them, and a member who only reads is invisible.
  - In a Telegram group or topic, `/pulse private here` now changes nothing. It explains the risk and names the command for a group where the owner is the only other person: `/pulse private here alone`.
  - Groups and topics marked under 0.6.0 or 0.6.1 are no longer private until the owner sends the new command. `/pulse status` says so.
  - One-to-one chats work as before and accept both forms.
  - As a best-effort extra, HeartBeat turns private mode off in a group or topic when it sees a message from anyone who isn't on Hermes' enabled group admin list, or whose sender it can't check. Messages from other bots don't count. `/pulse status` says why. This is not protection: someone who writes without addressing the bot, or whose message is still in Hermes' buffer, isn't seen.
  - Private groups need Hermes v1.0.2 or later. On older versions, which can join two members' messages into one turn, the command refuses.
  - Known limits: private text already in a chat's history stays there, and saved cards are not withdrawn. If the owner turns private mode on again while another member's message is still queued, that message's turn can bring in a postcard.

  (#330; PR #335)
- **A wake reply the chat refused is no longer called delivered.** About five minutes after a wake's turn, HeartBeat looks the reply up in Hermes' own delivery record. If the chat refused it:
  - `/pulse why` shows `delivered no` with a reason, and `/pulse status` shows one line while it is the chat's latest finished wake;
  - the wake doesn't count as unanswered, and doesn't count as ignored if HeartBeat sees the refusal within the reply window (6 hours by default), so later wakes aren't muted because of it; it still uses its slot of the daily message cap;
  - if Hermes delivers it later after all, within 24 hours, it counts as unanswered again, unless the owner has written since.

  When HeartBeat can't tell (no record, a locked database, a lost connection or rate limit that Hermes retries itself, or another turn within a minute of the wake's end), nothing changes. It never reads the message text. Not covered: a deleted Telegram topic, where Hermes sends the reply to the group's General topic (#338), and sending to another chat instead (step 2 of #297).

  (#297; PR #339)
- **Command watchers work with gh 2.107 again.** Since gh 2.107.0 a successful `gh pr view` also prints a hint on stderr. HeartBeat read it as part of the output, so `fire_on: json` watchers failed and paused. Now only stdout counts when a command succeeds; when it fails, stderr is still added to the output. `fire_on: change` watchers keep matching what they stored before the update, so they don't report a false change; one stored before the update whose command wrote stdout and stderr lines interleaved, or whose stderr wording has changed, can report one change. A command that reports only on stderr (none of the default ones does) shows nothing to its watcher when it succeeds. Resume watchers that paused.

  (#342; PR #343)
- `/pulse why` in the README: a refused reply shows as `no` with its reason.
- Rolling back to 0.6.1 or 0.6.0 needs no database step. Those versions don't know the new group mark, so a group marked with `/pulse private here alone` isn't private there. A group marked under 0.6.0 or 0.6.1 becomes private again on those versions unless the owner sent `/pulse private off here`, `/pulse revoke here` or the new command since. A `fire_on: change` watcher whose command prints to stderr can report one change after the rollback.

## 0.6.1 — 2026-12-13

- **Wakes are no longer lost in a busy one-to-one chat.** Hermes v1.0 can start a wake 20 to 30 minutes after accepting it, when other turns are queued first. HeartBeat sent it again after 10 minutes and gave up after three tries, although every copy ran. In a direct chat it now keeps waiting, for up to an hour, while other turns are running or ended less than 10 minutes ago.
  - If quiet hours begin during that longer wait, the agent's recurring wakes and watchers run silently, and anything else goes back to its normal quiet-hours handling.
  - If Hermes really loses the first copy in a chat that never goes quiet, the next try comes after an hour instead of 10 minutes. Other wakes in that chat wait too.
  - Not fixed yet: busy groups and topics, and queues longer than an hour. A wake whose turn starts within about 10 minutes of sending doesn't notice quiet hours that began in between.

  (#327; PR #332)
- **A wake turn that no longer counts is told to stop.** When a late copy of a wake arrives, or a wake is put back for quiet hours as its turn starts, the agent gets a short note not to act on it, so a task is less likely to run twice. If the owner writes in that turn, the agent is told to answer normally. On the messaging gateway, an owner message that Hermes merges into such a wake before its turn starts still gets no reply (#336).
- Own-time spans:
  - After `/pulse span end`, a turn that was still running can't move the next regular own-time turn earlier.
  - `/pulse span` shows "none" as the next turn once the span's time is up and no span turn is queued in Hermes or running.
  - When the agent opens a span in its own time, the receipt says that ending that turn with `outcome=done` closes the span.
- Postcards: the archive list continues correctly after a withdrawn card, and checking for duplicates no longer reads the whole archive.
- If the database is busy while Hermes compacts a chat, HeartBeat can retry the move to the new session, so a postcard isn't held until a restart.
- `unknown_parameter` errors name the field. The `own_time_playbox` description says that a file watcher also reads a file inside a listed path. HeartBeat uses the new name of Hermes's hook output limit module (v0.23.6 and later).

  (#324; PR #334)
- Docs and the `/pulse private here` reply: mark a chat private only if you are the only other person in it. Messages from other authorized members count as the owner's there, and turning private mode off doesn't remove private text already in the chat's history (#330; PR #331).
- CI restarts a real gateway in the middle of a silent wake, on six Hermes versions (PR #333).
- Rolling back to 0.6.0 needs no database step.

## 0.6.0 — 2026-12-12

- **Own-time spans.** The owner can ask the agent in chat for a stretch of own time; the agent opens it with its `span` action (a length and a number of turns). `/pulse span` shows the open span and `/pulse span end` stops it. Turns are spaced at least the minimum interval and wake spacing apart and pass every normal gate and cap. The regular own-time schedule pauses while a span is open. Every started turn counts toward the limit. A lowered limit applies from the next turn; a turn already handed to Hermes may still run. Own-time turns that end with no change are rest, not idle: they don't count toward the idle pause (#317; PR #318).
- **Private chats and the continuity bridge.** `/pulse private here` and `/pulse private off here` let the owner mark a Telegram group, topic or messaging DM private (Hermes admin-list proof; local app chats can't be marked yet, #319). In a private chat, own-time turns get the agent's one active thread (title, where it stopped, a found/missing pointer check) and its shelf as hidden context, through Hermes's `api_content` sidecar on plain-text turns only. Thread text never appears in wake text, status, desk, `/pulse` outputs, notices or logs (#317; PR #320).
- **Postcards.** In own time in a private chat, the agent can tuck short cards (at most 5 per chat), withdraw them, or import a file of them. On the owner's next plain-text turn in any private chat, up to 3 of the oldest come in as hidden context, used once: a card counts as shown only after that turn completes with a model request after delivery. While one chat's turn holds a card, no other chat gets it; if that turn is interrupted, the card is free again and may come up in another chat. Unshown cards are archived after 7 days, never dropped. Cards and bridge context go in whole or not at all under Hermes's hook-output limit, so Hermes never truncates them or writes them to a spill file; what doesn't fit waits for a later turn (#317; PR #322).
- Known limits: the agent's own tool-call arguments and `list` results carry thread and card text in its transcript; pulse.db is plaintext in full backups; `api_content` leaves the screen in JSON exports; the model may repeat a card; DM private-command ordering uses Telegram's numeric ids only; the playbox exclusion matches path spellings.
- **Hermes v1.0.2** is now tested in CI. Hermes v0.23.6 and later close the task list they add after a compaction with a new line, and HeartBeat didn't recognise it: in chats whose messages carry no id (Signal, for example), an owner message could be counted twice when a compaction happened during a wake turn (PR #326).
- Rolling back to 0.5.10 keeps the database readable and leaves bridge rows untouched; a span turn pending at rollback runs once as ordinary own time.

## 0.5.10 — 2026-12-05

- **Telegram groups and topics can be allowed one at a time.** With `dm_only` on, an owner on Hermes's `group_allow_admin_from` list can send `/pulse allow here` in a group or topic. That turns `dm_only` off for that one chat or topic only.
  - Members of an allowed chat can arm wakes and watchers through the agent. `/pulse` commands there follow Hermes's own slash-command access.
  - `/pulse revoke here` stops the chat: pending work is cancelled, queued turns are fenced, and own time and keep-warm are turned off. A reply that has already started may finish.
  - An edited or redelivered old `allow` cannot undo a newer `revoke`.
  - Known limits:
    - a forwarded `/pulse allow here` from an admin counts as theirs;
    - app chats can't be allowed;
    - after turning `dm_only` on, an older one-time wake (armed before the upgrade) from a per-person group session may wait until the person who armed it writes in that chat again, and is skipped if it comes due first. Allowing the chat repairs the session that sent the allow and the sessions whose chat route HeartBeat had already observed, not another session it first routed after the allow while `dm_only` was still off, or saw only through a reaction; allowing again doesn't repair it (#314).

  (#97; PR #313)
- **Lock diagnostics.** A pulse.db write that holds the lock for more than a second logs its caller and the three Hermes calls that took the most time inside it, summed by call name. A single Hermes call that starts inside a write and runs over a second also logs its own `slow hermes` line. A write that waited more than a second for the database logs its own caller and the wait. That line doesn't name the writer it waited for, and a writer in another program logs nothing. The wait counts only the database lock, not HeartBeat's in-process lock, and a write that never got the lock logs no wait. A regular tick whose first scheduling write meets a busy database is deferred quietly instead of being logged as a failure. A tick that first has to take the poller lock can still log one (#310; PR #311).

## 0.5.9 — 2026-12-05

- In a group chat or topic, a wake that Hermes accepts three times but never starts now waits for the owner's next message in that chat instead of being dropped. HeartBeat sends one notice ("A wake is waiting for your next message in this chat; it runs right after."), and the wake runs right after the owner next writes there. Each wake is held at most once; if it stalls again after the release, it ends as before. DMs and app chats are unchanged (#227; PR #304).
- Arming a watcher that only holds messages is no longer refused or pushed back for quiet hours. Quiet hours still hold its messages until they end (#260; PR #305).
- A `/pulse run` that Hermes accepts but never starts no longer swallows the wake's next scheduled run. The scheduled run gets its own fresh attempts, and the stalled manual run shows as "superseded by tick". Only a run that already spent an acknowledgement is replaced: a run waiting for the owner (the group-chat hold above), for a closed app window or for a retry after a failed injection keeps its place and its retry timing (#275; PR #306).
- CI gives the unit suite 20 minutes instead of 10 (PR #307).
- Docs: VISION Next/Later after the 2026-12-04 roadmap review, the README fallback-notice limit now names Hermes before v0.23.5, and the closed-window wake reference points to upstream #150831 (PR #303).

## 0.5.8 — 2026-12-04

- An agent's tool call counts as owner-asked only inside the turn the owner started. HeartBeat used to keep the record "the owner started this turn" after the turn ended, so if Hermes skipped the start hook of a later turn, a tool call in that later turn could borrow the earlier turn's proof, for example to arm a watcher that skips the unanswered mute. The record now expires when its turn ends. An end hook without a turn id clears nothing, because it can't say which turn ended (#296; PR #301).
- Desktop and TUI chats find their earlier sessions through Hermes's storage interface. Hermes v0.23.5 marks the old session reader as deprecated, and Hermes v0.27.0 removes it. Older Hermes builds keep the old reader, and behaviour is unchanged (#294; PR #300).

## 0.5.7 — 2026-12-04

- A plugin reload inside a running gateway no longer drops that gateway's own wake. Hermes rebuilds a plugin on each reload, and the fresh copy treated the reload like a restart: it handed back the wake the gateway had just delivered, so `pulse respond` answered `not_in_flight` and the wake was tried three times, then marked dead. Now a wake this same process claimed or started is kept, while a real restart still recovers as before. (#262; PR #286.) A reload inside the wake's own turn, between the turn starting and `pulse respond`, no longer costs that turn either: the gateway's per-turn state now lives once per process, so the reloaded plugin finds the turn and accepts its `respond`. On a Hermes that reloads plugins several times a turn, this was the common case (#262; PR #295).
- On Hermes v0.23.5, a wake whose chat moved to a new session id between arming and firing is followed to the new session again. Hermes v0.23.5 removed the old way plugins read a session's compression chain, and HeartBeat's lookup silently came back empty, so such a wake was rejected. That happens with `compression.in_place: false`, after a delegate's own compaction, or when a Desktop/TUI chat gets a new tip. Chats with the default `in_place: true` were not affected (#291; PR #293).
- Tests and CI: the integration suite runs against Hermes v0.23.5's storage interface (PR #292), a group-chat test accepts Hermes 0.23.2's delimiter-free sender label (PR #289), CI runs the integration suite at Hermes v0.23.5 (advisory, PR #290), and the gateway test at v0.23.5 is a required check (PR #288). No behaviour change.

## 0.5.6 — 2026-12-03

- During a model-provider hold (quota, billing or an outage), a one-time reminder you asked for and an urgent wake each still get one try, instead of waiting with every other wake. Roles and keep-warm wait as before. If a reminder's one try hits a provider error, it isn't retried: it is listed in the notice sent once the provider works again. An urgent recurring wake's later fires wait like the rest of the hold. (#270)
- Quota and billing holds now retry after 15 minutes, then every hour, instead of stretching to 4 hours. Other provider errors keep 5 minutes, 15 minutes, 1 hour, then 4 hours. (#270)
- When the provider works again, each chat gets one notice, with its next turn, listing the reminders and urgent wakes that couldn't run (at most 5, then "and N more"). `/pulse status` says reminders you asked for and urgent wakes still run during a hold. (#270)
- The `pulse` tool refuses `outcome`, `notify`, `summary` and `next_check` on any action other than `respond`, instead of ignoring them and answering ok, as it already did for `scratch`. (#267)
- Own time can carry your own words. `own_time_note` (up to 4,000 characters) replaces the middle of the own-time note. `own_time_note_file` names a file in the profile's workspace, read each time own time fires: at most 8 KiB, never inside a Hermes home unless the workspace sits within it, skipped when the terminal runs on another host, and falling back to the inline note or the default with a `/pulse status` line. `own_time_playbox` names up to 5 of the agent's own paths without reading them. The default note now says the desk and work queue are optional and resting counts. Known limit: the workspace follows the profile's configured terminal directory; set an absolute `terminal.cwd` if Hermes falls back to the directory the gateway was started in. (#280)
- README and skill: why keep-warm pays, and when to leave it off. (#278)
- Gateway tests on Hermes 0.23.5. The end-to-end harness turns off Hermes 0.23.5's 3-second Telegram follow-up grace, so the owner-message-during-a-wake case still tests an interrupt (#284). CI also runs the suite against v0.23.5, as an advisory check for now (#285).
- Known limits: two rare orderings can give a chat a second notice line for the same outage. Nothing is lost, and the hold's ladder is unchanged.

## 0.5.5 — 2026-11-30

- A cron wake whose minimum interval is close to its own tick period no longer skips ticks. The minimum is now measured between scheduled ticks, not from when the last turn ended. An owner `*/15 * * * *` at the 15-minute floor fires every 15 minutes again, and an hourly agent cron fires every hour even when its turns run long or start late. A tick that comes due during a turn of the same wake waits for that turn, as before. A tick taken up late after downtime still keeps at least the minimum, less one minute, before the next one. The timed-pause preview counts these ticks the same way. (#269)
- Wake spacing (`wake_spacing_minutes`) now counts from when a wake turn really starts in gateway and local chats, not only from when HeartBeat handed it to Hermes. When the gateway starts a turn late, for example behind your own message, the next wake turn in that chat still waits the full spacing. (#269)

## 0.5.4 — 2026-11-30

- `pulse` now refuses `scratch` on any action other than `respond`, and says how to fix the request. Before, `update` with only `scratch` (or `pause`, `resume` or `create` carrying it) answered ok and changed nothing, so an agent believed its notes were saved. Scratch is still written with `respond` during the wake's own turn; standing instructions change with `update` and `note`. (#265)
- A timed pause of a recurring wake (`pulse pause` with `pause_for`, or `/pulse pause <id> for <duration>`) now says how many scheduled fires it skips and when the first one was due, for example "This pause skips 1 scheduled fire at Mon 30 Nov 09:00." For an `every` wake the count reads "about N", because its later fires carry a little random timing. The pause still resumes at its end, so those fires don't run. `/pulse pause <id> <duration>` also works without `for`. (#263)
- **Known limit.** A cron wake can fire less often than scheduled when its minimum interval is close to its own tick period, because the minimum is measured from when the last turn ended: an owner `*/15 * * * *` at the 15-minute floor fires every 30 minutes, and an hourly agent cron whose turns run past 5 minutes fires every 2 hours. Daily and weekly crons are unaffected. A fix is planned for the next release (#269).

## 0.5.3 — 2026-11-28

- If Hermes is set to compact a chat into a new session (`compression.in_place: false`), wakes armed in that Desktop or TUI chat now keep running after the compaction, including after two compactions in a row and after the app's backend restarts. Before, they were held and never ran. (#255)
- In such a chat, `/pulse off`, pause, quiet hours and own-time settings keep applying after the compaction, and `again` re-runs the failed wake once. (#255)
- Upgrading heals a chat that has already split in two after such a compaction: HeartBeat merges the two once and keeps the stricter settings, so a chat that was off, paused or quiet stays that way. (#255)
- Messaging chats, and chats on Hermes's default in-place compaction, behave as before.
- Known limit: a client crash, another window taking over the session, or an orphaned-session cleanup still reads as Stop and stays silent until Hermes reports why a turn stopped (NousResearch/hermes-agent#160325).

## 0.5.2 — 2026-11-27

- If a one-time app wake reached the model before it was cut off, its failure notice now says it "may not have finished; say 'again' in its Desktop chat to run it again", not that it didn't run. (#241)
- If a heads-up already said a wake would run on your next message and the wake then fails, the failure notice reads as a correction ("Update: … didn't run after all"). Both notices now name the wake the same way: its title, or the start of its note when it has no title. (#241)
- `again` re-runs only a wake whose failure notice was actually sent; a bare `again` with no notice re-runs nothing. It works after Hermes compacts the chat in place (the default). (#241)
- If the app's backend shuts down or restarts while a wake's turn runs, the next backend now reports the wake as interrupted and sends the failure notice. Before, Hermes reported it like Stop and nothing was said. A real Stop still stays silent. (#241)
- Safety net: if an app backend ever gives up its lock while it is still exiting, the backend that takes over settles a wake the old one left running as soon as the old process is gone, rather than after the no-activity timeout (at least 2 hours), and the failure notice follows. (#241)
- **Known limit.** If Hermes is set to compact a chat into a new session (`compression.in_place: false`; the default since Hermes 0.23.0 compacts in place), wakes armed in that Desktop or TUI chat aren't delivered after the compaction and `again` there finds nothing. Keep the default; a fix is planned (#255).
- **Known limit.** A client crash, another window taking over the session, or an orphaned-session cleanup still reads as Stop and stays silent until Hermes reports why a turn stopped (NousResearch/hermes-agent#160325).

## 0.5.1 — 2026-11-26

- A one-time app wake cut by Hermes' watchdog before any model call is re-sent once if HeartBeat recorded no provider error. (#241)
- If a one-time owner or urgent app wake fails to start or is interrupted unexpectedly, its notice names the Desktop or TUI chat where you can retry. (#241)
- Say `again` in the original app chat within 24 hours of the failure notice. The agent acknowledges the request and the re-queued wake runs in its own turn. (#241)
- If the app crashes or its backend exits while a wake's turn runs, Hermes reports it like Stop, so HeartBeat can't tell the owner it didn't run. (#241)
- Accepted Desktop and TUI wakes send a heads-up 15 minutes after they were due, or after acceptance if it came earlier. (#241)
- Reminders you set with `/pulse add` now qualify for the accepted-wake heads-up. (#241)
- If you write in the chat and the wake is still held, a repeat heads-up waits 15 minutes into the new wait. (#241)
- App wakes settle only when the signed header starts a queued wake prompt, so quoting a header mid-message no longer consumes the queued wake. (#241)
- An unsigned header can no longer settle an app wake that HeartBeat dispatched with a signature. (#241)
- Generated image references no longer prevent a silent app wake from staying silent. Owner text starting with `@image:` still gets its reply. (#241)

## 0.5.0 — 2026-11-25

- **Wakes in app chats served by their own backend.** In chats that an app backend of their own serves (the Desktop app's standalone `hermes serve`, or the terminal TUI's backend), you can now arm one-time and recurring wakes, and they fire into that chat, whether or not a messaging gateway runs on the same profile. One app backend per profile schedules and delivers them under its own lock; the messaging gateway's schedule is unchanged and never touches them. A wake that comes due while the app is closed waits and fires once when the chat is open again, unless it expires first under its own expiry or catch-up rule; an owner reminder past its late window is reported as missed. If Hermes accepts a wake but no turn starts, HeartBeat keeps it waiting (never counted as a failure). The app process that accepted it checks Hermes' own queue: once two checks a few seconds apart find the prompt gone, it is sent once more; while the prompt is still queued it waits. If the accepting process exits, it is sent once more. `/pulse list` and `/pulse status` show "re-sent N×", every extra copy carries the late label, and an owner-asked reminder more than 15 minutes late says when it was due. `/pulse off`, `on`, `status` and `list` work in these chats even while their older wakes are still on the gateway's schedule. Watchers, keep-warm and own time still need a messaging chat. (#233)
- **Known limits.** If the terminal TUI and the Desktop app each run their own backend on one profile, the one started first delivers; wakes armed in the other's chats wait until it closes, and the arm reply says so (#241). After an app backend restart, a wake due right then can be dropped by Hermes, which accepts the prompt before the chat's agent is ready (NousResearch/hermes-agent#159694). HeartBeat finds it missing from the queue and sends it once more within about a minute, labelled late. On a Hermes version whose queue HeartBeat cannot read, it never re-sends on a guess: the wake waits until the accepting app process exits, and an owner-asked or urgent wake held this way for 15 minutes sends one heads-up through `notify_via`. Either way it is never lost or marked failed. A recurring wake stays on the old chat after a compression that starts a new session (`compression.in_place: false`; the default keeps the chat) (#239).

## 0.4.34 — 2026-11-24

- **A Desktop chat that can't receive wakes now says why.** In chats that the Desktop app's own chat backend serves (`hermes serve`), Hermes gives plugins no session platform, and HeartBeat's scheduler runs only in a messaging gateway, so a wake armed there would never run. HeartBeat keeps refusing `create` there, and the refusal now says why and how to arm the wake from a messaging chat instead of an empty `non_gateway`. (#233)

## 0.4.33 — 2026-11-23

- **The keep-warm notice comes only with a message you send.** In 0.4.32 a reaction could let the next turn the agent started on its own pick up the "keep-warm can't ping" line, and role turns saw it on their desk. Now the agent gets it only on a message you send, and the desk no longer lists it; `/pulse warm`, `/pulse status` and `/pulse list` still say why no ping is due. After a model switch the new model's route gets its own two hours, and a line about the old route that you hadn't seen yet is dropped. (#234)
- **Keep-warm counts on the hour only after a Claude route stays warm past 15 minutes**, not 5. A warm gap under 15 minutes can be timing skew on a 5-minute cache (a retry refreshes it mid-gap), and pinging on the hour there would pay for cold pings. The reported case, a 22-minute warm gap after a model switch, still counts as the hour. (#234)

## 0.4.32 — 2026-11-23

- **Keep-warm keeps working after a model switch on Claude.** A new model is a new cache route, and keep-warm took the longest gap it had seen that route's cache stay warm as the cache's lifetime. After a switch, a 22-minute warm gap read as a 22-minute cache, below the 30 minutes keep-warm needs, so it stopped pinging and two idle gaps paid full cache rewrites. Claude caches last 5 minutes or 1 hour, so a Claude route seen warm past 5 minutes now counts as the hour; two cold pings in a row still stop it if that's ever wrong. A 5-minute cache still gets no pings. Other models' routes are unchanged. (#234)
- **A keep-warm that can't ping tells you.** When keep-warm has been unable to ping for two hours because the cache lifetime is unknown or short, caching is off, or two pings in a row found the cache cold, the agent tells you once on your next message (not while HeartBeat is off in the chat), and `/pulse desk` shows the reason from the start, while it lasts. A new reason tells you again after its own two hours. Your rest or a small context is not a reason in itself, but resting time counts toward the two hours. On Claude a cache under 5 minutes now reads "5m or less". (#234)

## 0.4.31 — 2026-11-21

- **Your reminders are no longer dropped silently after downtime.** If HeartBeat was off or the gateway was down when one of your own one-time reminders came due, a reminder more than `catch_up_hours` (6 by default) late was marked missed. The only trace was a line the agent saw on your next message, which didn't say which reminder it was. Your reminders, from `/pulse add` or asked for in chat, now get their turn after downtime, even when their expiry passed during it. More than 15 minutes and up to 24 hours late (or `catch_up_hours`, if longer), the reminder fires and says it is late. Later than that, the turn tells you in one line which reminder was missed and when it was due. Past the late window the turn only reports the miss and doesn't do the reminder's work. Downtime is time the gateway was down, HeartBeat was switched off or Hermes' emergency stop was on, including after the reminder was queued; time held by quiet hours doesn't count. The agent's own one-time wakes still end as missed after `catch_up_hours`. Their notice now names the wake and its due time, and `/pulse list` says it was too late after downtime. (#230)

## 0.4.30 — 2026-11-20

- **One cold miss no longer turns keep-warm off for good on Claude routes.** Keep-warm stopped for a route as soon as the cache once went cold after a shorter gap than it had stayed warm, and nothing turned it back on. On Claude routes that miss is a changed prompt (a compaction or a rebuilt system prompt), because their caches last 5 minutes or 1 hour, so it no longer counts, and the learned lifetime is capped at the hour. Two pings in a row whose first model call finds the cache cold stop pings on that route instead, until a reply on that route reuses the cache after more than 15 minutes or you run `/pulse warm on` again, so a cache that really got shorter costs at most two cold pings per chat and route. Routes that report their cache lifetime, and routes to other models, keep their old rules. (#228)
- **Status says why keep-warm has no ping due.** `/pulse status`, `/pulse list` and the agent's list used to say only "no ping due now". They now give the same reason `/pulse warm` does. (#228)

## 0.4.29 — 2026-11-19

- **File watchers no longer depend on `os.O_NONBLOCK`.** A file watcher opens the watched file with only the open flags the platform defines, and in binary mode where the platform has one, so a Python build without `os.O_NONBLOCK` no longer fails every check. Linux and macOS open files exactly as before. Native Windows is still not supported (the README lists macOS and Linux). Thanks to @zparallel5. (#115)

## 0.4.28 — 2026-11-17

- **A paused watcher's result speaks once the holds clear.** When quiet hours, the unanswered mute or the daily message cap silenced a held watcher result, its delivery failed, and you then paused and resumed the wake, the result still ran silently even with no message hold left. It now runs normally, unless a message hold still applies. (#217)
- **`/pulse status` next due skips sleeping work.** In a chat that is asleep, "next due" no longer shows the agent's wakes that won't run until you write. (#217)

## 0.4.27 — 2026-11-17

- **The agent can rest in a chat you've left.** A new setting, **Sleep the agent's wakes after days without your message** (`sleep_after_days`, off by default), stops the agent's own work in a chat once you haven't written there for that many days. Its one-time reminders are dropped, its recurring work, roles and own time skip their turns, and its watchers keep checking and hold one result for when you're back (a watcher that expires first drops it). Your own wakes, one-time reminders and watchers you asked for in chat, and the keep-warm, still run; recurring reminders the agent arms for you sleep too. Any message from you wakes the chat; a `/pulse` command doesn't. `/pulse status` says when a chat is asleep, and `/pulse list` marks the sleeping work. Unlike the unanswered mute, which runs held turns silently, sleeping work uses no model turns. (#62)
- **A silenced result speaks once the holds clear.** When quiet hours, the unanswered mute or the daily message cap silenced a watcher's turn, its delivery failed, and it then waited on another hold, it used to run silently later even after every hold had cleared. It now runs normally, unless a message hold still applies. A wake paused in between still ran it silently in this release; fixed in 0.4.28 (#217).
- **Watcher secrets, small follow-ups.** SECURITY.md now says a `probe_command_env` setting refused when it first loads stays blank, so nothing is granted. A code comment explains why granted names skip Hermes' environment sanitizer. (#108)

## 0.4.26 — 2026-11-17

- **A watcher command can use your API key, if you say so.** Command watchers run with a small, cleaned environment that carries no provider, bot or GitHub tokens, so a watcher script that needs your own API key (a flight-status check, say) couldn't work. A new setting, **Secrets for watcher commands** (`probe_command_env`), names the variables one allowed command gets: for example `{python} /srv/trip/check.py = FLIGHT_API_KEY`. Their values come from Hermes' own environment, such as your `.env`, and reach only that command. Only you can set it; the agent can't, and values are never logged or shown. Name the program by a bare command name or an absolute path, and a `{python}` script by absolute path. Names such as PATH, HOME, LD_*, PYTHON* and HERMES_* are refused (the full list is in SECURITY.md); name only the variables the command needs. The command's output still reaches your agent, and your agent chooses the arguments after the allowed command and the folder it runs in, so grant a secret only to a command that doesn't print it, can't be pointed at another host, and doesn't read config or code from that folder (git and npm do). With the setting blank, nothing changes. (#108)

## 0.4.25 — 2026-11-17

- **A watcher you ask for reaches you even when you haven't replied.** After two of the agent's messages go unanswered, HeartBeat holds its watchers' alerts until you reply. A watcher you asked for yourself, such as "tell me if my flight is delayed", was held too, so the alert could arrive after the flight. Now, when you ask for a watcher in your own message, the agent marks it as yours (`owner_asked`), and its alerts are no longer held by that mute. Quiet hours, the daily message and model-turn caps and the spending limit still apply to it, as to the agent's other work. An alert that quiet hours or the daily message cap held is passed on once that hold ends, even if you still haven't replied. Other held results keep waiting for your reply. The arm receipt says "You asked for this watcher: not muted; daily caps still apply." If the agent later edits it without you asking again, it goes back to the usual mute, and if the watcher is cancelled, a result it left waits for your reply. (#108)

## 0.4.24 — 2026-11-17

- **`/pulse test` gets competing wakes right.** When two wakes in one chat both had a turn waiting, the preview could say the other wake "takes the turn first" when it would not. That happens when the other wake's earlier turn goes unacknowledged three times: HeartBeat drops that turn, and if the drop pauses the wake, its next turn waits or is skipped. The previewed wake is then sent after all, and the preview now says so. It also no longer says the report-back wake HeartBeat arms to deliver held watcher reports will pause after a drop, because HeartBeat never pauses it. The preview still sends nothing and changes nothing. (#167)

## 0.4.23 — 2026-11-17

- **Python watchers survive Hermes updating its bundled Python.** A command watcher can name `{python}` as its program, and HeartBeat runs it with the Python running Hermes at each check. Allowlist the observer as `{python} /path/to/check.py` in `probe_commands` instead of the interpreter's full path, which changes when Hermes moves to a new bundled Python and then breaks the watcher until both are re-pinned. The script must be the next word in the entry: an entry with nothing or an option such as `-I` after `{python}` allows nothing. (#108)
- **A held keep-warm ping shows when it started waiting.** A keep-warm ping armed in an app chat before 0.4.17 that waits on a closed app window retries every minute, and `/pulse status` showed it as held since the last retry. It now keeps the time it started waiting. Notices are unchanged. (#209)

## 0.4.22 — 2026-11-17

- **Installing an update while Hermes is running no longer breaks wakes.** An install replaces HeartBeat's files on disk, but Hermes keeps running the code it already loaded until it restarts. HeartBeat loaded some of its files only when a wake first needed them, so a wake could pull a newer file into older running code, fail with an import error on every try, and end up paused. HeartBeat now loads all of its files when Hermes starts it, so the running version keeps working until the restart. `/pulse status` now says when a newer version is installed than the one running: "restart Hermes to finish the upgrade." The fix applies to upgrades from this version on, so restart Hermes after installing this one. (#207)

## 0.4.21 — 2026-11-17

- **Keep-warm now works on Claude routes where it never fired.** HeartBeat learns a route's cache lifetime from the gaps between calls. One cache miss a few seconds after the previous call came from a prompt change, not from the cache expiring, but it was still recorded as the route going cold after seconds. A route that had stayed warm across an hour then never got a known lifetime, and keep-warm never planned a ping. On Claude models, whose caches last at least 5 minutes, such misses no longer count, and routes that already recorded one recover by themselves. Other routes may evict early, so every miss still counts there. If a keep-warm ping lands on a cold cache, the lifetime becomes unknown and the pings stop. When keep-warm can't tell the lifetime, `/pulse warm` now says why. (#203)

## 0.4.20 — 2026-11-17

- **A wake turn can arm a ping-back after its first follow-up.** A wake turn that isn't a role could arm only one wake or watcher, so a turn that had already armed a check couldn't also arm its own ping-back, for example to check in after a restart. It may now arm two, and never more than `max_children_per_wake_turn`. Role and own-time turns keep that setting's limit (3 by default). Chain depth (`max_rearm_chain`), the active-wake and daily caps, and the rule that a watcher's payload may only arm one-time wakes are unchanged. (#200)

## 0.4.19 — 2026-11-17

- **A paused wake no longer brings a second closed-window notice.** With `notify_via` set, pausing or cancelling the last waiting wake while HeartBeat was sending the notice ended the wait before the send was recorded. Resuming that wake, or arming another, while the app window was still closed then sent a second notice for the same wait. The wait now lasts until the send's result is recorded. (#197)

## 0.4.18 — 2026-11-17

- **A wake waiting on a closed app window can tell you through another plugin.** A new owner setting, `notify_via` (blank by default), names a plugin and a target, for example `birdie:assistant`. That plugin offers HeartBeat a way to send a message over Hermes's plugin event bus: [docs/notifier.md](docs/notifier.md) has the handshake. When a Desktop or TUI chat has had a wake waiting for 10 minutes because its app window is closed, HeartBeat sends one short notice: how many wakes are waiting, since when, and in which profile and app. No wake titles, notes or payloads are sent. Quiet hours and the chat's daily message cap delay the notice, and it counts as one message toward that cap. The unanswered mute doesn't delay it, because the mute can only clear once you write in that chat. If sending fails, HeartBeat tries again after 5 and 10 minutes, then hourly for up to a day. `/pulse status` and the desk show whether the notifier is connected and what happened to the notice: "notifier not ready" when the other plugin can't send yet, and "may repeat" when it couldn't confirm the send (the message may already have gone out). One notice goes out per wait. The wait ends when a wake runs in the reopened chat or you write there, and a day after its notice at the latest, so a window closed for days gets at most one notice a day. (#197)

## 0.4.17 — 2026-11-17

- **Wakes, roles and own time now run in Hermes Desktop and TUI chats** on Hermes 0.23 or later, with the same budgets, quiet hours, message caps, roles and armed wakes as a one-to-one DM. HeartBeat reads the real app surface from Hermes, and only admits app chats when the running Hermes can deliver plugin turns to them. While the app window is closed, a wake waits instead of failing: it retries every minute, and `/pulse status` and the desk show it as held since it started waiting. In an app window, a wake turn that isn't notifying, or that runs while messages are held, is asked to reply with exactly `[SILENT]`, because Hermes still shows a silenced turn's text there (no push is sent); a held turn's report is kept from its `pulse respond` summary, and it never carries the how-to-stop line. Own time in an app chat runs only where you turn it on with `/pulse owntime on` (each new app conversation is a separate chat, so nothing turns on by default), and the built-in check-in isn't created there. `/pulse` commands work in app chats once you have sent a message in them. The CLI and API-server sessions stay refused, now with messages that say why. New VISION.md states what HeartBeat is for and where wakes run. (#197)

## 0.4.16 — 2026-11-16

- **Opening a chat in the app no longer cancels its reminders.** Hermes tells plugins a session was reset each time the desktop or mobile app opens or reconnects to an existing chat, even though the conversation didn't change. HeartBeat treated that as `/new`: it orphaned every one-time reminder in the chat and posted "Wakes from the old conversation were orphaned after /new." HeartBeat now acts only on a real reset, one that names both the old and the new conversation and where they differ, as `/new` does. If a conversation changes without a reset, the next turn in it still retires the old reminders. Reminders already orphaned by this bug need to be set again. (#198)

## 0.4.15 — 2026-11-15

- **The "how to stop" line now appears once, not on every check-in.** The wake text used to ask the agent to end with "say \"stop checking in\" or use /pulse off" on the first wake in each chat and on every built-in check-in. A new owner setting, `stop_hint`, decides when: `once` (the default) offers it on the first notifying wake this profile delivers, then never again; `first_per_chat` offers it once in each chat; `always` keeps the old rule; `off` never offers it. In `once` and `first_per_chat`, own-time and message-held turns never carry it, and own-time or report-back deliveries don't use it up. Report-back turns never carry it in any mode. A turn that stays silent or is never delivered doesn't use it up. Profiles and chats that already sent a wake message count as having shown it on upgrade, so upgrading doesn't bring it back. `/pulse off` and "stop checking in" keep working whatever the setting. (#195)

## 0.4.14 — 2026-11-15

- **Voice plugins can register as HeartBeat's voice bridge.** A new owner setting, `voice_bridge` (blank by default), names the voice plugin HeartBeat trusts. That plugin registers its four transport functions through Hermes's plugin event bus: [docs/voice-bridge.md](docs/voice-bridge.md) has the handshake. Hermes stamps every event with the sending plugin's id, so only the named plugin can register, and only for its own profile. Newest-wins and withdrawal rules mean a plugin reload can't bring back a stale copy, and `/pulse status` shows whether the bridge is connected. This release ships the registration only: no wake is delivered by voice yet. With the setting blank, nothing changes. (#162)

## 0.4.13 — 2026-11-15

- **A turn claimed before a trigger change no longer fires on the new trigger.** Changing a wake to or from a watcher, or changing what a check watches, already dropped the turns it had queued. A turn that was already handed to the agent but never started was left alone, and if it was handed back (no acknowledgement, a restart, or a failed hand-off) it fired once on the new trigger, with the next matching event added to it. Now it is retired the same way as the queued turns, so the new trigger's first turn comes from its own first match. (#191)

## 0.4.12 — 2026-11-15

- **A role you run with `/pulse run` can hand off.** `/pulse run` queues the turn with a fixed line from HeartBeat ("The owner asked to run this now"), and any turn with such a line counted as one that read outside text. So a role run that way couldn't hand its result to its follow-on role, set a handoff, or arm recurring work, though the same role on its own schedule could. That line alone no longer counts; a turn carrying anything else, such as a watcher event added after the wake became a watcher, still does. Watcher events, check output, a watcher's deadline notice and the report-back stay fenced as before (#190).

## 0.4.11 — 2026-11-15

- **Roles hand off work to each other.** A role can name a follow-on role in the same chat with `handoff_to`. When the role ends a turn with progress or done and a summary, the follow-on role is brought forward and its next turn shows that summary, so "when research makes progress, drafting continues" needs no extra wake. The follow-on turn still keeps every limit: its own daily turn budget, the daily turn and cost caps, wake spacing and message holds. It shows up to three handoffs at a time and the rest on later turns. A turn that read outside text can't set or pass a handoff. The desk shows which role hands off to which, and when a handoff is waiting (#138).

## 0.4.10 — 2026-11-15

- **Old per-turn records are cleaned up.** The hourly cleanup removed old wake history but left behind small per-turn markers in the plugin's database, so it grew a little with every wake. Those markers now go with the history they belong to. Markers that guard against replaying the owner's messages, and per-wake, per-chat and per-day records, stay. So do a wake turn's child counts, which a resumed turn can still need (#54).

## 0.4.9 — 2026-11-15

- **The report-back never gets an idle-pause card.** The idle limits counted the report-back's silent answers like any wake's, so after six of them the owner's next turn showed a "paused (noop)" card asking to keep, slow or stop it. The card was about a built-in turn that had already finished and that the agent can't change. The report-back is HeartBeat's own one-shot, and its silent answers already settle what it saw, so the idle, ignored and value limits leave it alone. Its error limit doesn't pause it either, since a paused report-back was never set up again: when one keeps failing to start, it is retried with a backoff that grows to hourly, and its reports still reach the owner's next message (#185).

## 0.4.8 — 2026-11-14

- **Agent watchers work while messages are held.** Recurring work and roles already ran silently under quiet hours, the unanswered mute and the daily message cap; a watcher the agent armed waited instead, so a CI failure at 02:00 was first looked at after quiet hours. Now an agent watcher's turn runs when its match arrives, silently and within the turn and spend limits, and its result is held. If that turn leaves a report, one report-back turn per chat is set up, which passes on what still matters once messages can be sent: after quiet hours end, or on the next local day under the daily message or model-turn cap. Under the unanswered mute, or once the daily spend limit is reached, the report-back is skipped and the report waits for the owner's next message. Watchers the owner armed wait as before. A turn carrying an untrusted payload still can't arm new recurring work, and neither can a later turn shown a report such a turn wrote (#137).

## 0.4.7 — 2026-11-14

- **Changing a watcher's filter rechecks what it has queued.** After `pulse update` changes a watcher's reaction emojis or message, or its kanban task or board, events queued for its next turn that no longer match are dropped. A turn left with none ends silently, and the watcher's deadline notice still comes if nothing else matches. Changing a watcher's kind, or what a check watches (path, URL, command or pattern), ends a turn queued from the old trigger, including a time tick queued before a wake became a watcher; the same result from the new target then counts as new. Edits to the note, deadline or check interval leave queued turns alone, and a turn already running is never touched (#149).

## 0.4.6 — 2026-11-14

- **A delegate's calls keep the wake turn's limits.** When a wake turn starts a delegate, the delegate runs under its own session. Its `pulse` calls already counted as part of the wake turn while that turn was running. They now still do after the owner sends `/new`, switches session, or pauses or cancels the wake mid-turn, and after the delegate's own context is compressed. Before, they counted as the owner's own turn, so wake-turn limits such as the budget clamp didn't apply. Once the wake turn ends, a delegate still running falls back to the earlier rules (#120).

## 0.4.5 — 2026-11-14

- **Cron and `every … at` wakes follow a time-zone change.** After the profile's time zone changes, each recurring wake with a local time moves to that local time in the new zone on the next check, rather than firing once at the old zone's time. After a move west it waits for the local time; after a move east it moves earlier, and when that local time has already passed today without a fire it fires once now. A wake fires once for each local time; a time already on the new zone's schedule never moves. One-time reminders keep their instant, and plain intervals keep their spacing. A failed read of the Hermes time zone keeps the zone in use rather than switching to the system's. `pulse update` is no longer needed after changing the zone (#170).

## 0.4.4 — 2026-11-14

- **Own time in groups and topics runs only where you turn it on.** Each topic is a separate conversation with its own full context, so own time on by default in every topic multiplied the cost by the number of topics: in one group with 16 topics it ran in 9 of them within 12 hours and sent one message. Direct chats keep own time by default. In a group or topic, send `/pulse owntime on` where you want it. The same goes for a Matrix direct room, where Hermes can't tell one person from a few, and for a chat on a platform not yet checked; a Slack group DM can't be turned on yet (#169). `/pulse owntime off` turns it off anywhere. After upgrading, own time already armed in a group or topic you haven't turned on stops, and comes back when you turn it on there. If you sent `/pulse owntime on` in a topic with 0.4.2, send it again (#177).

## 0.4.3 — 2026-11-14

- **Status and the desk show the settings that shape what happens.** `/pulse status` now shows how many items the chat and the profile have against their limits (#171), and refusals at a limit say how many are in use and that only the owner can raise it. It names the time zone in use and where it comes from: the plugin setting, Hermes, TZ or the system. When the plugin's own `timezone` setting pins a different zone from Hermes', status says so and how to clear it (#172). It also shows the quiet-hours range and whether it is the default (22:00-08:00) or set in settings, before quiet hours first hold anything (#173). The agent's desk shows the same item headroom and quiet window, and the usage skill teaches the default.

## 0.4.2 — 2026-11-14

- **Own time runs in groups and topics again, and you choose where.** 0.4.1 limited own time to direct chats, which took it away from owners who run their agent in a private group with topics. Own time now follows `dm_only` again: with `dm_only` off, it runs in groups and topics too, under the same message caps, quiet hours and spend limits. `/pulse owntime off` turns it off in one chat or topic, and `/pulse owntime on` turns it back on. Each topic counts as its own chat. `/pulse status` shows whether own time is on in the chat. Own-time turns that 0.4.1 cancelled come back on their own (#175).

## 0.4.1 — 2026-11-14

- **Own time runs in direct chats only.** With `dm_only` off, own time used to arm in every chat where you had written, group chats included, so it multiplied per chat and could speak to everyone in a group. It now arms only in direct chats. Own-time turns already set up in group chats are cancelled, and nothing else changes.

## 0.4.0 — 2026-11-13

- **Your reply keeps the agent's own pace.** When you reply to a wake's message within the reply window, a recurring wake no longer drops back to its shortest interval. If it had slowed down for finding nothing, it returns to the next check the agent asked for, counted from your message, and never later than it was already due. Otherwise its schedule stays exactly as the agent's last turn set it. A no-op or ignored pause you haven't been shown yet is lifted by your reply; one you've already seen still waits for `/pulse keep`, `slow` or `stop`. On a slowed cron wake, your reply gives back the cron times it was skipping (#161).
- **A wake turn stays a wake turn after you pause it.** If you pause or cancel a wake while its turn is running, everything the agent creates in the rest of that turn still follows the wake-turn rules: the role budget, the child limit, and no owner credit for `owner_asked` (#144).
- **`/pulse test` matches what would happen in rare cases.** The preview tells a delivery retry apart from a hold left by quiet hours, and shows when either ends. It shows an unacknowledged turn as dropped and previews the one that would actually be sent. It says when another wake in the chat would take the turn first, and when a wake is waiting to retry after an error (#151).

## 0.3.15 — 2026-11-13

- **Keep a long chat's cache warm: `/pulse warm on`.** On a long conversation, the first message after the prompt cache expires rewrites the whole prompt at the cache-write price. Keep-warm sends a tiny silent turn just before the cache would expire, so your next message reads the cache instead. It's per chat, and only you turn it on or off. It pings only where a ping can pay off: on caches that last 30 minutes or more, while the prompt is at least `keep_warm_min_tokens`, and while you've written in the last `keep_warm_idle_hours` (12 by default). It never pings a cache that has already gone cold. Any real turn moves the next ping out. Pings are silent and don't count as wake turns, messages, active items or agent spend; `/pulse status` and `/pulse ledger` show them on their own row (#163).
- **Higher limits on active wakes.** A chat can hold 50 active or proposed wakes and watchers (was 10), and a profile 200 (was a fixed 50, now the `max_active_profile` setting). Daily turn, message and spend limits are unchanged. Watchers now run in batches of at most 16 per check, so many slow watchers can't hold up timed wakes.

## 0.3.14 — 2026-11-11

- **Writing during a wake counts as a reply on Hermes 0.23.x.** If you write once a wake turn has started, that wake's message no longer counts toward the unanswered mute, isn't later treated as ignored, and can't tip the wake into a no-change pause. Hermes 0.23.x queues your message behind the turn instead of folding it in, so before this fix the mute could start one message early. The wake keeps the next check the agent asked for. The Signal/SimpleX exception under Known issues still applies (#157).
- **Gateway tests run on Hermes 0.23.1 in CI.** The end-to-end matrix now includes Hermes v0.23.1 beside v0.21.6, v0.21.7 and main (#155).

## 0.3.13 — 2026-11-11

- **Fully silent wakes need one Hermes setting.** A wake that decides to stay silent keeps its final reply out of the chat, but Hermes posts interim text (what the model writes alongside a tool call) by default. The README now says so, with the fix: `display.interim_assistant_messages: false`. The wake text now tells the model why it must not write alongside tool calls.
- **Cleaner check-ins and desk.** A check-in's wake header (which the model reads) now says `check-in` instead of `watcher` and drops the empty title slot, so it no longer shows a doubled separator. The desk says `1 wake` and `1 watcher` instead of `1 wakes` (#151).
- **`/pulse why` remembers why something was held.** After a held occurrence is released and fires, its row still shows why it was held, for example `was held: waiting for your reply` (#151).
- **Shorter `/pulse list` rows.** Long watcher filter values (a task id, message id or emoji list) are shortened in the list; `/pulse why` still shows them in full (#151).
- **`/pulse test` matches what would be sent.** The preview includes the same "(held by …)" note a dispatched turn carries, and a wake you made for owner silence no longer says "Would run now: yes" before you've been quiet long enough (#151).
- **Gateway tests on current Hermes.** The end-to-end suite now passes against Hermes 0.23.x in local runs (a 0.23.x CI pin comes next) and adds two scenarios: a role taking its own turn, and arming plus a silent verdict when Hermes's default tool search reaches `pulse` through its `tool_call` bridge (#155). One 0.23.x difference found along the way is tracked in #157.

## 0.3.12 — 2026-11-10

- **The demo plays on the README.** The film now plays inline under the demo link, so you can watch it without leaving GitHub.
- **Says up front that waiting costs nothing.** The README's opening now states that no model runs until there's work: plain code checks every wake and watcher, and the agent gets a turn only when something is due or a watcher's condition is met, with `/pulse` for what's next and `/pulse why <id>` for an item's recent triggers, states and reasons. Documentation only; no code changes.

## 0.3.11 — 2026-11-10

- **A README that starts with the point.** The first screen now has the one-line pitch, the demo, the install line and a three-step first result (a reminder five minutes out) ahead of the slower role path. Stale lines are fixed: Desktop and TUI wakes wait on Hermes core, group and topic delivery has passed a live forum-topic test, and the roadmap points at the current milestones. The silence notes now include Hermes's model-fallback notice, and there is a troubleshooting list plus links to releases, changelog, contributing and license. Documentation only; no code changes.

## 0.3.10 — 2026-11-10

- **Check-ins stay in messaging chats.** On CLI, TUI, Desktop and API sessions, the built-in check-in and own time could pile up (one per launch) until no new wake could be created. They're now made only in messaging chats, leftover ones are cancelled automatically, and built-ins no longer count toward the wake limits. A refused create now says how to free a slot (#147).

## 0.3.9 — 2026-11-10

- **Try a wake now.** The owner can queue one turn of a recurring wake or role with `/pulse run <id>`, under every usual check (it counts as one of its fires), or preview any wake with `/pulse test <id>` without sending anything or calling a model. Watchers, one-time reminders, the quiet check-in and own time can be previewed; they still fire on their own (#50, #61).
- **One cache line.** Owner additions and governor cards show the tool's same cache and pricing label, and a cold wake's cost appears once (#143).
- **See the filters before approving.** Watcher proposals, receipts, list rows and why views name their task, board, message and emoji filters (#149).

## 0.3.8 — 2026-11-10

- **Rest until the work is ready.** The agent can pause one wake with `pause_for: "12h"` and resume it on its own. An owner pause replaces that timer, and owner controls and governor pauses keep priority (#134).
- **Watch one task, board or message.** Kanban watchers accept `task_id` and `board` filters, reaction watchers accept a `message_id`, and receipts name the filter (#135).
- **Priced spend, checked before a turn.** The daily cost setting now explains that it stops new agent turns once today's priced spend reaches the limit, cannot cap a turn already running, and does not count unpriced calls. Status and desk label those calls as not counted (#136).
- **Your pause holds.** A wake you paused with `/pulse pause` can be resumed by the agent only during your own turn in the chat, never from one of its wake turns, including the turn you paused. Kanban filters must not be empty.
- **Tidier history.** Pruning keeps exactly the held results that can still come back to you, and no longer keeps held turns that ended with nothing to report (#146).

## 0.3.7 — 2026-11-10

- **Held results come back.** When your limits hold the agent's messages, HeartBeat keeps the summaries it wanted to send. On your next message, or its next role or own-time turn that can send, the agent gets a short list and passes on what still matters. It shows up to five at a time, oldest first; the rest come back next time. A result counts as passed on only once your reply finishes or the agent's message is sent, so a failed, interrupted or restarted turn leaves it waiting. It starts with this version: results held under earlier versions don't come back. There is no extra message or turn, and your limits stay the same.
- **Finished roles stay on the desk.** A role's final result stays visible until you've written in the chat, for up to 24 hours.
- **Role ceilings above a lowered profile maximum.** When a budget you set is above `role_turns_per_day_max`, the clamp note now names the maximum actually applied. A lowering you ask the agent for records your number, not the capped one (#141).

## 0.3.6 — 2026-11-09

- **The agent can read its desk.** The `pulse` tool has a new read-only `desk` action. The agent can check its roles, what's due, whether messages are held, and the turns, messages and cost left today at any point in a turn, not only at the start of a role or own-time turn. It returns the same view as `/pulse desk` and changes nothing.
- **A role budget you set is a ceiling.** After `/pulse budget <id> 3/day`, the agent can lower that role's budget and raise it back up to 3, but never past it. Only your own `/pulse budget` command raises it: if you ask the agent for more turns, it tells you the command to send. When you ask the agent to lower a budget, it marks the request `owner_asked=true` and the lower number becomes your ceiling. Before, the agent could raise a budget you set to the profile maximum from any turn that wasn't a wake turn. Roles you haven't set a budget for keep today's rules.
- **Pacing requests a cron wake can't follow are reported.** A cron wake follows its schedule, so `next_check` in `respond` never moved it. The tool now says the value was ignored and how to change the schedule, instead of accepting it silently.
- **Idle hints that work for roles.** When a role keeps finding nothing, the hint no longer suggests turning it into a watcher, which roles can't become. It suggests a slower rhythm, a lower budget, a separate watcher or finishing. Own time gets its own hint (push the next check out or rest), since how often it comes is the owner's setting. For a cron wake it suggests changing the schedule rather than `next_check`. The usage skill's advice matches.
- **README: a first-hour walkthrough and the full command and settings tables.** The command table now lists `/pulse role`, `/pulse desk` and `/pulse budget`, and the settings table lists own time, the daily cost limit, the role budgets and follow-ups per role turn.

## 0.3.5 — 2026-11-09

- **README: roles and the desk.** "See it work" now continues with two screenshots from a real run: the agent's receipt when it takes on three roles (rhythm, limits, a one-turn-a-day budget and the facts it still needs), and `/pulse desk` showing those roles with today's budgets and messages held for quiet hours. No code changes.

## 0.3.4 — 2026-11-09

- **A message still being written counts as in progress, not sent.** While a wake turn is running, and its message could still reach you, it holds one of the day's message slots (a turn whose messages are held, or that was silenced, holds none). The desk and `/pulse status` used to count that slot as a message already sent. They now read, for example, `messages today 2/6 (+1 in progress)`. The desk inside the running turn's own wake text no longer tells the agent its messages are held when that turn is the one using the day's last message. Message caps are unchanged.
- **Summaries in plain words.** The wake contract and the usage skill now ask for the turn's summary as a plain sentence, since the owner sees role summaries on the desk.

## 0.3.3 — 2026-11-09

- **Cron rhythms keep their asterisks on the desk.** A cron role's rhythm is now shown as inline code, for example cron `0 10 * * 1,4`, so chat markdown such as Telegram's no longer reads `* *` as bold markers and drops them.

## 0.3.2 — 2026-11-09

- **`/pulse status` agrees with the desk about a resting role.** A role that has used its turns for the day now reads `resting until tomorrow` in `/pulse status` too, instead of a next time it won't take, and it no longer sets the status header's `next due`.
- **README: `/pulse` mid-turn.** Known issues now note that Hermes currently drops a plugin's slash command sent while the agent is running a turn ([NousResearch/hermes-agent#131051](https://github.com/NousResearch/hermes-agent/issues/131051)). If `/pulse` gets no reply, wait a minute and send the same command again, with its arguments.

## 0.3.1 — 2026-11-08

- **The desk shows each role's rhythm.** A role row now reads `every 2m`, `every 1d at 09:00`, `cron …` or `self-paced` instead of just its kind, and a role that has used its turns for the day says `resting until tomorrow` instead of a next time it won't take.
- **A refused command watcher says what would work.** The refusal lists the allowed command prefixes, and when the agent used `git -C <repo>`, it suggests setting the watcher's `cwd` to the repository instead (the allowlist matches the command's first words). The usage skill says the same.

## 0.3.0 — 2026-11-08

HeartBeat 2.0 now gives your agent time of its own between your messages, not just follow-ups. See `specs/v0.3-AGENCY.md`.

- **Roles.** `role: true` on a recurring create (or `/pulse role every 1d at 09:00 <charter>` / `/pulse role self <charter>`) makes a standing responsibility the agent owns. It has no expiry, survives `/new`, keeps its notebook between turns, can arm up to 3 follow-ups per turn, and has its own turns-per-day budget (default 6; at most `role_turns_per_day_max`, default 12; `/pulse budget <id> <n>/day`). In its own turns the agent can lower a role's budget but not raise it, and a role it starts there gets no more than the role it came from (or the default). A `self` role with no rhythm of its own spreads its budget across the day.
- **Own time.** New setting `own_time_hours` (default 0, off) gives the agent a regular turn of its own to work on its roles, follow things up, reflect or rest. It is yours to control: the agent can pace it but not cancel or pause it, and turning the setting off and on re-arms it.
- **The desk.** Role and own-time turns open with a short view of the agent's roles, what's due, when you last wrote, and the budget left. `/pulse desk` shows you the same view.
- **Quiet work counts.** A silent turn that ends `progress` with a summary is real work: it no longer slows a wake down or pauses it. Fires that end `no_change` or `blocked`, or a silent `progress` with no summary, count as idle.
- **Your absence holds messages, not work.** For the agent's own recurring work, roles and own time, quiet hours, the unanswered mute and the daily message cap now hold back messages while the turn still runs silently. The daily wake-turn cap still stops turns, and so does the new optional daily cost limit (`daily_cost_limit_usd`) for turns the agent started; it keeps a running total per day, so replays and history cleanup can't reset it. Your own reminders behave as before.
- **A new wake contract.** The wake prompt tells the agent the turn is its own to act on, explains each outcome, and drops "avoid writing files when staying silent". The usage skill, the tool, skill and manifest descriptions, the README and SECURITY.md are rewritten around roles, own time and budgets. `/pulse watch` refuses roles and own time, which stay recurring.

Upgrade: reinstall and restart the gateway. The daily cost limit counts spend from the upgrade onward. The two new wake columns are added in place to the existing plugin-data database.

## 0.2.4 — 2026-11-08

- `/pulse list` shows every active, proposed and paused item plus the 10 most recently created finished ones, and says how many older finished items it hid. `/pulse list all` shows everything, as before. A chat used for a few weeks no longer buries its live items under old ones.
- `/pulse list`, `/pulse status` and the ledger keep each item on one line: a note or title with line breaks is shown with them collapsed to spaces.
- A finished item no longer shows a "next" time, so a cancelled reminder no longer looks as if it will still fire.
- A paused item names what resumes it: `keep` or `resume` for a pause the governor proposed, the resume time for `/pulse pause <id> for 3d`, and `resume` otherwise. Before, every paused row offered `keep`, which only answers a governor card.
- `/pulse pause all`, `resume all` and `cancel all`, and the `pulse` tool with `id: all`, skip items that have already finished instead of listing each one as "skipped (item is terminal)". Which items change is the same as before.
- The README's "See it work" screenshots are markdown images, so the plugin's page in the Hermes catalog shows them too.
- Benchmarks: live runs no longer fail on a provider that returns `usage: null`, null token counts or a malformed response body (#45), and round-6 judge packets include the wake payload a wake reply answered (#107).

## 0.2.3 — 2026-11-08

- `/pulse status`, `/pulse list` and the ledger now shorten a long note at the last space or line break that fits, and mark the cut with "…". Before, they cut mid-word (for example "…helpful to offer. Sile"). Titles that `/pulse add` stores from a long note are shortened the same way. A single word longer than the limit is still cut inside the word.
- The README has a "See it work" section: three screenshots from one real Telegram run, in which the agent watches a test log, writes first when two tests fail, then restores the old code and reruns the suite.

## 0.2.2 — 2026-11-03

- Only the gateway that serves a profile now opens that profile's schedule, holds its poller lock or delivers its wakes. A Hermes gateway can load every profile's plugins when it starts, and it gives its message injector to all of them. Before, a gateway that did not serve a profile could tick that profile's schedule and send a due wake through itself; Hermes accepted the wake and then dropped it, so it was retried and could be given up after three tries. HeartBeat now asks the gateway with Hermes's own routing rule; a multiplex host must also have admitted the profile (#113).
- A gateway that stops serving a profile mid-run releases the lock; that profile's due wakes wait for its own gateway, and a wake claimed just before is given back unsent. A wake turn already running there still finishes its bookkeeping. When the gateway serves the profile again, it recovers turns left by a process that held the lock in between (#113).
- `/pulse status` names the reason when the gateway does not serve the profile, or when HeartBeat cannot tell (#113).

## 0.2.1 — 2026-10-20

- A one-time reminder written as `{"kind": "at", "after": "20m"}` is now accepted as `in 20m`, the same alias as #104. Before, it failed with "at requires a time", and the model could fall back to a recurring wake that the 55-minute agent floor delayed (#106).
- An `at` trigger with no time now gives the accepted form in its error: `{"kind": "at", "at": "in 20m"}` (#106).

## 0.2.0 — 2026-10-18

- A one-time reminder written as `{"kind": "after", "after": "10m"}` is now accepted as `in 10m`, instead of failing and being retried (#104).
- The pulse tool description tells the model that a proposed result (`armed: false`, with a receipt naming `/pulse ok`) is not set yet, and to ask the owner for that command (#104).
- Group and topic wakes are recognised behind the gateway's sender prefix using a per-profile keyed tag; in group and topic chats a marker without a valid tag never counts as a wake; DM wake text stays unchanged (#98).
- A proposed wake (`agent_can_create: ask_first`) now reads as not set. Its tool result carries `armed: false`, and its receipt starts "Not set yet: it is armed only after the owner sends /pulse ok <id>." Every create, update, pause and resume result carries `armed` (#91).
- The wake text adds one contract line: if the chat shows the note's subject was settled after the wake was armed, the turn ends silently with `outcome="done"` and `notify=false` (#92).
- A bundled `heartbeat2-report-problem` skill drafts a bug report from status and logs, without firing wakes or sending DMs. It files to this repository with `gh` only after the user approves the draft.

## 0.1.18 — 2026-10-14

- Owner-requested one-time reminders, including `/pulse add`, can now be due exactly at `max_reminder_days` (365 days by default). Long reminders keep `max_lifetime_days` of grace after their due time, so they fire on time or follow the catch-up rule after downtime; quiet hours or wake spacing at the due time hold them into that grace instead of refusing them. Lowering `max_reminder_days` still expires a stored reminder not yet due at the new bound. Reminders created before 0.1.18 keep the expiry their receipt stated. Other wakes still must be due before their lifetime bound (#82).
- Granted owner-requested agent reminders say "Counts as your own reminder: not muted or capped." in their receipts, including after update or resume. The sentence survives long-receipt trimming; user-created, ignored, proposed and paused reminders do not show it (#85).
- Mutant checks run their control only over the scenarios they compare, giving slow CI runners more headroom while keeping the 60-second subprocess guard (#83).

## 0.1.17 — 2026-10-14

- Command watchers validate `fire_on` at create and update, with an enum and an actionable refusal (#79). At startup, stored active, paused or proposed watchers with an invalid mode stop with `invalid_fire_on`; queued occurrences are cancelled while started turns are preserved, with one notice per chat. Invalid command working directories and existing non-regular file targets are also refused at create. Probe receipts name the first check: now or its local time, then the interval.
- Owner-requested one-time reminders use `max_reminder_days` (default 365, maximum 3650), including `/pulse add` and agent `at` reminders backed by the current owner request (#80). Recurring wakes, watchers, autonomous follow-ups and children retain their existing lifetime limits; babysit remains bounded to four hours. The reminder bound is never below `max_lifetime_days`, so a profile that raised it keeps its existing reminders. A reminder due within `max_lifetime_days` keeps the old implicit expiry; one due later stays deliverable for `max_lifetime_days` after its due time, so downtime follows the catch-up rule instead of silent expiry. Feasibility, expiry clamps, receipts and the poller share the bound; autonomous edits revoke owner intent and are refused if the shorter lifetime cannot fit. Lifetime refusals name the setting. The skill and tool description forbid stand-in or relay wakes that re-arm later to bypass a refusal.

## 0.1.16 — 2026-10-14

- Times accept `HH:MM` (or `today HH:MM`) for the next occurrence in the chat's timezone, `tomorrow HH:MM`, `in 10 minutes`, `+10m`, and ISO date-times. Durations accept short units and words for seconds, minutes, hours, days and weeks, joined with spaces, commas or `and`; `/pulse add` accepts natural durations and bare clock times.
- Refusals now name invalid times and durations and show accepted forms. Unknown trigger kinds list the valid kinds and a one-time reminder example; `respond` outside a wake turn explains how to reply and manage wakes. These fixes come from the B2 round-3 evidence (#76).
- Recurring wake receipts now name a wake-spacing hold, and say that ticks due in quiet hours are skipped until they end, within the existing 240-character limit (#72).

## 0.1.15 — 2026-10-14

- **Unsupported event filters are refused (#57).** Select the event with `trigger.kind`; `trigger.event` is no longer advertised or accepted. At startup, existing active, paused or proposed event watchers using it are stopped (a stray `event` key on other kinds is ignored, as before) with `invalid_trigger_event`, pending occurrences are cancelled, and one notice per chat asks you to set the watcher up again. Stored task and board filters keep working.
- **First-fire feasibility counts both holds (#68).** Owner-silence waits and event watchers without a deadline now account for quiet hours, and feasibility includes the chat's active wake-spacing window before quiet hours. A wake whose first possible fire is at or after expiry is refused; receipts report the holds.
- The bundled skill tells the agent to set `owner_asked: true` when your current message asks for a one-time reminder, never for its own follow-ups, and to repeat the receipt.

## 0.1.14 — 2026-10-14

- **The agent can tell you when a wake will really arrive (#56).** Arming, updating or resuming a wake now returns a one-line `receipt`, at most 240 characters. It names the owner-silence duration and describes a watcher deadline as a one-time "nothing happened" fallback. It covers when the wake fires; whether quiet hours will hold it and until when; whether the unanswered mute will hold or drop it; the spacing between wakes; when it expires; and whether a reply cancels it. Long receipts end at a sentence boundary where possible, with an ellipsis. The bundled skill tells the agent to repeat the receipt instead of promising its own timing. A proposed wake reads "awaiting /pulse ok", never "armed". `/pulse add`, `/pulse ok` and `/pulse resume` print the same line. Before, an agent could say "fires in 3 minutes" for a reminder that quiet hours would hold until 08:00.
- **A wake that could never fire is refused (#56).** A reminder due after its own expiry was accepted, then expired silently. For example, "in 30 days" against the 14-day maximum. Owner-silence waits must fit before expiry, and a probe's next check must fit when it has no deadline. Quiet hours count at the real dispatch time for one-time wakes and watcher deadlines; a timed quiet override chains into the default quiet hours if they are still active when it ends. Only probe and event watchers accept `deadline`. A one-shot in the past outside the catch-up window is refused. On create, a default lifetime stretches to fit, up to your maximum; the clamp reports the stored expiry. Existing wakes keep their expiry, and an edit past it is refused with a hint to set `until.expires` only when an extension can help; the maximum-lifetime reason takes priority otherwise. A timed resume that cannot fit ends the paused wake with one notice.
- Resuming a paused wake keeps its stored deadline instead of re-reading a relative one ("in 2h") from the moment of resume, the same rule v0.1.11 applied to updates.

## 0.1.13 — 2026-10-14

- **A reminder you ask for in chat fires like your own (#55).** When you said "remind me at 4" in chat, the agent armed the reminder as its own follow-up, so after two unanswered messages, or at a daily cap, it was dropped. Only `/pulse add` reminders were safe. Now a one-time reminder the agent arms because you asked in your current message (it marks the call `owner_asked`) bypasses the unanswered mute and both daily caps. HeartBeat 2.0 checks that the turn really carries your message; a reminder the agent sets on its own, or arms from a wake turn, keeps the agent's limits. A later agent edit or resume without a new request from you removes the exemption. Quiet hours, spacing and expiry still apply.
- The wake text's counter now reads "wake messages today" instead of "unprompted messages today", and the matching setting is labelled "Wake messages per day".

## 0.1.12 — 2026-10-13

- A one-time wake that comes due while you have turned HeartBeat 2.0 off for the chat (`/pulse off`, or the agent's `pulse off` when you ask it to stop) is listed as cancelled (`session_off`), not as failed. It still never runs; recurring wakes stay armed and resume after `/pulse on` (#41).

## 0.1.11 — 2026-10-13

- **Wake replies lead with the result.** When a wake is set to notify you, the agent is now told to lead with what it found, to not describe what it checked or looked up, and that `notify` must be set to true or false. In a live-model bench, wake replies with nothing to report that opened by describing the check went from 3 of 3 to 1 of 3 (read by hand; 0 of 3 by the bench's pattern). Silent wakes and delivered results were unchanged.
- **Moving a wake's deadline or marking it urgent counts as an agent edit (#43).** Before, an agent could change either on a wake you armed, and the wake kept its exemption from the unanswered mute. A `/pulse watch` conversion that sets a deadline still stays yours. Title and reason changes stay cosmetic.
- **An update that doesn't change a wake's trigger keeps its deadline.** Before, any later update, even a title change, re-read a relative deadline such as "in 1h" and quietly pushed it out.

## 0.1.10 — 2026-10-13

- Owner messages are recognised by Hermes' own row id (`message_uid`) instead of by their text (#16). Before, when Hermes rewrote history inside a turn (compaction, merged consecutive messages, task-list snapshots), heartbeat2 could count an old owner message again. That reset the unanswered mute, cancelled owner-reply wakes and suppressed the silence check-in. It could also miss a new message that repeated an earlier one word for word. A row that Hermes has not stored yet (the current message, a fresh steer) keeps the text match until Hermes assigns its id. Platforms without platform message ids, such as Signal and SimpleX, benefit most.

## 0.1.9 — 2026-10-13

- A watcher you ask the agent to set up with `/pulse watch` stays yours. When the agent turns your paused wake into a watcher (a new trigger or schedule only), the unanswered mute no longer holds it. Before, the conversion counted as an agent edit, so your watcher waited for a reply you had no reason to send.
- When the agent edits a wake you armed (its trigger, timing or note), the wake gets the agent's limits: the 55-minute floor for timers without a watcher, and the cache-edge snap. The floor also moves the occurrence that was already scheduled at your faster pace; a wake anchored to a time of day moves to its first anchor slot past the floor. Before, an edited wake kept your 15-minute floor while already losing your mute exemption.

## 0.1.8 — 2026-10-13

- After a restart, a busy flag left by the previous gateway process is always cleared, even when the system clock moved backwards. Before, a flag that looked newer than the restart could block wakes into that chat for up to 5 hours, and a clock step back could clear the busy flag of a turn this process was still running. Busy flags now record which process set them, and a plugin runtime that unloads gives up its flags (#22).

## 0.1.7 — 2026-10-13

- The cache line in `/pulse add` and pulse tool results shows minutes rounded to 0.1 (`9.8m`, `2m`) instead of raw floats such as `9.811217749118805m` (#36).

## 0.1.6 — 2026-10-13

- On platforms without message ids (Signal, SimpleX), an owner message is no longer counted a second time when Hermes appends its task list to it after a context compaction. The second count marked a silent wake as answered, so its text was shown (#33).

## 0.1.5 — 2026-10-13

- Eight numeric settings have upper bounds (ledger history 100 years, wake lifetime 10 years, interval floors and slowed intervals one year, watcher floor one week, slow-down multiplier 100). A larger value is reported by `/pulse status` and ignored, instead of crashing every tick.
- The E2E `/stop` cell names the upstream Telegram duplicate-`/stop` wedge, NousResearch/hermes-agent#137545.

## 0.1.4 — 2026-10-13

- At start a rejected setting falls back to its default; on a live change it keeps its last good value, and your other changes still apply. `/pulse status` and pulse tool results name the ignored setting.
- Explain the error threshold, source switches and ledger retention in the Settings form.
- Hold pending watcher matches through a governor pause and release them after keep, slow or resume.
- Preserve busy flags for turns started in this process when restart recovery runs.
- Use the tool's cache labels on owner commands and governor cards; when-silent check-ins show TTL and last touch without warm/cold claims.
- Count a crash-resumed wake turn's tokens and estimated cost on the wake and the daily ledger. It still never counts as a fire or delivery.
- Keep the provider's full base URL in cache routes (without userinfo, query or fragment), so custom endpoints that declare prompt caching get the TTL Hermes uses. Host-only routes stored by earlier versions still resolve.
- Correct command-watcher documentation: the allowlisted environment does not pass proxy or custom-CA variables yet.

## 0.1.3 — 2026-10-13

- Silence crash-resumed wake replays, including a replay that arrives before restart recovery runs, and reject stale responses. Each replay counts as a model turn toward the daily cap, never as a fire or delivery. Only an admitted owner message (not a bot or unauthorized sender) marks a resumed turn as the owner's.
- Revoke owner-wake privileges when agent tools edit lifetime limits (expiry, max fires, owner-reply cancellation) or babysit.
- Correct empty-usage accounting (known output tokens still count), call-route pricing TTL, transactional learned routes, owner first-wake cache age, and failed probe CAS handling.
- Provider-exhaustion settlement (#27) remains blocked upstream; its strict expected failure is unchanged.

## 0.1.2 — 2026-10-13

- Agent watchers hold and merge under unanswered mute; all watchers hold at daily caps until capacity frees. Wakes you armed bypass mute, and your unedited one-shot reminders bypass daily caps. Agent edits revoke that exemption; the built-in check-in's trigger is Settings-owned. Held expiry and the last ten occurrences are visible in `/pulse why`.
- Count probe checks separately from gate skips, missing verdicts, model turns (refunding only zero-call provider failures), and cache reads/writes with price estimates.
- Cache-aware agent timing and governor backoff preserve warm intervals; the default agent timer floor is 55 minutes. Owner timing stays explicit.

**Upgrade:** restart the gateway right after updating, before opening other Hermes sessions on that profile. Downgrading to an earlier version needs the profile's `plugin-data/heartbeat2` folder removed; this discards stored wakes and history. v0.1.0 and v0.1.1 cannot read the migrated database.

## 0.1.1 — 2026-10-13

- Command watchers sanitize an allowlisted environment with Hermes' helper,
  never pass GH_TOKEN/GITHUB_TOKEN, and refuse gh output-shaping flags
  (`--jq`/`-q`, `--template`/`-t`, including attached and bundled spellings).
- URL watchers reuse Hermes URL safety: cloud metadata is always blocked;
  private/local addresses require `url_allow_private` (default false). Every
  hop checks every resolved address at connect time and dials a vetted IP.
- File watchers honor Hermes read blocks at arm/update, before each open and
  after rotation, and reject device/inode changes between stat and open.
- Pool probes and URL workers retain the watcher's profile home scope.

**Upgrade:** existing watchers using `--jq`/`--template`, a private URL or a
blocked path will error and then pause after 5 errors (the default). Re-arm them
with an allowed command/path, or enable `url_allow_private` for private URLs.
Cloud metadata, including the whole IPv4 link-local range 169.254.0.0/16,
remains blocked with that setting enabled.

gh watchers that authenticated only through `GH_TOKEN`/`GITHUB_TOKEN` in the
gateway environment stop authenticating: run `gh auth login` (hosts.yml or
keyring) for the gateway's user before upgrading. Command watchers also no longer
inherit proxy, custom-CA or D-Bus variables (`HTTPS_PROXY`, `SSL_CERT_FILE`,
`DBUS_SESSION_BUS_ADDRESS`). The command watcher's allowlisted environment
does not pass proxy or custom-CA variables yet; gh has no config workaround for them.

## 0.1.0 — 2026-10-12

First release. Requires Hermes ≥ 0.21.6. Delivers to messaging-gateway DMs.

**Wakes and watchers, in the same chat, on the same model**
- You arm them with `/pulse`; the agent arms them with its `pulse` tool. Kinds:
  - time: `at`, `every`, `cron`, `self`;
  - silence: `when silent` and the built-in check-in, which is off by default;
  - watchers: `file`, `process`, `url`, read-only `command`;
  - Hermes events: kanban, subagent, API error, reactions and edits.
- A watcher records its first check as a starting point and calls the model only when something changes. Any watcher can carry a deadline.
- The agent answers each wake with `pulse respond {outcome, notify, summary}`. `notify=false` keeps the final reply out of the chat, and the model never types a sentinel.

**Reliability**
- The schedule and every fire are durable SQLite claims, using compare-and-set, an attempt marker and refunds.
- One poller runs per profile, guarded by a file lock. Restart reconciliation collapses missed fires into one.
- A turn that started but never finished is recorded as interrupted and never re-run.
- Wakes follow compaction. `/new`, or a switch to another conversation, stops the old conversation's wakes and tells you once.
- Provider outages back off every wake (5 min → 15 min → 1 h → 4 h) until a model call succeeds. A retryable error that Hermes recovers from does not cost the wake.

**Guardrails you own** (all of them are settings in Settings ▸ Plugins)
- Quiet hours, with per-chat overrides and `quiet default`.
- Daily caps on wake turns and on messages.
- A mute after unanswered messages. It covers agent wakes and check-ins; your own wakes still fire.
- Repeat floors, wake spacing, lifetimes, active-item caps, re-arm depth and DM-only delivery.
- Each of your messages counts once as a reply, including one you send while the agent is busy. Hermes' machine turns (background notices, `/loop`, `/goal` continuations, core heartbeat ticks, replays) never count. If you redirect or steer into a running wake turn, that turn is not silenced.
- A no-op governor slows down a wake that keeps finding nothing, suggests a watcher, then pauses it and asks you once.

**Security**
- Command watchers run allowlisted argv prefixes with no shell and no terminal. Output, config, editor, browser and mutating flags and verbs are refused, and the process group is killed after 30 s.
- URL watchers refuse credentials in the URL and send no cookies, auth headers or proxy settings. They have a 10 s hard deadline and a 256 KB cap.
- Watcher regexes run in a separate process with a 5 s deadline, so a pathological pattern cannot freeze the gateway.

**Proof**
- 714 unit tests on Ubuntu and macOS (Python 3.11, 3.13, 3.14), and a real-loader integration test against Hermes v0.21.6 and a pinned main commit.
- A deterministic 23-scenario benchmark of heartbeat-1.0 failure classes, with a mutant test that keeps the benchmark gate honest.
- Live proof on one Telegram DM (GLM-5.3) covered:
  - a delivered follow-up;
  - a silent verdict;
  - surviving a gateway restart;
  - a quiet-hours hold;
  - the no-op governor pausing a wake;
  - an agent-armed file watcher matching its line (its delivery was held by the unanswered mute, as designed; delivery of an agent-armed watcher was proven live on v0.1.12).

**Known issues**: see the README. In brief:
- A wake that fails at the provider shows Hermes's own failure notice (NousResearch/hermes-agent#136749).
- Some platforms show tool progress on silent wakes (#136825).
- Memory providers see wake text as a user turn (#130622).
