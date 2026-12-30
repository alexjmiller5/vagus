"""Tests for agent-wake. No launchd, no network: fake commands on PATH.

Run: python3 -m unittest test_agent_wake.py   (from this directory)
"""

import io

import importlib.machinery
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch
from pathlib import Path

_loader = importlib.machinery.SourceFileLoader("agent_wake", str(Path(__file__).with_name("agent-wake")))
_spec = importlib.util.spec_from_loader("agent_wake", _loader)
aw = importlib.util.module_from_spec(_spec)
_loader.exec_module(aw)

# Axon as Agent Wake sees it: logs each call with the pane it was made from, then
# answers `deliver` with the exit code and stderr line the test left beside it.
FAKE_AXON = """#!/bin/sh
d="$(dirname "$0")"
echo "${REX_BLOCK:-no-pane} $*" >> "$d/axon.log"
[ "$1" = rex-hook ] && cat > "$d/axon.stdin"
[ "$1" = deliver ] || exit "$(cat "$d/axon-tab-exit" 2>/dev/null || echo 0)"
[ -f "$d/axon-reason" ] && cat "$d/axon-reason" >&2
exit "$(cat "$d/axon-exit" 2>/dev/null || echo 0)"
"""


def tool(bin_dir, name, body):
    p = bin_dir / name
    p.write_text(body)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        tool(self.bin, "axon", FAKE_AXON)
        self.env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.tmp)}

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp)

    def job(self, trigger, args=(), **kw):
        j = aw.make_job(trigger, list(args), agent_session="sess-1", env=self.env, now=1000.0, **kw)
        j["agent"] = "codex"
        return j

    def axon(self, command, pane=False):
        """What Axon was asked to do; with `pane`, each call starts with the pane it came from."""
        log = self.bin / "axon.log"
        calls = [line.split(" ", 1) for line in (log.read_text().splitlines() if log.exists() else [])]
        return [" ".join(call) if pane else call[1] for call in calls if call[1].startswith(command + " ")]

    def queued(self):
        return self.axon("deliver")

    def answer(self, code, reason=""):
        (self.bin / "axon-exit").write_text(str(code))
        (self.bin / "axon-reason").write_text(reason and reason + "\n")


class TriggerTests(Base):
    def test_cmd_trigger_fires_only_when_the_command_succeeds(self):
        flag = self.tmp / "flag"
        j = self.job("cmd", [f"test -f {flag}"])
        self.assertFalse(aw.check(j)[0])
        flag.touch()
        self.assertTrue(aw.check(j)[0])

    def test_disk_trigger_compares_free_gigabytes(self):
        self.assertTrue(aw.check(self.job("disk", ["0"]))[0])
        self.assertFalse(aw.check(self.job("disk", ["999999"]))[0])

    def test_unlock_runs_the_configured_check(self):
        tool(self.bin, "example-unlock-check", "#!/bin/sh\nexit 1\n")
        j = self.job("unlock")
        j["env"]["AGENT_WAKE_UNLOCK_CHECK"] = "example-unlock-check"
        self.assertFalse(aw.check(j)[0])
        tool(self.bin, "example-unlock-check", "#!/bin/sh\nexit 0\n")
        self.assertTrue(aw.check(j)[0])

    def test_gh_run_trigger_reports_the_conclusion(self):
        tool(self.bin, "gh", '#!/bin/sh\necho \'{"status":"in_progress","conclusion":""}\'\n')
        j = self.job("gh-run", ["owner/repo", "42"])
        self.assertFalse(aw.check(j)[0])
        tool(self.bin, "gh", '#!/bin/sh\necho \'{"status":"completed","conclusion":"failure"}\'\n')
        fired, detail = aw.check(j)
        self.assertTrue(fired)
        self.assertIn("failure", detail)

    def test_verdict_trigger_fires_on_done_and_stops_on_a_purged_review(self):
        tool(self.bin, "verdict", "#!/bin/sh\nexit 0\n")
        self.assertEqual(aw.check(self.job("verdict", ["abc"]))[0], True)
        tool(self.bin, "verdict", "#!/bin/sh\nexit 4\n")
        self.assertEqual(aw.check(self.job("verdict", ["abc"]))[0], "gone")

    def test_unknown_trigger_and_missing_args_are_rejected(self):
        with self.assertRaises(SystemExit):
            self.job("nope")
        with self.assertRaises(SystemExit):
            self.job("gh-run", ["owner/repo"])


class DeliveryTests(Base):
    def test_fired_job_queues_the_message_to_its_thread(self):
        j = self.job("cmd", ["true"], say="laptop is awake")
        self.assertEqual(aw.run(j, sleep=lambda s: None, clock=lambda: 1000.0), "delivered")
        self.assertEqual(self.queued(), [f"deliver codex sess-1 --say=laptop is awake --id {j['id']}"])

    def test_waits_until_the_trigger_fires(self):
        flag = self.tmp / "flag"
        sleeps = []

        def sleep(s):
            sleeps.append(s)
            flag.touch()

        j = self.job("cmd", [f"test -f {flag}"], every=7)
        self.assertEqual(aw.run(j, sleep=sleep, clock=lambda: 1000.0), "delivered")
        self.assertEqual(sleeps, [7])

    def test_an_unreachable_verdict_server_stops_the_wake_silently(self):
        tool(self.bin, "verdict", "#!/bin/sh\nexit 5\n")  # cannot reach the server
        t = iter([1000.0, 1000.0, 1000.0, 1000.0 + 1801, 1000.0 + 1801])
        j = self.job("verdict", ["abc"])
        self.assertEqual(aw.run(j, sleep=lambda s: None, clock=lambda: next(t)), "unreachable")
        self.assertFalse(self.queued())

    def test_deadline_sends_a_give_up_message(self):
        t = iter([1000.0, 1000.0, 10**9, 10**9, 10**9])
        j = self.job("cmd", ["false"], hours=1)
        self.assertEqual(aw.run(j, sleep=lambda s: None, clock=lambda: next(t)), "timed-out")
        prompt = self.queued()[0]
        self.assertIn("gave up", prompt)


class AxonTests(Base):
    """A ready wake goes through `axon deliver`; `axon waiting` follows what a conversation waits on."""

    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state"
        self.addCleanup(patch.stopall)
        patch.object(aw, "STATE", self.state).start()
        self.env.update(AGENT_SHELL="codex", CODEX_THREAD_ID="thread-1")
        patch.dict(os.environ, self.env, clear=True).start()

    def arm(self, *args):
        with redirect_stdout(io.StringIO()):
            aw.main(["cmd", "true", *args])
        return max(self.state.glob("*.json"), key=lambda path: json.loads(path.read_text())["armed"])

    def read(self, path):
        return json.loads(path.read_text())

    def test_a_ready_wake_is_sent_once_with_its_folder_and_id(self):
        path = self.arm("--say", "- starts with a dash")
        aw.advance(path, self.read(path)["armed"] + 1)
        job = self.read(path)
        self.assertEqual((job["phase"], job["error"], job["resume_result"]), ("queued", None, None))
        self.assertEqual(self.queued(), [
            f"deliver codex thread-1 --say=- starts with a dash After handling this wake, run "
            f"`agent-wake ack {job['id']}`. --id {job['id']} --cwd {os.getcwd()}"])

    def test_a_codex_wake_armed_with_resume_asks_for_it(self):
        path = self.arm("--resume")
        self.answer(0, "Codex resume warning")
        aw.advance(path, self.read(path)["armed"] + 1)
        self.assertTrue(self.queued()[0].endswith("--resume"))
        self.assertEqual(self.read(path)["resume_result"], "warning")

    def test_a_busy_conversation_is_tried_again_in_fifteen_seconds_then_up_to_a_minute(self):
        path = self.arm()
        self.answer(75, "Agent is busy or blocked")
        for wait in (15, 30, 60, 60, 60, 60, 60, 60):
            before = aw.time.time()
            aw.advance(path, (self.read(path).get("next_check") or 0) + 1)
            job = self.read(path)
            self.assertEqual((job["phase"], job["error"]), ("ready", "Agent is busy or blocked"))
            self.assertTrue(wait <= job["next_check"] - before <= wait + 1)
        self.answer(0)
        aw.advance(path, job["next_check"] + 1)
        self.assertEqual((self.read(path)["phase"], len(self.queued())), ("queued", 9))

    def test_cannot_resume_and_uncertain_are_never_sent_again(self):
        for code, reason in ((4, "codex conversation x cannot be resumed on this Mac"), (1, "Codex queue exited 1"),
                             (2, "usage")):
            with self.subTest(code):
                path = self.arm("--say", f"exit {code}")
                self.answer(code, reason)
                aw.advance(path, self.read(path)["armed"] + 1)
                job = self.read(path)
                self.assertEqual((job["phase"], job["error"], job["next_check"]), ("uncertain", reason, None))
                path.unlink()

    def test_axon_that_cannot_start_leaves_the_wake_ready(self):
        path = self.arm()
        (self.bin / "axon").unlink()
        with redirect_stderr(io.StringIO()):
            aw.advance(path, self.read(path)["armed"] + 1)
        self.assertEqual(self.read(path)["phase"], "ready")
        self.assertIn("Could not start Axon", self.read(path)["error"])

    def test_axon_hears_what_the_conversation_waits_on_at_every_change(self):
        block = "block:01a2865d-5d6c-7cf0-9367-70d2c643da8f"
        tool(self.bin, "verdict", "#!/bin/sh\necho '{\"status\": \"open\"}'\n")
        with patch.dict(os.environ, {"REX_BLOCK": block, "VERDICT_URL": "https://verdict.example.test"}):
            first = self.arm("--keep-open")
            with redirect_stdout(io.StringIO()):
                aw.main(["verdict", "review-42"])
                aw.main(["cancel", first.stem])
            second = next(path for path in self.state.glob("*.json") if path != first)
            with patch.object(aw, "verdict_state", return_value=({"status": "done"}, None)):
                aw.advance(second, self.read(second)["armed"] + 1)
        self.assertEqual(self.axon("waiting", pane=True), [
            f"{block} waiting codex thread-1 --kind cmd --keep-open",
            f"{block} waiting codex thread-1 --kind cmd --kind verdict --keep-open",
            "no-pane waiting codex thread-1 --kind verdict",  # only arming speaks for the caller's pane
            "no-pane waiting codex thread-1 --clear"])

    def test_ack_timeout_and_transfer_tell_axon(self):
        path = self.arm("--for", "1")
        aw.advance(path, self.read(path)["deadline"] + 1)
        self.assertEqual(self.read(path)["timed_out"], True)
        with redirect_stdout(io.StringIO()):
            aw.main(["ack", path.stem])
            moved = self.arm()
            os.environ["CODEX_THREAD_ID"] = "thread-2"
            aw.main(["transfer", moved.stem, "--from-agent", "codex", "--from-session", "thread-1"])
        self.assertEqual(self.axon("waiting"), [
            "waiting codex thread-1 --kind cmd", "waiting codex thread-1 --clear",  # armed, timed out
            "waiting codex thread-1 --clear",  # acknowledged
            "waiting codex thread-1 --kind cmd",
            "waiting codex thread-1 --clear", "waiting codex thread-2 --kind cmd"])  # transferred

    def test_the_worker_start_repeats_what_each_conversation_waits_on(self):
        self.arm()
        (self.bin / "axon.log").unlink()
        aw.recover_interrupted()
        self.assertEqual(self.axon("waiting", pane=True), ["no-pane waiting codex thread-1 --kind cmd"])

    def test_a_failed_tab_update_warns_and_never_fails_the_wake(self):
        (self.bin / "axon-tab-exit").write_text("1")
        errors = io.StringIO()
        with redirect_stderr(errors):
            path = self.arm()
            (self.bin / "axon").unlink()
            with redirect_stdout(io.StringIO()):
                aw.main(["cancel", path.stem])
        self.assertEqual(errors.getvalue(), "agent-wake: could not update the Rex waiting tab\n" * 2)
        self.assertEqual(self.read(path)["phase"], "cancelled")

    def test_records_saved_with_the_old_delivery_fields_still_work(self):
        path = self.arm()
        old = {"mode": "rex-claude", "rex_block": "block:gone", "pi_socket": None, "launch_cwd": "/gone",
               "reopen_session": "session:gone"}
        aw.write_record(path, self.read(path) | old)
        aw.recover_interrupted()
        aw.advance(path, self.read(path)["armed"] + 1)
        self.assertEqual(self.read(path)["phase"], "queued")
        with redirect_stdout(io.StringIO()) as out:
            aw.main(["status", "--json"])
            aw.main(["ack", path.stem])
        self.assertEqual(json.loads(out.getvalue().splitlines()[0])["wakes"][0]["mode"], "rex-claude")

    def test_the_old_hook_command_forwards_to_axon_with_its_input(self):
        event = '{"hook_event_name": "Stop", "session_id": "s"}'
        script = str(Path(__file__).with_name("agent-wake"))
        subprocess.run([sys.executable, script, "rex-hook", "claude", "stop"], env=self.env | {"REX_BLOCK": "b"},
                       input=event, text=True, check=True, timeout=20)
        self.assertEqual(self.axon("rex-hook", pane=True), ["b rex-hook claude stop"])
        self.assertEqual((self.bin / "axon.stdin").read_text(), event)

    def test_the_moved_commands_are_gone(self):
        for argv in (["deliver", "claude", "x", "--key", "k", "--say", "s"], ["register-pi"], ["message", "x"]):
            with self.subTest(argv), self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                aw.main(argv)


class DestinationTests(Base):
    def test_codex_destination_is_the_exact_thread(self):
        with patch.dict(os.environ, {"AGENT_SHELL": "codex", "CODEX_THREAD_ID": "native-thread"}, clear=True):
            owner = aw.destination(None)
        self.assertEqual((owner["agent"], owner["agent_session"]), ("codex", "native-thread"))
        self.assertFalse({"mode", "rex_block", "pi_socket"} & set(owner))

    def test_claude_and_pi_in_rex_arm_against_their_exact_session(self):
        block = "block:01a2865d-5d6c-7cf0-9367-70d2c643da8f"
        for env, identity in (({"AGENT_SHELL": "claude", "AGENT_OP_SESSION": "claude-session"}, ("claude", "session")),
                              ({"AGENT_SHELL": "pi", "PI_SESSION_FILE": "/sessions/exact.jsonl"},
                               ("pi", "/sessions/exact.jsonl"))):
            with self.subTest(identity), patch.dict(os.environ, env | {"REX_BLOCK": block}, clear=True):
                owner = aw.destination(None)
                self.assertEqual((owner["agent"], owner["agent_session"]), identity)

    def test_an_invalid_block_or_an_unknown_agent_is_refused(self):
        for env in ({"AGENT_SHELL": "claude", "AGENT_OP_SESSION": "claude-x", "REX_BLOCK": "Default"},
                    {"AGENT_SHELL": "pi", "PI_SESSION_FILE": "/sessions/exact.jsonl"}, {}):
            with self.subTest(env), patch.dict(os.environ, env, clear=True), self.assertRaises(SystemExit):
                aw.destination(None)

    def test_claude_outside_rex_is_refused(self):
        with patch.dict(os.environ, {"AGENT_SHELL": "claude", "AGENT_OP_SESSION": "claude-x"}, clear=True), \
                self.assertRaises(SystemExit):
            aw.destination(None)


class VerdictRouteTests(Base):
    cloud = "https://verdict.example.test"
    mini = "http://verdict-example.test:7071"
    helper = '["/installed/bin/verdict","macos-credentials","read"]'

    def test_hook_snapshots_the_route_and_passes_only_command_to_wait(self):
        self.addCleanup(patch.stopall)
        patch.object(aw, "STATE", self.tmp).start()
        patch.object(aw.subprocess, "run").start()
        for origin in (self.mini, self.cloud):
            with self.subTest(origin=origin), patch.dict(os.environ, {
                "VERDICT_URL": origin, "VERDICT_PROXY_HEADERS_COMMAND": self.helper,
                "VERDICT_PROXY_HEADERS": '{"Authorization":"synthetic"}',
                "AGENT_SHELL": "codex", "CODEX_THREAD_ID": "exact-thread",
            }, clear=True):
                aw.main(["verdict", "review-42"])
                job_path, = self.tmp.glob("*.json")
                job = json.loads(job_path.read_text())
                job_path.unlink()
                env = job["env"]
                self.assertEqual(env["VERDICT_URL"], origin)
                self.assertNotIn("VERDICT_PROXY_HEADERS", env)
                self.assertEqual(env.get("VERDICT_PROXY_HEADERS_COMMAND"),
                                 self.helper if origin == self.cloud else None)
                aw.check(job)
                self.assertEqual(aw.subprocess.run.call_args.args[0],
                                 ["verdict", "wait", "review-42", "--timeout", "3600"])
                self.assertEqual(aw.subprocess.run.call_args.kwargs["env"], env)

    def test_exact_rebind_replaces_one_running_label_and_keeps_the_receipt(self):
        job = self.job("verdict", ["review-42"], say="custom", every=38, hours=9)
        job.update(id="ab12cd34", agent="codex", agent_session="exact-thread")
        job["env"]["VERDICT_URL"] = self.mini
        path = self.tmp / "ab12cd34.json"
        path.write_text(json.dumps(job))
        submitted = []
        registered = True

        def launchctl(argv, **kwargs):
            nonlocal registered
            if argv == ["/bin/ps", "-p", "1234"]:
                return aw.subprocess.CompletedProcess(argv, 1)
            action, label = argv[1:3] if argv[1] != "submit" else (argv[1], argv[3])
            self.assertEqual(label, "agent-wake.ab12cd34")
            if action == "list":
                return aw.subprocess.CompletedProcess(argv, 0 if registered else 113,
                                                     f'\t"PID" = 1234;\n\t"{path}";\n')
            if action == "remove":
                self.assertTrue(registered)
                registered = False
            if action == "submit":
                self.assertFalse(registered)
                self.assertEqual(Path(argv[-1]), path)
                submitted.append(json.loads(path.read_text()))
                registered = True
            return aw.subprocess.CompletedProcess(argv, 0)

        with patch.object(aw, "STATE", self.tmp), patch.object(aw.time, "time", return_value=1001), \
             patch.object(aw.subprocess, "run", side_effect=launchctl), patch.dict(os.environ, {
                 "VERDICT_URL": self.cloud, "VERDICT_PROXY_HEADERS_COMMAND": self.helper,
                 "VERDICT_PROXY_HEADERS": '{"Authorization":"synthetic"}',
             }, clear=True):
            argv = ["rebind-verdict", job["id"], "review-42", self.mini, "--source-quiescent"]
            aw.main(argv)
            with self.assertRaises(SystemExit):
                aw.main(argv)
        expected = job | {"env": job["env"] | {
            "VERDICT_URL": self.cloud, "VERDICT_PROXY_HEADERS_COMMAND": self.helper,
        }}
        self.assertEqual(submitted, [expected])
        self.assertEqual(json.loads(path.read_text()), expected)

    def test_unregistered_receipt_requires_explicit_audited_recovery(self):
        job = self.job("verdict", ["same-review"], every=38, hours=9)
        job.update(id="ab12cd34", agent="codex", agent_session="exact-thread")
        job["env"] = self.env | {
            "VERDICT_URL": self.cloud, "VERDICT_PROXY_HEADERS_COMMAND": self.helper,
        }
        path = self.tmp / "ab12cd34.json"
        path.write_text(json.dumps(job))
        with patch.object(aw, "STATE", self.tmp), patch.object(aw.time, "time", return_value=1001), \
             patch.object(aw, "submit") as submit, patch.object(aw.subprocess, "run", return_value=
                 aw.subprocess.CompletedProcess([], 113, "")) as launchctl, patch.dict(os.environ, {
                     "VERDICT_URL": self.mini, "VERDICT_PROXY_HEADERS_COMMAND": self.helper,
                 }, clear=True):
            argv = ["rebind-verdict", job["id"], "same-review", self.cloud, "--source-quiescent"]
            with self.assertRaises(SystemExit):
                aw.main(argv)
            submit.assert_not_called()
            aw.main([*argv, "--recover-unregistered"])
            submit.assert_called_once_with(path)
            self.assertTrue(all(call.args[0][1] == "list" for call in launchctl.call_args_list))
        rebound = json.loads(path.read_text())
        self.assertEqual(rebound, job | {"env": self.env | {"VERDICT_URL": self.mini}})

    def test_rebind_keeps_the_original_receipt_if_the_old_worker_is_still_alive(self):
        job = self.job("verdict", ["review-42"], hours=9)
        job.update(id="ab12cd34", agent="codex", agent_session="exact-thread")
        job["env"] = self.env | {"VERDICT_URL": self.mini}
        path = self.tmp / "ab12cd34.json"
        path.write_text(json.dumps(job))
        results = [
            aw.subprocess.CompletedProcess([], 0, f'"PID" = 1234;\n"{path}";\n'),
            aw.subprocess.CompletedProcess([], 0),
            aw.subprocess.CompletedProcess([], 113),
            aw.subprocess.CompletedProcess([], 0),  # ps still sees the original PID.
        ]
        with patch.object(aw, "STATE", self.tmp), patch.object(aw.time, "time", return_value=1001), \
             patch.object(aw, "submit") as submit, patch.object(aw.subprocess, "run", side_effect=results), \
             patch.dict(os.environ, {
                 "VERDICT_URL": self.cloud, "VERDICT_PROXY_HEADERS_COMMAND": self.helper,
             }, clear=True):
            with self.assertRaisesRegex(SystemExit, "stop is uncertain"):
                aw.main(["rebind-verdict", job["id"], "review-42", self.mini, "--source-quiescent"])
            submit.assert_not_called()
        self.assertEqual(json.loads(path.read_text()), job)


class ResolveTests(Base):
    def test_session_id_comes_from_the_agent_env(self):
        self.assertEqual(aw.agent_identity({"AGENT_SHELL": "claude", "AGENT_OP_SESSION": "claude-abc"}),
                         ("claude", "abc"))
        self.assertEqual(aw.agent_identity({"AGENT_SHELL": "codex", "CODEX_THREAD_ID": "t1"}), ("codex", "t1"))
        self.assertIsNone(aw.agent_identity({}))


class DueJobsTests(Base):
    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state"
        self.state.mkdir()
        patcher = patch.object(aw, "STATE", self.state)
        patcher.start()
        self.addCleanup(patcher.stop)

    def save(self, wake, **fields):
        job = self.job("cmd", ["true"]) | {"id": wake} | fields
        aw.write_record(self.state / f"{wake}.json", job)
        return self.state / f"{wake}.json"

    def test_an_idle_pass_rereads_only_wakes_that_can_become_due(self):
        finished = self.save("finished", phase="acknowledged", next_check=None)
        waiting = self.save("waiting", phase="waiting", next_check=50)
        later = self.save("later", phase="waiting", next_check=500)
        seen, read = {}, []
        original = aw.read_record
        with patch.object(aw, "read_record", side_effect=lambda p: read.append(p) or original(p)):
            self.assertEqual(aw.due_jobs(100, seen), [(50, waiting)])
            self.assertCountEqual(read, [finished, waiting, later])
            read.clear()
            self.assertEqual(aw.due_jobs(100, seen), [(50, waiting)])
            self.assertCountEqual(read, [waiting, later])
            # a finished wake that is armed again is a new file, and is read again
            self.save("finished", phase="ready", next_check=10)
            self.assertEqual(aw.due_jobs(100, seen), [(10, finished), (50, waiting)])
            finished.unlink()
            aw.due_jobs(100, seen)
            self.assertNotIn(finished, seen)

    def test_foreign_and_unreadable_files_are_never_due(self):
        (self.state / "broken.json").write_text("{")
        self.save("other", id="mismatch", phase="waiting", next_check=1)
        self.assertEqual(aw.due_jobs(100, {}), [])


if __name__ == "__main__":
    unittest.main()
