"""Tests for rules: Active rows of Soma's `triggers` table that Vagus hands to `axon route`.

The clock is passed in; Soma and Axon are the stand-ins of the other suites.
"""

import io
import json
import os
import sqlite3
import time
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

from test_soma import FAKE_SOMA
from test_vagus import Base, aw, tool

NY = "America/New_York"
SAY = "--say=vagus: schedule trigger rule0001 fired. Follow this task's notes."


def at(text, zone=NY):
    return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(zone)).timestamp()


class RulesBase(Base):
    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state"
        data = self.tmp / "soma"
        data.mkdir()
        self.db = data / "soma.db"
        tool(self.bin, "soma", FAKE_SOMA)
        self.env.update(VAGUS_SOMA_COMMAND=json.dumps([str(self.bin / "soma")]), SOMA_DATA_DIR=str(data), TZ="UTC")
        self.addCleanup(time.tzset)
        self.addCleanup(patch.stopall)
        patch.object(aw, "STATE", self.state).start()
        patch.dict(os.environ, self.env, clear=True).start()
        time.tzset()
        self.sql("CREATE TABLE triggers (id TEXT, source TEXT, filter TEXT, task_id TEXT, template_id TEXT, "
                 "status TEXT, deleted_at TEXT)")
        self.sql("CREATE TABLE tasks (id TEXT, status TEXT, lane TEXT, dispatch TEXT, agent_sessions TEXT, "
                 "due_date TEXT, deleted_at TEXT)")

    def sql(self, statement, values=()):
        with sqlite3.connect(self.db) as db:
            db.execute(statement, values)
        db.close()

    def rule(self, filter, source="schedule", id="rule0001", task="task0001", template=None,
             status="Active", deleted=None):
        self.sql("INSERT INTO triggers VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (id, source, filter, task, template, status, deleted))

    def task(self, id, due, status="To Do", lane="AI", dispatch=None, sessions=None, deleted=None):
        self.sql("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)", (id, status, lane, dispatch, sessions, due, deleted))

    def run_rules(self, now):
        """(lines printed, what was logged) of one pass."""
        log = io.StringIO()
        with redirect_stderr(log):
            lines = aw.run_rules(now)
        return lines, log.getvalue()

    def routed(self):
        return self.axon("route")

    def refuse(self, code=1):
        (self.bin / "axon-route-exit").write_text(str(code))


class FilterTests(Base):
    def test_a_filter_is_a_time_with_optional_days_zone_and_date_in_any_order(self):
        self.assertEqual(aw.parse_filter("09:05"), ((9, 5), None, None, None))
        self.assertEqual(aw.parse_filter("  2027-01-04  Mon,wed,SUN Europe/Paris\t23:59 "),
                         ((23, 59), {0, 2, 6}, ZoneInfo("Europe/Paris"), date(2027, 1, 4)))
        self.assertEqual(aw.parse_filter("fri 00:00")[1], {4})

    def test_anything_else_makes_the_filter_invalid(self):
        for text in (None, "", "mon", "9:00", "24:00", "09:60", "09:00 10:00", "09:00 funday", "09:00 mon,",
                     "09:00 mon tue", "09:00 Nowhere/Land", "09:00 ../etc/passwd", "09:00 UTC",
                     "09:00 Europe/Paris Asia/Tokyo", "09:00 2027-02-30", "09:00 2027-01-04 2027-01-05",
                     "09:00 now"):
            with self.subTest(text), self.assertRaises(ValueError):
                aw.parse_filter(text)


class ScheduleTests(RulesBase):
    def test_it_fires_from_its_time_for_fifteen_minutes(self):
        self.rule(f"09:00 {NY}")
        for moment in ("08:59:59", "09:15:01"):
            self.assertEqual(self.run_rules(at(f"2027-03-10 {moment}")), ([], ""))
        self.assertEqual(self.routed(), [])
        lines, _ = self.run_rules(at("2027-03-10 09:00:00"))
        self.assertEqual(self.routed(), [f"route task0001 --key rule-rule0001-20270310T1400 {SAY}"])
        self.assertEqual(len(lines), 1)
        self.assertIn("rule0001", lines[0])

    def test_the_last_second_of_the_window_still_fires(self):
        self.rule(f"09:00 {NY}")
        self.run_rules(at("2027-03-10 09:15:00"))
        self.assertEqual(len(self.routed()), 1)

    def test_an_occurrence_is_handed_over_once(self):
        self.rule(f"09:00 {NY}")
        self.run_rules(at("2027-03-10 09:00:30"))
        self.assertEqual(self.run_rules(at("2027-03-10 09:01:30")), ([], ""))
        self.assertEqual(len(self.routed()), 1)
        path = self.state / "rules" / "rule0001.json"
        self.assertEqual(json.loads(path.read_text()), {"fired": "20270310T1400"})
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual([entry.name for entry in path.parent.glob("*.json")], ["rule0001.json"])
        self.run_rules(at("2027-03-11 09:00:30"))
        self.assertEqual(self.routed()[1].split()[3], "rule-rule0001-20270311T1400")

    def test_yesterdays_occurrence_is_caught_up_after_midnight(self):
        self.rule(f"23:55 tue {NY}")  # 2027-03-09 is a Tuesday
        self.run_rules(at("2027-03-10 00:05:00"))
        self.assertEqual([call.split()[3] for call in self.routed()], ["rule-rule0001-20270310T0455"])

    def test_it_fires_only_on_its_weekdays(self):
        self.rule(f"09:00 mon,tue {NY}")
        self.run_rules(at("2027-03-10 09:01:00"))  # a Wednesday
        self.assertEqual(self.routed(), [])
        self.run_rules(at("2027-03-09 09:01:00"))
        self.assertEqual(len(self.routed()), 1)

    def test_a_wall_time_the_clock_change_skips_does_not_fire(self):
        self.rule(f"02:30 {NY}")
        gap = datetime(2027, 3, 14, 7, 30, tzinfo=timezone.utc).timestamp()  # 03:30 there; 02:30 never happens
        self.assertEqual(self.run_rules(gap + 60), ([], ""))
        self.assertEqual(self.routed(), [])
        self.run_rules(at("2027-03-15 02:31:00"))
        self.assertEqual(len(self.routed()), 1)

    def test_a_refused_hand_over_is_retried_inside_the_window(self):
        self.rule(f"09:00 {NY}")
        self.refuse()
        lines, log = self.run_rules(at("2027-03-10 09:00:10"))
        self.assertEqual(lines, [])
        self.assertIn("rule-rule0001-20270310T1400", log)
        self.assertFalse((self.state / "rules" / "rule0001.json").exists())
        self.refuse(0)
        self.assertEqual(len(self.run_rules(at("2027-03-10 09:01:10"))[0]), 1)
        self.run_rules(at("2027-03-10 09:02:10"))
        self.assertEqual(len(self.routed()), 2)
        self.refuse()
        self.run_rules(at("2027-03-11 09:20:00"))  # a refusal outside the window is not retried
        self.assertEqual(len(self.routed()), 2)

    def test_a_template_rule_asks_for_a_task_from_the_template(self):
        self.rule(f"09:00 {NY}", task=None, template="tmpl0001")
        self.run_rules(at("2027-03-10 09:00:00"))
        self.assertEqual(self.routed(), [f"route --template tmpl0001 --key rule-rule0001-20270310T1400 {SAY}"])

    def test_a_rule_needs_exactly_one_usable_target(self):
        for targets in ({"template": "tmpl0001"}, {"task": None}, {"task": ""}, {"task": "bad id; rm"},
                        {"task": None, "template": "--conversation"}, {"task": "-task001"}, {"task": "short"}):
            with self.subTest(targets):
                self.sql("DELETE FROM triggers")
                self.rule(f"09:00 {NY}", **targets)
                lines, log = self.run_rules(at("2027-03-10 09:00:00"))
                self.assertEqual((lines, self.routed(), log.count("\n")), ([], [], 1))
                self.assertIn("rule0001", log)

    def test_only_active_rows_that_are_not_deleted_are_rules(self):
        self.rule(f"09:00 {NY}", id="paused01", status="Paused")
        self.rule(f"09:00 {NY}", id="deleted1", deleted="2027-01-01T00:00:00.000Z")
        self.rule(f"09:00 {NY}", id="another1", source="email")
        self.assertEqual(self.run_rules(at("2027-03-10 09:00:00")), ([], ""))
        self.assertEqual(self.routed(), [])

    def test_a_bad_row_is_logged_once_and_does_not_stop_the_others(self):
        self.rule("whenever", id="badrule1")
        self.rule(f"09:00 {NY}", id="../../../x")
        self.rule(f"09:00 {NY}", id="bothrule", template="tmpl0001")
        self.rule(f"09:00 {NY}", source="due-date", id="nodate01")
        self.rule(f"09:00 {NY}")
        lines, log = self.run_rules(at("2027-03-10 09:00:00"))
        self.assertEqual((len(lines), len(self.routed())), (1, 1))
        self.assertEqual(sorted(line.split()[2] for line in log.splitlines()),
                         ["../../../x", "badrule1", "bothrule", "nodate01"])
        self.assertEqual([path.name for path in self.state.rglob("*.json")], ["rule0001.json"])

    def test_without_a_zone_the_hosts_local_time_counts(self):
        with patch.dict(os.environ, {"TZ": "Asia/Tokyo"}):
            time.tzset()
            self.rule("09:00")
            self.run_rules(at("2027-03-10 09:00:00", "UTC"))
            self.assertEqual(self.routed(), [])
            self.run_rules(at("2027-03-10 09:00:00", "Asia/Tokyo"))
        self.assertEqual([call.split()[3] for call in self.routed()], ["rule-rule0001-20270310T0000"])


class ZoneCommandTests(RulesBase):
    def zone_command(self, script):
        os.environ["VAGUS_ZONE_COMMAND"] = json.dumps(["/bin/sh", "-c", script])

    def test_the_zone_command_names_the_zone_of_a_rule_without_one(self):
        self.zone_command("echo Asia/Tokyo; echo ignored")
        self.rule("09:00")
        self.run_rules(at("2027-03-10 09:00:00", "UTC"))
        self.assertEqual(self.routed(), [])
        self.run_rules(at("2027-03-10 09:00:00", "Asia/Tokyo"))
        self.assertEqual(len(self.routed()), 1)

    def test_a_failing_zone_command_holds_the_rule_instead_of_using_the_host_zone(self):
        self.rule("09:00")
        self.rule("09:00 2027-01-04", source="due-date", id="duerule1")
        self.task("task0002", "2027-03-10")
        for script in ("echo Asia/Tokyo; exit 1", "echo Not/AZone", "true", "echo 'Asia/Tokyo x'"):
            with self.subTest(script):
                self.zone_command(script)
                lines, log = self.run_rules(at("2027-03-10 09:00:00", "UTC"))
                self.assertEqual((lines, self.routed()), ([], []))
                self.assertEqual(sorted(line.split()[2] for line in log.splitlines()), ["duerule1", "rule0001"])
                self.assertIn("held", log)
        for setting in ("not json", '["/nonexistent/zone-command"]'):
            with self.subTest(setting):
                os.environ["VAGUS_ZONE_COMMAND"] = setting
                lines, log = self.run_rules(at("2027-03-10 09:00:00", "UTC"))
                self.assertEqual((lines, self.routed()), ([], []))
                self.assertIn("held", log)

    def test_a_zone_in_the_filter_needs_no_zone_command(self):
        self.zone_command("exit 1")
        self.rule(f"09:00 {NY}")
        self.assertEqual(self.run_rules(at("2027-03-10 09:00:00"))[1], "")
        self.assertEqual(len(self.routed()), 1)


class DueDateTests(RulesBase):
    def setUp(self):
        super().setUp()
        self.rule(f"09:00 2027-01-04 {NY}", source="due-date", task=None)

    def due(self, now):
        """Task ids handed over in one pass."""
        before = len(self.routed())
        self.run_rules(now)
        return sorted(call.split()[1] for call in self.routed()[before:])

    def test_a_task_due_today_is_handed_to_axon(self):
        self.task("task0001", "2027-01-06")
        lines, log = self.run_rules(at("2027-01-06 10:00:00"))
        self.assertEqual(self.routed(), ["route task0001 --key due-task0001-2027-01-06 "
                                         "--say=vagus: this task reached its due date (trigger rule0001)."])
        self.assertEqual((len(lines), log), (1, ""))
        self.assertIn("task0001", lines[0])

    def test_only_open_unstarted_ai_tasks_due_between_since_and_today_qualify(self):
        self.task("due-today", "2027-01-06")
        self.task("overdue01", "2027-01-05")
        self.task("at-since1", "2027-01-04")
        self.task("blank-ok1", "2027-01-06", dispatch="", sessions="")
        self.task("too-old01", "2027-01-03")
        self.task("tomorrow1", "2027-01-07")
        self.task("deleted01", "2027-01-06", deleted="2027-01-05T00:00:00.000Z")
        self.task("finished1", "2027-01-06", status="Done")
        self.task("human-001", "2027-01-06", lane="Human")
        self.task("dispatch1", "2027-01-06", dispatch="queued")
        self.task("started01", "2027-01-06", sessions='["claude:abc"]')
        self.task("no-date01", None)
        self.task("no-date02", "")
        self.task("garbage01", "next week")
        self.task("garbage02", "2027-13-45")
        self.task("bad id 01", "2027-01-06")
        self.task("--template", "2027-01-06")
        lines, log = self.run_rules(at("2027-01-06 10:00:00"))
        self.assertEqual(sorted(call.split()[1] for call in self.routed()),
                         ["at-since1", "blank-ok1", "due-today", "overdue01"])
        self.assertEqual((len(lines), log), (1, ""))

    def test_the_day_turns_at_the_rules_time_not_at_midnight(self):
        self.task("task0001", "2027-01-06")
        self.assertEqual(self.due(at("2027-01-06 08:59:59")), [])
        self.assertEqual(self.due(at("2027-01-06 09:00:00")), ["task0001"])

    def test_the_rule_ignores_its_own_task_and_template(self):
        self.sql("UPDATE triggers SET task_id = 'task9999', template_id = 'tmpl9999'")
        self.task("task0001", "2027-01-06")
        self.assertEqual(self.due(at("2027-01-06 10:00:00")), ["task0001"])

    def test_a_due_datetime_waits_for_its_instant(self):
        self.task("utc-0001", "2027-01-06T15:00:00Z")  # 10:00 in the rule's zone
        self.task("offset01", "2027-01-07T02:00:00+09:00")  # 12:00 on the 6th there
        self.task("naive001", "2027-01-06T09:30:00")  # in the rule's zone
        self.assertEqual(self.due(at("2027-01-06 09:29:59")), [])
        self.assertEqual(self.due(at("2027-01-06 09:30:00")), ["naive001"])
        self.assertEqual(self.due(at("2027-01-06 09:59:59")), [])
        self.assertEqual(self.due(at("2027-01-06 10:00:00")), ["utc-0001"])
        self.assertEqual(self.due(at("2027-01-06 12:00:00")), ["offset01"])
        self.assertIn("route offset01 --key due-offset01-2027-01-06 ", self.routed()[-1])

    def test_a_due_datetime_counts_on_its_day_in_the_zone(self):
        self.task("late-utc", "2027-01-04T03:00:00Z")  # still the 3rd in the zone, before `since`
        self.task("early-01", "2027-01-07T00:30:00Z")  # the 6th in the zone
        self.assertEqual(self.due(at("2027-01-06 20:00:00")), ["early-01"])

    def test_a_task_is_handed_over_once_for_a_due_value(self):
        self.task("task0001", "2027-01-05")
        self.assertEqual(self.due(at("2027-01-06 10:00:00")), ["task0001"])
        self.assertEqual(self.run_rules(at("2027-01-06 10:01:00")), ([], ""))
        self.assertEqual(self.due(at("2027-01-07 10:00:00")), [])
        self.assertEqual(json.loads((self.state / "rules" / "rule0001.json").read_text()),
                         {"done": {"task0001": "2027-01-05"}})
        self.sql("UPDATE tasks SET due_date = '2027-01-07'")
        self.assertEqual(self.due(at("2027-01-07 10:00:00")), ["task0001"])

    def test_a_refused_hand_over_is_tried_again(self):
        self.task("task0001", "2027-01-06")
        self.refuse()
        lines, log = self.run_rules(at("2027-01-06 10:00:00"))
        self.assertEqual(lines, [])
        self.assertIn("due-task0001-2027-01-06", log)
        self.refuse(0)
        self.assertEqual(self.due(at("2027-01-06 10:01:00")), ["task0001"])
        self.assertEqual(self.due(at("2027-01-06 10:02:00")), [])

    def test_only_the_newest_2000_hand_overs_are_remembered(self):
        path = self.state / "rules" / "rule0001.json"
        path.parent.mkdir(parents=True)
        old = {"task0001": "2026-12-01"} | {f"old-{n:05}": "2026-12-01" for n in range(1999)}
        path.write_text(json.dumps({"done": old}))
        self.task("task0001", "2027-01-06")  # handed over again: as new as the next one
        self.task("task0002", "2027-01-06")
        self.due(at("2027-01-06 10:00:00"))
        done = json.loads(path.read_text())["done"]
        self.assertEqual((len(done), list(done)[0], list(done)[-2:]), (2000, "old-00001", ["task0001", "task0002"]))


class RunningTests(RulesBase):
    def setUp(self):
        super().setUp()
        self.rule(time.strftime("%H:%M Etc/UTC", time.gmtime(time.time() - 60)))  # fired a minute ago

    def test_vagus_rules_runs_one_pass_and_prints_each_rule_acted_on(self):
        self.rule("09:00 Etc/UTC 2027-01-01", id="quiet001", source="due-date")
        out = io.StringIO()
        with redirect_stdout(out):
            aw.main(["rules"])
        self.assertEqual(len(self.routed()), 1)
        self.assertEqual(len(out.getvalue().splitlines()), 1)
        self.assertIn("rule0001", out.getvalue())

    def test_vagus_rules_needs_soma(self):
        os.environ.pop("VAGUS_SOMA_COMMAND")
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            aw.main(["rules"])

    def test_the_worker_runs_rules_only_where_it_is_told_to(self):
        aw.main(["create-table"])
        aw.worker(once=True)
        self.assertEqual(self.routed(), [])
        os.environ["VAGUS_RULES"] = "1"
        with redirect_stdout(io.StringIO()) as out:
            aw.worker(once=True)
        self.assertEqual(len(self.routed()), 1)
        self.assertIn("rule0001", out.getvalue())

    def test_the_pass_is_due_at_most_once_a_minute_and_only_when_enabled(self):
        marks = {}
        self.assertFalse(aw.rules_due(marks, 1000))
        for value in ("0", "true", ""):
            os.environ["VAGUS_RULES"] = value
            self.assertFalse(aw.rules_due(marks, 1000))
        os.environ["VAGUS_RULES"] = "1"
        self.assertEqual([aw.rules_due(marks, now) for now in (1000, 1001, 1059, 1060, 1119, 1120)],
                         [True, False, False, True, False, True])
        os.environ["VAGUS_SOMA_COMMAND"] = ""
        self.assertFalse(aw.rules_due({}, 1000))

    def test_a_failing_pass_is_logged_and_does_not_raise(self):
        (self.bin / "soma-down").touch()
        log = io.StringIO()
        with redirect_stderr(log):
            aw.rules_pass(time.time())
        self.assertIn("database is locked", log.getvalue())
        self.assertEqual(self.routed(), [])
