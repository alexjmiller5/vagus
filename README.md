# Vagus

Arm a wake when a coding agent is blocked. The local worker saves the wait, checks its trigger and, when it fires, has Axon deliver a message to the same native conversation.

Install with Nix or import `homeManagerModules.default` and set `services.vagus.enable = true`. Home Manager starts a supervised login worker on macOS. On other systems, supervise `vagus worker` as a user service. Sign in through the native CLI for any integration you use, such as Codex or `gh`.

Vagus also runs time rules kept in Soma: at a set time, or when a task reaches its due date, it asks Axon to tell the task's agent or start one. See [Rules](#rules).

Vagus needs Axon's `axon` command on the `PATH` of the worker and of the agents: Axon owns putting text into a conversation, starting agents and managing Rex tabs.

```sh
vagus cmd 'test -f /tmp/example-ready' --say 'Continue the import'
vagus gh-run owner/repo 1234
vagus laptop laptop.example.test
vagus status --mine
vagus ack WAKE_ID
```

| Trigger | Fires when |
| --- | --- |
| `laptop [host]` | the host answers SSH |
| `unlock` | the configured unlock check succeeds |
| `mini-screen` | this Mac's screen is unlocked |
| `disk [GB]` | that much disk is free (default 15) |
| `gh-run <owner/repo> <run id>` | the GitHub Actions run finished |
| `cmd "<shell command>"` | the command exits 0 |

`--say TEXT` replaces the default message, `--every SECONDS` and `--for HOURS` set the check interval and the deadline, `--resume` asks Codex to resume the thread, `--keep-open` holds the tab. `vagus cancel WAKE_ID` stops a wake, `vagus transfer WAKE_ID --from-agent AGENT --from-session ID` moves an unsent wake to the calling conversation, and `vagus doctor` adds leftover logs to the status list. `vagus watch-disk [GiB]` keeps a Codex conversation informed about low disk space until its Rex block closes.

Wake records default to `$XDG_STATE_HOME/vagus` or `~/.local/state/vagus`. Keep the same state directory when changing how Vagus is installed.

## One list for every Mac

By default each Mac keeps its own wakes in files. With [Soma](https://github.com/alexjmiller5/soma) installed, set `VAGUS_SOMA_COMMAND` and the wakes are rows of its `wakes` table in place of those files:

- Every Mac sees the same list in `vagus status`, with the Mac that hosts each wake. Any app that shows Soma tables shows the wakes too.
- A Mac's worker checks and delivers the wakes of the conversations it hosts. It notices a change made in the table within 15 seconds. Setting a wake's `phase` to `cancelled`, or deleting its row, stops it.
- A conversation resumed on another Mac brings its open wakes along. A wake cannot follow a conversation that exists on no other Mac.
- Vagus writes to the local Soma replica, so wakes work offline and need no credential of their own. Soma syncs them.
- Only real changes are saved: armed, fired, delivered, handled, a new error. Check times, retry counts and the caller's environment stay in `local/` under the state directory of the Mac that hosts the wake. If they are lost, the wake is checked at once with the worker's environment.

The session-bound disk watch stays in local files either way.

Create the table once with `vagus create-table`, let Soma sync it, then set for both the CLI and the worker (the Home Manager module's `environment` option does this):

- `VAGUS_SOMA_COMMAND`: a JSON argument array that runs Soma, such as `["soma"]`.
- `VAGUS_HOST`: this Mac's name in the list. The default is its host name.

A worker that starts with the command set moves the wakes saved in this Mac's files into Soma and keeps the files in `migrated/` under the state directory. `vagus migrate` does the same by hand.

## Rules

A rule is an Active row of Soma's `triggers` table whose `source` is `schedule` or `due-date`. Vagus only senses the time; every result goes to `axon route`. Editing a rule is editing its row, and needs `VAGUS_SOMA_COMMAND`.

The row's `filter` is a list of words separated by spaces, in any order:

| Word | Meaning |
| --- | --- |
| `HH:MM` | the local time of day (required) |
| `mon,wed,fri` | weekdays, any of `mon` `tue` `wed` `thu` `fri` `sat` `sun`; the default is every day (`schedule` only) |
| `Area/City` | an IANA time zone |
| `YYYY-MM-DD` | the earliest due date the rule handles (required for `due-date`, ignored by `schedule`) |

Any other word makes the row invalid. A rule without a zone uses the first line printed by `VAGUS_ZONE_COMMAND` when that is set, and otherwise the zone of the Mac that runs the rules. If the zone command fails or prints no valid zone, the rule is held for that pass and the worker logs it.

- `schedule` needs exactly one of `task_id` and `template_id`. At its time on an allowed weekday it runs `axon route TASK_ID --key rule-ROW_ID-OCCURRENCE --say TEXT`, or `axon route --template TEMPLATE_ID ...` to have a task made from the template. `OCCURRENCE` is the time in UTC as `YYYYMMDDTHHMM`. A rule that could not run at its time still fires up to 15 minutes late, then waits for its next time. A time of day that a clock change skips does not fire that day.
- `due-date` hands over every task that is `To Do` in the `AI` lane, has no `dispatch` and no `agent_sessions`, and whose `due_date` lies between the filter's date and today: `axon route TASK_ID --key due-TASK_ID-DUE_DAY --say TEXT`. Today starts at the rule's `HH:MM`, not at midnight. A `due_date` with a time waits for that time; without an offset it is in the rule's zone. Each task is handed over once for a due date, and again when its due date changes.

A hand-over counts when Axon exits 0; anything else is tried again on the next pass. A row that cannot be used (a bad filter, no target) is logged with its ID and skipped. An ID that starts with a dash is never put on a command line, so such a task or template is not handed over.

`vagus rules` runs one pass and prints a line for each rule that handed something over. A worker runs a pass once a minute when its environment has `VAGUS_RULES=1` and `VAGUS_SOMA_COMMAND`. Set `VAGUS_RULES=1` on one Mac only. What each rule handed over is kept in `rules/` under the state directory of that Mac.

## Delivery and Rex tabs

Vagus calls Axon through these commands and never the other way round:

- `axon deliver AGENT SESSION --say TEXT --id WAKE_ID [--cwd DIR] [--resume]` sends a ready wake. Exit 0 marks the wake queued. Exit 75 means the conversation is busy and nothing was sent: the wake stays ready and the worker tries again after 15 and 30 seconds, then once a minute. Exit 4 means the conversation cannot be resumed: see `axon route` below. Any other exit marks the wake uncertain with Axon's reason, and it is never sent again.
- `axon route --conversation AGENT SESSION --key wake-WAKE_ID --say TEXT` hands over the message of a wake whose conversation is gone: Axon gives it to the open task that lists the conversation, or drops it when there is none. The wake is then `rerouted`. If Axon refuses, for example on a Mac without its daemon, the wake is uncertain.
- `axon route TASK_ID --key KEY --say TEXT` and `axon route --template TEMPLATE_ID --key KEY --say TEXT` hand over what a rule found: Axon tells the task's agent or starts one, for a template after making the task.
- `axon waiting AGENT SESSION --source vagus [--kind TRIGGER]... [--keep-open]`, or `--clear`, tells Axon what the conversation still waits on. Vagus sends it on arm, ack, cancel, fire, timeout and transfer, and again for every waiting conversation when the worker starts. If the call fails, Vagus prints one warning line and the wake carries on.

Axon closes a Claude tab that has waited long enough and reopens the conversation when its wake fires. Arm with `--keep-open` to hold the tab. The turn hooks, the Rex tab helpers and the close timer are Axon's and are documented there.

A delivered or uncertain wake that nobody acknowledged for a day is marked `cleared` once its work is closed. `VAGUS_DONE_CHECK` decides that: the worker runs it hourly with the agent and session as `$1` and `$2`, and exit 0 means nothing is open. Without it these wakes stay listed.

Claude and Pi wakes can only be armed inside a Rex pane (`REX_BLOCK`); Codex wakes need its thread ID.

## A resumed conversation

`vagus resume-context` prints what a conversation that just started or resumed should know: the wakes whose delivery to it is uncertain. With Soma it first brings the conversation's open wakes to this Mac. It prints nothing when there is nothing to say. Register it on `SessionStart` for Claude and Codex. Pi loads `share/vagus/pi/vagus.ts` from the package as an extension, which adds the same text to the first prompt of a session (the Home Manager option `services.vagus.piExtension` is its path).

## Integration settings

- `VAGUS_LAPTOP_HOST` supplies a default SSH host for `laptop`.
- `VAGUS_UNLOCK_CHECK` is a local command whose exit status is zero when unlocked.
- `VAGUS_DONE_CHECK` is a local command, given an agent and session, whose exit status is zero when that conversation has no open work.
- `VAGUS_TRIGGER_ALIASES` maps extra trigger names to the built-in ones as a JSON object, such as `{"op-unlock": "unlock"}`.
- `VAGUS_AXON_COMMAND` is a JSON argument array that runs Axon. The default is `["axon"]`.
- `VAGUS_REX_OWNER_COMMAND` accepts a JSON argument array for a Rex disk-watch ownership adapter.
- `VAGUS_RULES` set to `1` makes this Mac's worker run the rules.
- `VAGUS_ZONE_COMMAND` is a JSON argument array whose first output line is the time zone of rules that name none.
- `VAGUS_STATE_DIR` replaces the state directory.

Run `just test` for the Python, Pi and service suites.
