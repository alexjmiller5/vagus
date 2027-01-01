"""Tests for vagus. No launchd, no network: fake commands on PATH.

Run: python3 -m unittest test_vagus.py   (from this directory)
"""

import io

import importlib.machinery
import importlib.util
import json
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch
from pathlib import Path

_loader = importlib.machinery.SourceFileLoader("vagus", str(Path(__file__).with_name("vagus")))
_spec = importlib.util.spec_from_loader("vagus", _loader)
aw = importlib.util.module_from_spec(_spec)
_loader.exec_module(aw)

# Axon as Vagus sees it: logs each call with the pane it was made from, then
# answers `deliver` with the exit code and stderr line the test left beside it.
FAKE_AXON = """#!/bin/sh
d="$(dirname "$0")"
echo "${REX_BLOCK:-no-pane} $*" >> "$d/axon.log"
[ "$1" = route ] && exit "$(cat "$d/axon-route-exit" 2>/dev/null || echo 0)"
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
        j["env"]["VAGUS_UNLOCK_CHECK"] = "example-unlock-check"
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

    def test_unknown_trigger_and_missing_args_are_rejected(self):
        with self.assertRaises(SystemExit):
            self.job("nope")
        with self.assertRaises(SystemExit):
            self.job("gh-run", ["owner/repo"])


class DeliveryTests(Base):
    """The disk watch sends through `deliver`, which waits out a busy conversation."""

    def test_a_message_is_sent_to_its_thread_once(self):
        j = self.job("cmd", ["true"])
        self.assertEqual(aw.deliver(j, "disk is low", sleep=lambda s: None), "delivered")
        self.assertEqual(self.queued(), [f"deliver codex sess-1 --say=disk is low --id {j['id']}"])

    def test_a_busy_conversation_is_tried_again_each_minute_then_given_up(self):
        sleeps = []
        self.answer(75)
        self.assertEqual(aw.deliver(self.job("cmd", ["true"]), "disk is low", sleeps.append, attempts=3), "undeliverable")
        self.assertEqual((sleeps, len(self.queued())), ([60, 60], 3))
        self.answer(1)
        self.assertEqual(aw.deliver(self.job("cmd", ["true"]), "disk is low", sleeps.append), "undeliverable")
        self.assertEqual(len(self.queued()), 4)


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
            f"`vagus ack {job['id']}`. --id {job['id']} --cwd {os.getcwd()}"])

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

    def test_a_wake_whose_conversation_is_gone_goes_to_its_task(self):
        path = self.arm("--say", "Go on")
        self.answer(4, "cannot be resumed")
        aw.advance(path, self.read(path)["armed"] + 1)
        job = self.read(path)
        self.assertEqual((job["phase"], job["next_check"]), ("rerouted", None))
        self.assertGreater(job["finished_at"], 0)
        self.assertEqual(self.axon("route"), [  # no ack: the new agent does not own the wake
            f"route --conversation codex thread-1 --key wake-{job['id']} --say=Go on"])

    def test_only_unhandled_wakes_with_closed_work_are_cleared(self):
        self.state.mkdir(exist_ok=True)
        day = 86400
        for wake, session, fields in (
                ("aaaaaaaa", "done", {"phase": "queued", "queued_at": 1}),
                ("bbbbbbbb", "done", {"phase": "uncertain", "uncertain_at": 1}),
                ("cccccccc", "open", {"phase": "queued", "queued_at": 1}),
                ("dddddddd", "done", {"phase": "queued", "queued_at": 2}),
                ("eeeeeeee", "done", {"phase": "waiting", "queued_at": 1})):
            (self.state / f"{wake}.json").write_text(json.dumps(
                self.job("cmd", ["true"]) | {"id": wake, "agent_session": session} | fields))
        phases = lambda: [self.read(path)["phase"] for path in sorted(self.state.glob("*.json"))]
        before = phases()
        aw.clear_finished(day + 1)  # no check configured
        self.assertEqual(phases(), before)
        with patch.dict(os.environ, {"VAGUS_DONE_CHECK": '[ "$1 $2" = "codex done" ]'}):
            aw.clear_finished(day + 1)
        self.assertEqual(phases(), ["cleared", "cleared", "queued", "queued", "waiting"])

    def test_cannot_resume_and_uncertain_are_never_sent_again(self):
        (self.bin / "axon-route-exit").write_text("1")  # no Axon daemon on this Mac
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
        with patch.dict(os.environ, {"REX_BLOCK": block}):
            first = self.arm("--keep-open")
            with redirect_stdout(io.StringIO()):
                aw.main(["disk", "0"])
                aw.main(["cancel", first.stem])
            second = next(path for path in self.state.glob("*.json") if path != first)
            aw.advance(second, self.read(second)["armed"] + 1)
        self.assertEqual(self.axon("waiting", pane=True), [
            f"{block} waiting codex thread-1 --source vagus --kind cmd --keep-open",
            f"{block} waiting codex thread-1 --source vagus --kind cmd --kind disk --keep-open",
            "no-pane waiting codex thread-1 --source vagus --kind disk",  # only arming speaks for the caller's pane
            "no-pane waiting codex thread-1 --source vagus --clear"])

    def test_ack_timeout_and_transfer_tell_axon(self):
        path = self.arm("--for", "1")
        aw.advance(path, self.read(path)["deadline"] + 1)
        self.assertEqual(self.read(path)["timed_out"], True)
        with redirect_stdout(io.StringIO()):
            aw.main(["ack", path.stem])
            moved = self.arm()
            os.environ["CODEX_THREAD_ID"] = "thread-2"
            aw.main(["transfer", moved.stem, "--from-agent", "codex", "--from-session", "thread-1"])
        self.assertEqual([call.replace("--source vagus ", "") for call in self.axon("waiting")], [
            "waiting codex thread-1 --kind cmd", "waiting codex thread-1 --clear",  # armed, timed out
            "waiting codex thread-1 --clear",  # acknowledged
            "waiting codex thread-1 --kind cmd",
            "waiting codex thread-1 --clear", "waiting codex thread-2 --kind cmd"])  # transferred
        self.assertTrue(all(" --source vagus " in call for call in self.axon("waiting")))

    def test_the_worker_start_repeats_what_each_conversation_waits_on(self):
        self.arm()
        (self.bin / "axon.log").unlink()
        aw.recover_interrupted()
        self.assertEqual(self.axon("waiting", pane=True), ["no-pane waiting codex thread-1 --source vagus --kind cmd"])

    def test_a_failed_tab_update_warns_and_never_fails_the_wake(self):
        (self.bin / "axon-tab-exit").write_text("1")
        errors = io.StringIO()
        with redirect_stderr(errors):
            path = self.arm()
            (self.bin / "axon").unlink()
            with redirect_stdout(io.StringIO()):
                aw.main(["cancel", path.stem])
        self.assertEqual(errors.getvalue(), "vagus: could not update the Rex waiting tab\n" * 2)
        self.assertEqual(self.read(path)["phase"], "cancelled")

    def test_a_wake_keeps_only_the_callers_settings(self):
        with patch.dict(os.environ, {"VAGUS_UNLOCK_CHECK": "true", "UNRELATED": "x"}):
            with redirect_stdout(io.StringIO()):
                aw.main(["unlock"])
        env = self.read(next(self.state.glob("*.json")))["env"]
        self.assertEqual(env["VAGUS_UNLOCK_CHECK"], "true")
        self.assertNotIn("UNRELATED", env)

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

    def test_a_leftover_record_without_an_agent_does_not_break_the_list(self):
        self.state.mkdir(exist_ok=True)
        (self.state / "0ebda523.json").write_text(json.dumps(self.job("cmd", ["true"]) | {"id": "0ebda523", "agent": None}))
        with redirect_stdout(io.StringIO()) as out:
            aw.main(["status"])
        self.assertIn("0ebda523", out.getvalue())

    def test_the_moved_commands_are_gone(self):
        for argv in (["deliver", "claude", "x", "--key", "k", "--say", "s"], ["register-pi"], ["message", "x"],
                     ["rex-hook", "claude", "stop"], ["verdict", "review-42"], ["publish-hook"],
                     ["rebind-verdict", "ab12cd34", "review-42", "http://old.example.test", "--source-quiescent"],
                     ["doctor", "--recover", "ab12cd34"]):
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
