# Security and data handling

Please report vulnerabilities privately: [open a security advisory](https://github.com/electricsheephq/heartbeat2/security/advisories/new).
Do not put security problems in public issues.

We aim to acknowledge reports within 3 business days and to share a decision or fix plan within 14 days.

## Security report scope

- Wakes or messages sent outside the invoking gateway chat, to a disallowed recipient, or without the required consent.
- One profile's schedules, notes or other plugin data exposed to another profile.
- Credentials or secrets exposed through the plugin.

## Out of scope

- Hermes core gateway bugs: report them to [Hermes Agent upstream](https://github.com/NousResearch/hermes-agent/security).

Disclosure — wakes and watchers run full turns on the conversation's own model,
billed like any message; command probes run allowlisted read-only commands without
an approval prompt; url probes make GET requests you configured; state stays in the
profile's plugin-data; no telemetry.

The argv guard is not a sandbox: allowlisted programs and local configuration
must be trusted and read-only. Model wake turns retain the conversation's tools
and permissions. GET requests include the configured URL, including its query;
URL userinfo, cookies, Authorization headers and ambient proxies are refused or
unused by the probe. Command probes use Hermes' sanitizer on an allowlisted
environment, without provider, bot or GitHub tokens unless the owner names
one for an allowed command in probe_command_env; gh uses its own hosts.yml
or keyring. URL probes always block cloud metadata and block private/local
addresses unless url_allow_private is enabled, checking each hop at connect
time. File probes honor Hermes read blocks at arm/update and every check,
including rotation. Helpers run in the watcher's profile scope. Existing git/gh
credentials and remote configuration can be used by command probes.
gh -R HOST/... and git ls-remote <url> can reach any host the machine can reach.
The plugin adds no telemetry; Hermes, model providers
and configured endpoints retain their own data handling.

These same disclosure and exception paragraphs appear in README and the manifest.

## Boundaries

- The immutable session key comes from the invoking gateway, never from tool
  parameters. `/pulse` reads and changes only that session's items. Unknown IDs
  in another session do not reveal the note or permit mutation.
- With the default `dm_only=true`, a Telegram grant covers one group or forum
  topic, including General as a separate topic. A human sender on Hermes's
  Telegram `group_allow_admin_from` list must send `/pulse allow here` or
  `/pulse revoke here` through slash dispatch in that chat. Grant commands
  are refused from bots, injected events, agents, DMs and app sessions.
  Telegram's slash admission treats an admin's forwarded command as their own.
  The grant records the admin role without retaining the sender's ID. An
  authorized revoke records the Telegram message ID to reject earlier commands
  and edits, even if the chat is already off.
- In a granted chat, people Hermes admits can arm wakes and watchers through
  the agent and count as the owner for HeartBeat
  ([#312](https://github.com/electricsheephq/heartbeat2/issues/312)). With the
  group admin list set, Hermes limits `/pulse` commands, including turning on
  own time and paid keep-warm, to group admins unless the operator allows
  `pulse` for users. Revocation cancels pending and queued work and clears
  both opt-ins. An already-started
  reply may finish. Telegram may reject a topic at delivery, in which case
  Hermes can retry in the main chat. Turning `dm_only=false` permits recognized
  gateway groups globally. CLI, API server and cron arming are refused.
- Core consent is `plugins.entries.heartbeat2.allow_gateway_injection: true`,
  outside `settings`. Agent tools cannot write settings or specify destinations.
- File probes may read configured local files; relative paths resolve against
  the pinned profile home. Regex matching inspects appended complete lines only,
  with an EOF baseline and truncation/rotation handling. Hermes'
  `agent.file_safety.get_read_block_error` checks the absolute path at arm/update,
  before every open and again after rotation. Import/check failures refuse the
  watcher. The opened file's device/inode must match its pre-open stat.
- Process probes lazily use psutil and compare PID create-time to avoid reuse.
- URL probes allow only HTTP/HTTPS (including redirects), reject URL userinfo,
  disable ambient proxies, use a 10 s total monotonic deadline (remaining socket
  timeout on each read and redirect), and read at most 256 KB plus one
  overflow-detection byte. Hermes' `tools.url_safety` enforces the cloud-metadata
  floor always. Private/local targets are refused unless `url_allow_private=true` (IPv4 link-local 169.254.0.0/16 stays blocked even then, because Hermes classifies the whole range as cloud metadata)
  (default false), independent of Hermes' global private-URL toggle. Initial and
  redirected URLs are checked before connecting; every DNS answer is classified
  at connect time and only a vetted IP is dialed. HTTPS still verifies the
  original hostname. Arm/update checks do no DNS. Missing helpers refuse URL
  watchers; these checks do not provide an OS network isolation boundary.
- Command prefixes match full argv tokens against `probe_commands`. Empty
  allowlists disable them. No shell, no stdin or controlling tty, 30-second total deadline;
  profile home is the default cwd unless a cwd was recorded. The conservative
  guard rejects shell operators, output/code/config/helper/browser flags and
  common mutating verbs, including gh `--jq`/`-q` and `--template`/`-t`.
  Pager variables are set to `cat`; optional git locks
  are disabled. This cannot detect hidden effects in binaries, wrappers, Git
  helpers/hooks, executable lookup or remote services.
  Configure only trusted observers. Git/GH/credential-manager prompts are disabled.
  Capture is bounded while reading to 256 KB plus one overflow-detection byte.
  Timeout or overflow kills the entire process group, including descendants that
  remain in it. Deliberately detached processes remain outside that guarantee.
- `probe_command_env` is the owner's only route for a secret into a command
  watcher: rules `<allowed command> = NAME, NAME`, separated by `;`. A rule applies
  to the longest `probe_commands` entry that admits the watcher's argv, and only
  the named variables are copied from Hermes' environment into the child. Names
  that change how a program runs (PATH, HOME, USER, LOGNAME, SHELL, LANG, TMPDIR,
  IFS, ENV, BASH_ENV, LD_*, DYLD_*, PYTHON*, HERMES_*, LC_*) and malformed rules
  are refused when settings load, as is a rule whose program (or `{python}`
  script) is a relative path, since that resolves in the watcher's cwd, which
  the agent chooses. Other variables that change how a program runs (such as
  GIT_SSH_COMMAND or NODE_OPTIONS) are not refused: name only what the command
  needs. A setting refused when it first loads stays blank, so nothing is granted.
  The agent cannot set it. Values are never logged
  or shown, but the command's output still reaches the agent, and the agent still
  chooses the arguments after the allowed command and the watcher's working
  directory. Grant a secret only to a command that does not print it, cannot be
  pointed at another host, and does not read configuration or code from its
  working directory (git and npm do: a repository's config can run its own
  helpers). A bare program name is looked up on Hermes' PATH, which should hold
  no relative entries.
- A `{python}` program token matches allowlist entries literally and resolves to
  the Python running Hermes only when the command runs. The next word in such an
  entry must be the script: with nothing or an option (such as `-I` or `-X`) after
  `{python}`, the entry allows nothing.
- Command environments start with only PATH, HOME, USER, LOGNAME, LANG, LC_*,
  TMPDIR, SSH_AUTH_SOCK, XDG_CONFIG_HOME, GH_CONFIG_DIR and GH_HOST. Hermes'
  `tools.environments.local.hermes_subprocess_env(inherit_credentials=False,
  base_env=allowlisted)` sanitizes that base; import/call failures use the same
  allowlisted base. Pager and no-prompt variables are applied last. No credential is passed
  unless the owner names it for that command in `probe_command_env` (above):
  by default GH_TOKEN and GITHUB_TOKEN are not passed, and gh authenticates
  through its own hosts.yml or keyring. Proxy, custom-CA and D-Bus
  variables are not part of the allowlisted base. The command watcher's
  allowlisted environment does not pass proxy or custom-CA variables yet, unless
  the owner grants them in `probe_command_env`.
- Pool probes enter the wake's pinned Hermes home scope; the URL worker copies
  that context. Child HOME handling, adapter secrets, URL configuration and file
  blocks therefore use the wake's profile rather than the launch profile.
- The default allowlist still permits `gh -R HOST/...` and `git ls-remote <url>`
  to dial any host the machine can reach. This exception is unchanged in v0.1.1.

- Command JSON must contain exactly `fire`, `message`, `state`, with boolean
  fire, string message and serializable JSON state. Stored wrapper state is
  ≤16 KB; it commits only on a successful fire. Change/JSON nonzero exits and
  I/O/parse/timeout errors are errors, never changes. Success/failure modes
  intentionally interpret the configured exit condition as a signal.
- Fingerprints are hashes, but notes, scratch, event payloads, summaries and
  JSON observer state are stored as plaintext in SQLite WAL under
  `<profile>/plugin-data/heartbeat2/pulse.db`. Hermes filesystem permissions,
  backups and host access govern confidentiality. There is no encryption or
  independent OS permission boundary supplied by this plugin.

## Model and delivery

A wake is a normal model turn in that conversation, billed like one; its size
is your conversation's context size. `/pulse ledger` and `/pulse status` show
warm/cold wake counts and estimated cost when priced, or in/cached/written/out
tokens, to track the running cost. These estimates are not a monetary bill.

HeartBeat records the Hermes admin who set each platform's fallback and
rechecks their admin membership before posting or showing a cross-chat refusal
through `/pulse why`. HeartBeat drops a removed admin's fallback route, queue
and reply copies at the next post attempt. `pulse.db` keeps plaintext copies of
eligible one-to-one replies from that admin's own chats. Reply copies expire
after 24 hours.
The next cleanup pass deletes the expired row while the gateway serves the
profile.
Full replies can go to the setter's proven one-to-one DM, including a Telegram
private topic in that DM. Refusals from allowed groups and topics and notices
sent to groups carry the source chat name and wake title. Other people's DMs
stay in their own wake history.

HeartBeat removes the copy after confirmed original delivery, a confirmed
fallback delivery, or clearing or replacing the fallback. The queued reply or
notice waits for the owner's next message in the fallback chat.

External payloads are fenced as untrusted data and bounded; this reduces prompt
confusion, but cannot guarantee that a full model turn follows every instruction.
A structured `pulse respond` with notify=false yields exactly `[SILENT]`; missing
respond also defaults to silence. Hermes response trailers can break the final
exact-marker match after transformation. Never treat fake-injector acceptance
as proof of delivery. Enabled/settings/source gates, the daily wake-turn cap, the
optional daily priced-spend limit (checked before each of the agent's own turns, not
a hard ceiling on a turn already running; unpriced calls don't count toward it, even
when the provider bills them), per-role turn budgets, busy checks, estop
and the idle governor bound the engine's work and spend. Quiet hours, the daily message cap and
the unanswered mute bound what reaches the owner: during them the agent's own
recurring work and roles still run, silently, and their messages are not delivered.
Its own one-time wakes do the same, except that quiet hours make them wait.
A watcher the agent arms because the owner asked for it in their own message is not
held by the unanswered mute; quiet hours and the daily message cap still hold it.
A gate runs no turn of its own. Its linked role keeps the usual caps, and gate messages are untrusted input.
The optional `sleep_after_days` (off by default) goes further: once the owner has
written nothing in a chat for that many days, the agent's own work there, roles and
own time included, runs no turn until the owner writes again. The owner's own wakes
(unless the agent has edited them), one-time reminders and watchers the owner asked
for still run, and so does a report-back of those watchers' held results. Recurring
reminders the agent arms for the owner and the built-in check-in sleep too.
Roles and own-time turns are full model turns with the conversation's normal tools;
turn them on only in conversations whose tools you are happy to have run on their
own.

A span opens only in the chat's own-time wake or a turn with current owner evidence.
Goal turns, heartbeat turns and app backends cannot open spans. HeartBeat limits
their window, turn count and daily count and checks model-turn headroom at open.
Each turn still goes through the normal dispatch, consent and spend checks.
The owner's minimum interval and wake spacing apply within the span. The agent
floor and governor backoff apply to the ordinary own-time schedule.

### Own-time bridge

The bridge is profile-wide. Every chat starts unmarked. Both `/pulse private here` and `/pulse private off here` require the same enabled Hermes admin list. In a messaging DM, an admitted human must belong to the enabled `allow_admin_from` list. When DM gating is off, any member of that platform's enabled `group_allow_admin_from` list can mark their own DM private, and that DM then receives the profile's bridge. Telegram groups and topics use the existing ingress, actor and enabled group admin checks. A group grant by itself leaves the chat unmarked, and revoking it clears the mark. Local Desktop and TUI chats stay unmarked (#319).

HeartBeat attaches bridge text to valid own-time wake turns in marked chats. Postcards can also reach eligible owner turns in any marked chat of the profile. In a Telegram group or topic, what makes the chat private is the owner's word that nobody else is in the group: `/pulse private here` only explains the risk there, and `/pulse private here alone` turns it on (#330). HeartBeat can't check that. It can't see who reads the group, and Hermes drops, buffers or queues some messages before a plugin sees them, for example messages that don't address the bot. As a best-effort extra, HeartBeat turns private mode off when it sees a message from anyone who isn't on Hermes' enabled group admin list, or whose sender can't be checked. Messages from other bots don't count, even if a bot relays what people write. An agent that already has a session in that chat is told on the next turn that someone's message starts there, which can be the other person's own turn, so check `/pulse status`: it says why. If the topic itself is deleted while the agent is answering, Hermes sends that reply to the group's General topic. Text already in the session's history stays there, where later turns can replay it. Private groups need Hermes v1.0.2 or later, because older versions can join two members' messages into one turn. Groups marked in 0.6.0 or 0.6.1 need the new command. Both paths require a string current user row and string hook input. Hermes carries this context in `api_content`, where later turns in the same session can replay it. HeartBeat keeps it out of wake text, status, desk, logs and other operational views. Carried-over gateway steers, stall notices and selected held reports with outcome `blocked` or `needs_attention` suppress postcard delivery. An idle gateway `/steer`, a message queued behind a wake, and a carried-over local steer have ordinary owner-turn provenance. Local Desktop and TUI chats stay ineligible while private marking is unavailable.

Pointer checks read workspace metadata under the same confinement as own-time note files. The pointer check skips paths matched by the playbox setting, and the own-time note lists those paths without opening them or reading their metadata. The pointer check matches path spelling after expanding `~` and normalizing case and `..`. A symlinked alias of a playbox folder can escape that spelling check, so the pointer check may report a file exists there without reading it. `bridge op=import` uses the confined reader to read only the file the agent names, including a file inside the playbox, and leaves it for its owner to manage.

Hermes includes `api_content` in JSON/JSONL session exports and the raw Desktop session API. A memory provider that receives full message rows may see it. The agent's `set` and `tuck` tool-call arguments and bridge `list` results appear in its transcript, including Desktop technical mode, and the model may repeat text in a reply. Full `hermes backup` and named-profile exports include the plaintext `pulse.db`. Quick snapshots and default-profile exports omit that database. Turning private mode off stops new bridge and postcard access in that chat. Copies already in Hermes session data and backups follow their existing retention.
`/pulse span`, `/pulse status` and `/pulse why` show span timing and counts.
A deadline reports that nothing happened; it does not assert success.
Hermes may auto-resume a wake turn interrupted by a crash; heartbeat2 keeps the
replay silent, never counts it as a fire or delivery, and counts it as a model
turn toward the daily cap.

## Reporting

Report a suspected vulnerability privately to the repository maintainers through
GitHub's private vulnerability reporting when available. If unavailable, request
an alternate private channel without posting exploit details or credentials in
public issues. Include a minimal sanitized reproduction, version and affected
boundary. This plugin is maintained on a best-effort basis and has no promised security response SLA.

A wake turn that fails at the provider shows Hermes's own failure notice; HeartBeat backs off until the provider recovers. Provider-error hooks retain only a bounded class, never the request, response or error message.
