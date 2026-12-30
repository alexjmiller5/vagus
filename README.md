# Agent Wake

Arm a wake when a coding agent is blocked. The local worker saves the wait, checks its trigger and, when it fires, has Axon deliver a message to the same native conversation.

Install with Nix or import `homeManagerModules.default` and set `services.agent-wake.enable = true`. Home Manager starts a supervised login worker on macOS. On other systems, supervise `agent-wake worker` as a user service. Sign in through the native CLI for any integration you use, such as Codex or `gh`.

Agent Wake needs Axon's `axon` command on the `PATH` of the worker and of the agents: Axon owns putting text into a conversation and managing its Rex tab.

```sh
agent-wake cmd 'test -f /tmp/example-ready' --say 'Continue the import'
agent-wake gh-run owner/repo 1234
agent-wake laptop laptop.example.test
agent-wake status --mine
agent-wake ack WAKE_ID
```

Wake records default to `$XDG_STATE_HOME/agent-wake` or `~/.local/state/agent-wake`. Keep the same state directory when changing how Agent Wake is installed.

## One list for every Mac

By default each Mac keeps its own wakes in files. Set `AGENT_WAKE_URL` and the wakes are kept by the Agent Wake service in `cloud/` (a Cloudflare Worker with a D1 database) in place of those files:

- Every Mac sees the same list in `agent-wake status`, with the Mac that hosts each wake.
- A Mac's worker checks and delivers the wakes of the conversations it hosts. Nothing is lost when a Mac is wiped or replaced.
- A conversation resumed on another Mac brings its open wakes along. A wake cannot follow a conversation that exists on no other Mac.
- While the service is unreachable, no wake can be armed, acknowledged or listed. A worker keeps checking and delivering the wakes it already holds and saves the results when the service answers again.

The legacy transient jobs and the session-bound disk watch stay in local files either way.

To run the service: create the D1 database, put its ID in `cloud/wrangler.jsonc`, then `just migrate` and `just deploy`. Enroll each Mac with its own token and store it where only that Mac's user can read it:

```sh
cd cloud && ../scripts/client-token.py my-mac            # prints the token once
cd cloud && ../scripts/client-token.py my-mac --revoke
```

Then set, for both the CLI and the worker (the Home Manager module's `environment` option does this):

- `AGENT_WAKE_URL`: the service's address.
- `AGENT_WAKE_TOKEN_COMMAND`: a JSON argument array that prints this Mac's token, or `AGENT_WAKE_TOKEN` for the token itself.
- `AGENT_WAKE_HOST`: this Mac's name in the list. The default is its host name.

The worker moves the wakes saved on the Mac into the service when it first starts with the address set, and keeps the old files in `migrated/` under the state directory. `agent-wake migrate` does the same by hand. `agent-wake doctor` shows when each Mac's worker last asked the service.

## Delivery and Rex tabs

Agent Wake calls Axon through two commands and never the other way round:

- `axon deliver AGENT SESSION --say TEXT --id WAKE_ID [--cwd DIR] [--resume]` sends a ready wake. Exit 0 marks the wake queued. Exit 75 means the conversation is busy and nothing was sent: the wake stays ready and the worker tries again after 15 and 30 seconds, then once a minute. Any other exit marks the wake uncertain with Axon's reason, and it is never sent again.
- `axon waiting AGENT SESSION [--kind TRIGGER]... [--keep-open]`, or `--clear`, tells Axon what the conversation still waits on. Agent Wake sends it on arm, ack, cancel, fire, timeout and transfer, and again for every waiting conversation when the worker starts. If the call fails, Agent Wake prints one warning line and the wake carries on.

Axon parks a waiting tab, closes a Claude tab that has waited long enough and reopens the conversation when its wake fires. Arm with `--keep-open` to hold the tab. The turn hooks, the pending Rex sessions and the close timer are Axon's and are documented there.

Claude and Pi wakes can only be armed inside a Rex pane (`REX_BLOCK`); Codex wakes need its thread ID.

## Integration settings

- `AGENT_WAKE_LAPTOP_HOST` supplies a default SSH host for `laptop`.
- `AGENT_WAKE_UNLOCK_CHECK` is a local command whose exit status is zero when unlocked.
- `AGENT_WAKE_TRIGGER_ALIASES` maps legacy trigger names to canonical names as a JSON object.
- `AGENT_WAKE_AXON_COMMAND` is a JSON argument array that runs Axon. The default is `["axon"]`.
- `VERDICT_URL` and `VERDICT_PROXY_HEADERS_COMMAND` configure the Verdict CLI integration.
- `AGENT_WAKE_REX_OWNER_COMMAND` accepts a JSON argument array for a Rex disk-watch ownership adapter.

Run `just test` for the Python and service suites.

## Rex session tooling

The package also installs `rex-tab-title` (name an exact Rex tab), `rex-close` (prove ownership and close the conversation's own Rex block), and two agent hooks: `agent-wake-rex-session-start <claude|codex>` for SessionStart and `agent-wake-rex-title-stop [prompt]` for Claude's Stop and UserPromptSubmit. The Home Manager module sources the zsh tab titler unless `enableZshIntegration = false`. Pi users load `share/agent-wake/pi/agent-wake.ts` as an extension; it registers the session's inbox and turn hooks with Axon.
