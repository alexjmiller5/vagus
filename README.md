# Vagus

Arm a wake when a coding agent is blocked. The local worker saves the wait, checks its trigger and, when it fires, has Axon deliver a message to the same native conversation.

Install with Nix or import `homeManagerModules.default` and set `services.vagus.enable = true`. Home Manager starts a supervised login worker on macOS. On other systems, supervise `vagus worker` as a user service. Sign in through the native CLI for any integration you use, such as Codex or `gh`.

Vagus needs Axon's `axon` command on the `PATH` of the worker and of the agents: Axon owns putting text into a conversation and managing its Rex tab.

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

`--say TEXT` replaces the default message, `--every SECONDS` and `--for HOURS` set the check interval and the deadline, `--resume` asks Codex to resume the thread, `--keep-open` holds the tab. `vagus cancel WAKE_ID` stops a wake, `vagus transfer WAKE_ID --from-agent AGENT --from-session ID` moves an unsent wake to the calling conversation, and `vagus doctor` adds leftover logs and each Mac's last contact to the status list. `vagus watch-disk [GiB]` keeps a Codex conversation informed about low disk space until its Rex block closes.

Wake records default to `$XDG_STATE_HOME/vagus` or `~/.local/state/vagus`. Keep the same state directory when changing how Vagus is installed.

## One list for every Mac

By default each Mac keeps its own wakes in files. Set `VAGUS_URL` and the wakes are kept by the Vagus service in `cloud/` (a Cloudflare Worker with a D1 database) in place of those files:

- Every Mac sees the same list in `vagus status`, with the Mac that hosts each wake.
- A Mac's worker checks and delivers the wakes of the conversations it hosts. Nothing is lost when a Mac is wiped or replaced.
- A conversation resumed on another Mac brings its open wakes along. A wake cannot follow a conversation that exists on no other Mac.
- While the service is unreachable, no wake can be armed, acknowledged or listed. A worker keeps checking and delivering the wakes it already holds and saves the results when the service answers again.

The session-bound disk watch stays in local files either way.

To run the service: create the D1 database, put its ID in `cloud/wrangler.jsonc`, then `just migrate` and `just deploy`. Enroll each Mac with its own token and store it where only that Mac's user can read it:

```sh
cd cloud && ../scripts/client-token.py my-mac            # prints the token once
cd cloud && ../scripts/client-token.py my-mac --revoke
```

Then set, for both the CLI and the worker (the Home Manager module's `environment` option does this):

- `VAGUS_URL`: the service's address.
- `VAGUS_TOKEN_COMMAND`: a JSON argument array that prints this Mac's token, or `VAGUS_TOKEN` for the token itself. The token is never copied into a wake.
- `VAGUS_HOST`: this Mac's name in the list. The default is its host name.

A worker that starts with the address set moves the wakes saved in this Mac's files into the service and keeps the files in `migrated/` under the state directory. `vagus migrate` does the same by hand. `vagus doctor` shows when each Mac's worker last asked the service.

## Delivery and Rex tabs

Vagus calls Axon through three commands and never the other way round:

- `axon deliver AGENT SESSION --say TEXT --id WAKE_ID [--cwd DIR] [--resume]` sends a ready wake. Exit 0 marks the wake queued. Exit 75 means the conversation is busy and nothing was sent: the wake stays ready and the worker tries again after 15 and 30 seconds, then once a minute. Exit 4 means the conversation cannot be resumed: see `axon route` below. Any other exit marks the wake uncertain with Axon's reason, and it is never sent again.
- `axon route --conversation AGENT SESSION --key wake-WAKE_ID --say TEXT` hands over the message of a wake whose conversation is gone: Axon gives it to the open task that lists the conversation, or drops it when there is none. The wake is then `rerouted`. If Axon refuses, for example on a Mac without its daemon, the wake is uncertain.
- `axon waiting AGENT SESSION --source vagus [--kind TRIGGER]... [--keep-open]`, or `--clear`, tells Axon what the conversation still waits on. Vagus sends it on arm, ack, cancel, fire, timeout and transfer, and again for every waiting conversation when the worker starts. If the call fails, Vagus prints one warning line and the wake carries on.

Axon closes a Claude tab that has waited long enough and reopens the conversation when its wake fires. Arm with `--keep-open` to hold the tab. The turn hooks, the Rex tab helpers and the close timer are Axon's and are documented there.

A delivered or uncertain wake that nobody acknowledged for a day is marked `cleared` once its work is closed. `VAGUS_DONE_CHECK` decides that: the worker runs it hourly with the agent and session as `$1` and `$2`, and exit 0 means nothing is open. Without it these wakes stay listed.

Claude and Pi wakes can only be armed inside a Rex pane (`REX_BLOCK`); Codex wakes need its thread ID.

## A resumed conversation

`vagus resume-context` prints what a conversation that just started or resumed should know: the wakes whose delivery to it is uncertain. With the service it first brings the conversation's open wakes to this Mac. It prints nothing when there is nothing to say. Register it on `SessionStart` for Claude and Codex. Pi loads `share/vagus/pi/vagus.ts` from the package as an extension, which adds the same text to the first prompt of a session (the Home Manager option `services.vagus.piExtension` is its path).

## Integration settings

- `VAGUS_LAPTOP_HOST` supplies a default SSH host for `laptop`.
- `VAGUS_UNLOCK_CHECK` is a local command whose exit status is zero when unlocked.
- `VAGUS_DONE_CHECK` is a local command, given an agent and session, whose exit status is zero when that conversation has no open work.
- `VAGUS_TRIGGER_ALIASES` maps extra trigger names to the built-in ones as a JSON object, such as `{"op-unlock": "unlock"}`.
- `VAGUS_AXON_COMMAND` is a JSON argument array that runs Axon. The default is `["axon"]`.
- `VAGUS_REX_OWNER_COMMAND` accepts a JSON argument array for a Rex disk-watch ownership adapter.
- `VAGUS_STATE_DIR` replaces the state directory.

Run `just test` for the Python, Pi and service suites.
