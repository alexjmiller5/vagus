"""Tests for the Soma store: with VAGUS_SOMA_COMMAND set, wakes are rows of its `wakes` table.

The stand-in below is Soma's contract. With VAGUS_TEST_SOMA naming a real `soma`
command, the same tests run against it on a throwaway data directory.
"""

import json
import os
import sqlite3
import time
import unittest
from unittest.mock import patch

import test_durable_wake as durable
from test_vagus import aw, tool

FAKE_SOMA = """#!%s
import json, os, sqlite3, sys
here = os.path.dirname(os.path.abspath(__file__))
with open(here + "/soma.log", "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
if os.path.exists(here + "/soma-down"):
    sys.exit("database is locked")
db = sqlite3.connect(os.environ["SOMA_DATA_DIR"] + "/soma.db")
db.row_factory = sqlite3.Row
if sys.argv[1:3] == ["table", "create"]:
    columns = [spec.split(":")[0] for spec in sys.argv[4:sys.argv.index("--label")]]
    db.execute("CREATE TABLE wakes (id TEXT PRIMARY KEY, %%s, created_at TEXT, updated_at TEXT, deleted_at TEXT)" %% ", ".join(columns))
elif sys.argv[1] == "sql":
    print(json.dumps([dict(row) for row in db.execute(sys.argv[2])]))
db.commit()
""" % os.sys.executable


class SomaBase(durable.DurableWakeTests):
    def setUp(self):
        super().setUp()
        data = self.tmp / "soma"
        data.mkdir()
        self.db = data / "soma.db"
        real = os.environ.get("VAGUS_TEST_SOMA")
        if not real:
            tool(self.bin, "soma", FAKE_SOMA)
        command = [real or str(self.bin / "soma")]
        self.env.update(VAGUS_SOMA_COMMAND=json.dumps(command), VAGUS_HOST="mini", SOMA_DATA_DIR=str(data))
        os.environ.update(self.env)
        aw.SAVED.clear()
        aw.main(["create-table"])

    def rows(self, sql="SELECT * FROM wakes"):
        with sqlite3.connect(self.db) as db:
            db.row_factory = sqlite3.Row
            found = [dict(row) for row in db.execute(sql)]
        db.close()
        return found

    def edit(self, sql):
        """A change made on another Mac or in the table's own app."""
        aw.soma_sql(sql)

    def arm(self, *args):
        aw.main(["cmd", f"test -f {self.flag}", *args])
        return self.state / f"{max(self.rows(), key=lambda row: row['created_at'])['id']}.json"

    def read(self, path):
        aw.SAVED.clear()  # as another process would
        return aw.read_record(path)

    def writes(self):
        log = self.bin / "soma.log"
        return [line for line in log.read_text().splitlines() if '"UPDATE' in line or '"INSERT' in line]


REAL = os.environ.get("VAGUS_TEST_SOMA")


class SomaStoreTests(SomaBase):
    def test_an_armed_wake_is_a_row_and_its_environment_stays_on_this_mac(self):
        path = self.arm("--say", "It's ready; go on")
        row = self.rows()[0]
        self.assertEqual(list(self.state.glob("*.json")), [])
        self.assertEqual((row["host"], row["phase"], row["agent_session"], row["message"], row["waiting_for"]),
                         ("mini", "waiting", "thread-1", "It's ready; go on", f"`test -f {self.flag}` succeeds"))
        self.assertRegex(row["created_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
        self.assertNotIn(self.env["PATH"], json.dumps(row))
        self.assertIn(self.env["PATH"], self.read(path)["env"]["PATH"])
        self.assertEqual((self.state / "local").stat().st_mode & 0o077, 0)
        self.assertEqual([found["id"] for found in aw.status_rows()], [path.stem])
        self.assertEqual(aw.status_rows(("codex", "another-thread")), [])

    def test_the_worker_delivers_a_fired_wake_and_the_agent_acknowledges_it(self):
        self.fire()
        path = self.arm()
        aw.worker(once=True)
        self.assertEqual(self.read(path)["phase"], "queued")
        self.assertIn("deliver codex thread-1", self.queued()[0])
        self.assertEqual(list((self.state / "local").iterdir()), [])
        aw.main(["ack", path.stem])
        self.assertEqual(self.read(path)["phase"], "acknowledged")
        aw.worker(once=True)
        self.assertEqual(len(self.queued()), 1)

    @unittest.skipIf(REAL, "reads the stand-in's log")
    def test_checks_and_retries_write_nothing_to_soma(self):
        path = self.arm()
        start = self.read(path)["armed"]
        before = self.writes()
        for step in range(1, 4):
            aw.advance(path, start + 121 * step)
        self.assertEqual(self.read(path)["checked_at"], start + 363)
        self.assertEqual(self.writes(), before)
        self.fire()
        self.answer(75, "Agent is busy or blocked")
        aw.advance(path, start + 500)
        self.assertEqual((self.read(path)["phase"], self.read(path)["send_retries"]), ("ready", 1))
        before = self.writes()
        for _ in range(3):
            aw.advance(path, time.time() + 9999)
        self.assertEqual(self.read(path)["send_retries"], 4)
        self.assertEqual(self.writes(), before)

    def test_only_a_hosted_open_wake_is_worked_on(self):
        path = self.arm()
        listed, marks = {}, {}
        aw.refresh(listed, marks, 1000, {})
        self.assertEqual(list(listed), [path])
        self.edit(f"UPDATE wakes SET host = 'laptop' WHERE id = '{path.stem}'")
        aw.refresh(listed, marks, 1000 + aw.LIST_SECONDS - 1, {})
        self.assertEqual(list(listed), [path])  # looked a moment ago
        aw.refresh(listed, marks, 1000 + aw.LIST_SECONDS, {})
        self.assertEqual(listed, {})
        other = self.arm()  # leaves a note for this Mac's worker
        aw.refresh(listed, marks, 1000 + aw.LIST_SECONDS, {})
        self.assertEqual(list(listed), [other])

    def test_a_wake_deleted_or_cancelled_in_the_table_stops_waiting(self):
        for change in ("deleted_at = updated_at", "deleted_at = '2026-01-01T00:00:00.000Z'", "phase = 'cancelled'"):
            with self.subTest(change):
                path = self.arm()
                self.edit("UPDATE wakes SET updated_at = '2026-01-01T00:00:00.000Z'")
                listed, marks = {}, {}
                aw.refresh(listed, marks, 1000, {})
                self.edit(f"UPDATE wakes SET {change} WHERE id = '{path.stem}'")
                (self.bin / "axon.log").unlink()
                aw.refresh(listed, marks, 2000, {})
                self.assertEqual((listed, list((self.state / "local").iterdir())), ({}, []))
                self.assertEqual(self.axon("waiting"), ["waiting codex thread-1 --source vagus --clear"])
                self.fire()
                aw.advance(path, time.time() + 999)
                self.flag.unlink()
        self.assertEqual(self.queued(), [])

    def test_a_wake_stopped_during_its_check_is_not_sent(self):
        self.fire()
        path = self.arm()
        real = aw.check

        def stopped_meanwhile(job):
            self.edit(f"UPDATE wakes SET phase = 'cancelled' WHERE id = '{path.stem}'")
            return real(job)

        with patch.object(aw, "check", stopped_meanwhile):
            aw.advance(path, time.time() + 1)
        self.assertEqual((self.read(path)["phase"], self.queued()), ("cancelled", []))

    def test_a_wake_without_its_local_half_is_checked_at_once(self):
        path = self.arm()
        aw.local_path(path.stem).unlink()
        self.fire()
        aw.worker(once=True)
        self.assertEqual(self.read(path)["phase"], "queued")

    def test_the_worker_clears_a_delivered_wake_once_its_work_is_closed(self):
        self.fire()
        path = self.arm()
        aw.worker(once=True)
        with patch.dict(os.environ, {"VAGUS_DONE_CHECK": "true"}):
            aw.clear_finished(time.time())
            self.assertEqual(self.read(path)["phase"], "queued")
            aw.clear_finished(time.time() + 2 * 86400)
        self.assertEqual(self.read(path)["phase"], "cleared")

    @unittest.skipIf(REAL, "breaks the stand-in")
    def test_a_failing_soma_is_reported_and_loses_nothing(self):
        self.fire()
        path = self.arm()
        (self.bin / "soma-down").touch()
        with self.assertRaisesRegex(aw.Unreachable, "database is locked"):
            aw.main(["cmd", "true"])
        with self.assertRaises(aw.Unreachable):
            aw.advance(path, time.time() + 1)
        self.assertEqual(self.queued(), [])
        (self.bin / "soma-down").unlink()
        aw.worker(once=True)
        self.assertEqual((self.read(path)["phase"], len(self.queued())), ("queued", 1))

    def test_wakes_saved_in_files_move_into_soma_once(self):
        with patch.dict(os.environ, {"VAGUS_SOMA_COMMAND": ""}):
            aw.main(["cmd", f"test -f {self.flag}"])
            local = next(self.state.glob("*.json"))
            saved = json.loads(local.read_text())
            (self.state / "0000000b.json").write_text(json.dumps(saved | {"id": "0000000b", "phase": None}))
        aw.main(["migrate"])
        moved = self.read(local)
        self.assertEqual({key: moved[key] for key in saved if key not in ("armed", "deadline")},
                         {key: saved[key] for key in saved if key not in ("armed", "deadline")})
        self.assertAlmostEqual(moved["deadline"], saved["deadline"], places=2)
        self.assertEqual([path.name for path in self.state.glob("*.json")], ["0000000b.json"])
        self.assertTrue((self.state / "migrated" / local.name).exists())
        self.assertEqual(aw.migrate_local(), 0)

    def test_a_conversation_resumed_on_another_mac_brings_its_open_wakes(self):
        path = self.arm()
        with patch.dict(os.environ, {"CODEX_THREAD_ID": "another-thread"}):
            other = self.arm()
        laptop = self.tmp / "laptop"
        laptop.mkdir()
        with patch.dict(os.environ, {"VAGUS_HOST": "laptop", "AGENT_ACCOUNT": "on-laptop"}), \
                patch.object(aw, "STATE", laptop):
            aw.resume_context(("codex", "thread-1"))
        with patch.dict(os.environ, {"VAGUS_HOST": "laptop"}), patch.object(aw, "STATE", laptop):
            moved = self.read(path)  # as that Mac's worker, which has another environment
        self.assertEqual((moved["host"], moved["env"]["AGENT_ACCOUNT"]), ("laptop", "on-laptop"))
        self.assertEqual(self.read(other)["host"], "mini")
        (self.bin / "axon.log").unlink()
        aw.recover_interrupted()
        self.assertEqual(self.axon("waiting"), ["waiting codex another-thread --source vagus --kind cmd"])

    def test_status_lists_open_wakes_of_any_age_and_finished_ones_for_a_month(self):
        old = self.arm()
        done = self.arm()
        aw.main(["cancel", done.stem])
        self.assertEqual(len(aw.status_rows()), 2)
        with patch.object(aw, "LISTED_DAYS", -2):
            self.assertEqual([row["id"] for row in aw.status_rows()], [old.stem])


class DurableWakesInSoma(SomaBase):
    """Every durable-wake test again, with Soma as the store."""


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite(SomaStoreTests(name) for name in loader.getTestCaseNames(SomaStoreTests)
                               if name in vars(SomaStoreTests))
    suite.addTests(loader.loadTestsFromTestCase(DurableWakesInSoma))
    return suite
