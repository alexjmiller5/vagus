"""Regression tests for persistence across worker and conversation restarts."""

import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from test_vagus import Base, aw


class DurableWakeTests(Base):
    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state"
        self.flag = self.tmp / "flag"
        self.env.update(AGENT_SHELL="codex", CODEX_THREAD_ID="thread-1")
        self.addCleanup(patch.stopall)
        patch.object(aw, "STATE", self.state).start()
        patch.dict(os.environ, self.env, clear=True).start()
        self.wake = Path(aw.__file__)

    def arm(self, *args):
        aw.main(["cmd", f"test -f {self.flag}", *args])
        return max(self.state.glob("*.json"), key=lambda path: self.read(path)["armed"])

    def fire(self):
        self.flag.touch()

    def read(self, path):
        return json.loads(path.read_text())

    def test_a_wake_that_has_not_fired_keeps_waiting(self):
        path = self.arm()
        start = self.read(path)["armed"]
        aw.advance(path, start + 1)
        job = self.read(path)
        self.assertEqual((job["phase"], job["checked_at"], job["next_check"]), ("waiting", start + 1, start + 121))
        self.assertFalse(self.queued())

    def test_two_worker_processes_deliver_a_fired_wake_only_once(self):
        self.fire()
        path = self.arm()
        env = self.env | {"XDG_STATE_HOME": str(self.state.parent),
                          "VAGUS_STATE_DIR": str(self.state)}
        for _ in range(2):
            subprocess.run([os.sys.executable, str(self.wake), "worker", "--once"],
                           env=env, timeout=10, check=True)
        self.assertEqual(self.read(path)["phase"], "queued")
        sent = self.queued()
        self.assertEqual(len(sent), 1)
        self.assertIn("deliver codex thread-1", sent[0])
        self.assertNotIn("--resume", sent[0])
        self.assertGreaterEqual(self.read(path)["queued_at"], self.read(path)["ready_at"])

    def test_interrupted_send_surfaces_without_automatic_replay(self):
        self.fire()
        path = self.arm()
        with patch.object(aw, "send_saved", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            aw.advance(path, self.read(path)["armed"] + 1)
        self.assertEqual(self.read(path)["phase"], "sending")
        aw.recover_interrupted()
        aw.advance(path, self.read(path)["armed"] + 60)
        self.assertEqual(self.read(path)["phase"], "uncertain")
        self.assertFalse(self.queued())
        self.assertIn(f"Wake {path.stem} has an uncertain delivery", aw.resume_context(("codex", "thread-1")))
        self.assertEqual(aw.resume_context(("codex", "another-thread")), "")

    def test_resume_is_opt_in_and_records_warning_separately(self):
        self.fire()
        self.answer(0, "Codex resume warning")
        path = self.arm("--resume")
        aw.advance(path, self.read(path)["armed"] + 1)
        self.assertEqual(self.read(path)["phase"], "queued")
        self.assertEqual(self.read(path)["resume_result"], "warning")
        self.assertIn("--resume", self.queued()[0])
        aw.main(["ack", path.stem])
        self.assertEqual(self.read(path)["phase"], "acknowledged")
        aw.main(["ack", path.stem])  # a second acknowledgement changes nothing

    def test_only_a_verified_destination_can_transfer_an_unsent_wake(self):
        path = self.arm()
        os.environ["CODEX_THREAD_ID"] = "replacement-thread"
        with self.assertRaises(SystemExit):
            aw.main(["transfer", path.stem, "--from-agent", "codex", "--from-session", "wrong-thread"])
        aw.main(["transfer", path.stem, "--from-agent", "codex", "--from-session", "thread-1"])
        self.assertEqual(self.read(path)["agent_session"], "replacement-thread")
        self.assertEqual(self.read(path)["id"], path.stem)

    def test_rex_claude_holds_a_wake_mid_turn(self):
        block = "block:01a2865d-5d6c-7cf0-9367-70d2c643da8f"
        with patch.dict(os.environ, {"AGENT_SHELL": "claude", "AGENT_OP_SESSION": "claude-own",
                                     "REX_BLOCK": block}):
            self.answer(75, "Agent is busy or blocked")
            self.fire()
            path = self.arm()
            aw.advance(path, self.read(path)["armed"] + 1)
        self.assertEqual(self.read(path)["phase"], "ready")
        self.assertEqual(self.read(path)["error"], "Agent is busy or blocked")
        self.assertEqual(aw.resume_context(("claude", "own")), "")  # the worker still delivers it

    def test_only_a_wake_that_fired_can_be_acknowledged(self):
        path = self.arm()
        with self.assertRaises(SystemExit):
            aw.main(["ack", path.stem])
        with patch.dict(os.environ, {"CODEX_THREAD_ID": "another-thread"}), self.assertRaises(SystemExit):
            aw.main(["ack", path.stem])
        self.fire()
        aw.advance(path, self.read(path)["armed"] + 1)
        aw.main(["ack", path.stem])
        self.assertEqual(self.read(path)["phase"], "acknowledged")
        self.assertEqual(len(self.queued()), 1)
