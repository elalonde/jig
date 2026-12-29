"""jig orch: the activity file, the waits file, the stall and resumed lines, the status
lines of both, and the rollover of the session from inside its pane.

The state rule, the since of a state and the stall logic are tested as plain functions
with a given clock, given screens and given files. A few tests start the loop itself,
with the private tmux server and the double for claude of tests/test_jig_orch.py, and
a few run jig orch as a command.
"""

import contextlib
import datetime
import fcntl
import getpass
import io
import os
import pathlib
import re
import subprocess
import sys
import time
import types
import unittest
import uuid
from unittest import mock

from tests.support import BUSY_DELAY, TempTestCase, run, wait_for
from tests.test_jig_orch import (BATCH_DOUBLE, ORCH, PROJECT, SESSION, OrchTestCase,
                                 ReportTestCase, load_orch)
from tests.units_support import DIALOG_SCREEN

orch = load_orch()

OTHER = "other"
RULE = "─" * 60
BAR = "  ⏵⏵ auto mode on (shift+tab to cycle)"
RUNNING = "✽ Ruminating… (18s · ↓ 1.2k tokens)"
DONE_LINE = "✻ Baked for 24s · done 9:44 AM"
TASK_RUNNING = "✢ Running the tests of the supervisor loop… (2m 3s · ↓ 3.1k tokens)"
TASK_LIST = ["  ⎿  ☒ Read the brief", "     ☐ Run the tests of the supervisor loop",
             "     ☐ Write the report"]
POLL = 60.0


def screen(*lines):
    """A Claude Code screen: the given lines, then an empty input box and the bar."""
    return "\n".join(["● ready", *lines, "", RULE, "❯ ", RULE, BAR]) + "\n"


def labeled_screen(*lines, box="❯ "):
    """The screen of a session started with --remote-control: its name sits near the
    right end of the top rule of the input box, which holds box."""
    top = "─" * 190 + " demo-orch ─"
    return "\n".join(["● ready", *lines, "", top, box, "─" * 202, BAR]) + "\n"


def at(minutes):
    """A fixed clock: minutes after 2026-03-02 10:00 local time."""
    start = datetime.datetime(2026, 3, 2, 10, 0).astimezone()
    return start + datetime.timedelta(minutes=minutes)


class TestRunningTurn(unittest.TestCase):
    def test_spinner_line_just_above_the_box_is_a_running_turn(self):
        # The plain spinner line, and the active text of a task with several words and
        # its task list under it, each just above the input box, read as a running turn.
        self.assertTrue(orch.jig_tmux.running_turn(screen(RUNNING)))
        self.assertTrue(orch.jig_tmux.running_turn(screen(TASK_RUNNING, *TASK_LIST)))

    def test_done_line_and_a_spinner_line_quoted_far_above_are_no_running_turn(self):
        # The line left after a turn is no running turn. Nor is a spinner line that a
        # printed report quotes far above the box while the done line sits just above it.
        self.assertFalse(orch.jig_tmux.running_turn(screen(DONE_LINE)))
        quoted = [RUNNING] + [f"  line {number} of the printed report" for number in range(30)]
        self.assertFalse(orch.jig_tmux.running_turn(screen(*quoted, DONE_LINE)))

    def test_screen_without_an_input_box_shows_no_running_turn(self):
        self.assertFalse(orch.jig_tmux.running_turn(RUNNING + "\n" + DIALOG_SCREEN))


class TestActivityState(unittest.TestCase):
    def test_each_state_in_the_order_of_its_test(self):
        # A unit wins over everything; then a pane that is not live; then a dialog,
        # which is idle even with a spinner line above it once DIALOG_POLLS polls had
        # no input bar; then a running turn; else idle.
        dialog = RUNNING + "\n" + DIALOG_SCREEN
        polls = orch.jig_tmux.DIALOG_POLLS
        self.assertEqual(orch.activity_state(True, False, polls, None), "unit")
        self.assertEqual(orch.activity_state(False, False, 0, screen(RUNNING)), "down")
        self.assertEqual(orch.activity_state(False, True, polls, dialog), "idle")
        self.assertEqual(orch.activity_state(False, True, 0, screen(RUNNING)), "busy")
        self.assertEqual(orch.activity_state(False, True, 0, screen(DONE_LINE)), "idle")
        self.assertEqual(orch.activity_state(False, True, 0, None), "idle")


class TestRuleWithSessionName(unittest.TestCase):
    """The top rule of the input box can carry the session's name; the box, the running
    turn and the activity state are still read from the two rules around the box."""

    def test_rule_with_a_name_and_a_plain_rule_are_rules(self):
        # A rule with one name in it, and a rule alone with blanks around it, are rules.
        self.assertTrue(orch.jig_tmux.is_rule("─" * 190 + " demo-orch ─"))
        self.assertTrue(orch.jig_tmux.is_rule("  " + "─" * 200 + "  "))

    def test_rule_glyphs_in_a_sentence_two_names_or_other_glyphs_are_no_rule(self):
        # Rule glyphs inside a longer sentence, a rule with two names in it, and a line
        # of another box glyph are no rule, so ordinary screen text never bounds the box.
        jig_tmux = orch.jig_tmux
        self.assertFalse(jig_tmux.is_rule("the box ends at " + "─" * 20 + " and then the bar"))
        self.assertFalse(jig_tmux.is_rule("─" * 90 + " demo-orch " + "─" * 90 + " demo ─"))
        self.assertFalse(jig_tmux.is_rule("━" * 200))
        self.assertFalse(jig_tmux.is_rule("═" * 90 + " demo-orch ═"))

    def test_spinner_line_above_a_box_with_a_named_rule_is_a_running_turn(self):
        # The spinner line just above the box reads as a running turn, and the done line
        # left after the turn does not.
        self.assertTrue(orch.jig_tmux.running_turn(labeled_screen(RUNNING)))
        self.assertFalse(orch.jig_tmux.running_turn(labeled_screen(DONE_LINE)))

    def test_input_box_is_the_text_between_the_named_rule_and_the_bottom_rule(self):
        # An empty box gives only its prompt glyph, which holds no text that a send
        # waits to leave the box; a typed line gives that line and nothing else.
        self.assertEqual(orch.jig_tmux.input_box(labeled_screen(RUNNING)), "❯ ")
        typed = labeled_screen(DONE_LINE, box="❯ summarize the inbox")
        self.assertEqual(orch.jig_tmux.input_box(typed), "❯ summarize the inbox")

    def test_activity_state_with_a_named_rule(self):
        # With the input bar on screen, the spinner line makes the state busy and the
        # done line makes it idle.
        self.assertEqual(orch.activity_state(False, True, 0, labeled_screen(RUNNING)), "busy")
        self.assertEqual(orch.activity_state(False, True, 0, labeled_screen(DONE_LINE)), "idle")


def run_as_orchestrator(conf):
    """Name the running account as the orchestrator account in a conf file of the fixture.

    The activity files of other projects are read in the home of the orchestrator
    account; naming the running account keeps that home the fixture's HOME, and no
    real home is read.
    """
    text = conf.read_text(encoding="utf-8")
    assert "ORCH_ACCOUNT=orchestrator\n" in text, text
    conf.write_text(text.replace("ORCH_ACCOUNT=orchestrator\n",
                                 f"ORCH_ACCOUNT={getpass.getuser()}\n"), encoding="utf-8")


def accounts_a_and_b(case):
    """Make a and b the worker accounts of the fixture project, with a unit running in b.

    case is the running test: its conf file loses its worker accounts and names a as
    the spec account and b as the implementer, and the lock directory gets a lock of
    the unit u1 in b, started now.
    """
    conf = case.home / ".config" / "jig" / f"{PROJECT}.conf"
    text = re.sub(r"(?m)^(SPEC|IMPL|REV)_ACCOUNT=.*\n", "", conf.read_text(encoding="utf-8"))
    conf.write_text(text + "SPEC_ACCOUNT=a\nIMPL_ACCOUNT=b\n", encoding="utf-8")
    locks = case.tmp / "lock"
    locks.mkdir()
    (locks / f"{PROJECT}-b").write_text(
        f"session={PROJECT}-impl-u1\nstart={orch.now_text()}\n", encoding="utf-8")


def account_database(homes):
    """Return a stand-in for pwd.getpwnam that knows only the accounts of homes.

    homes maps each account name to its home folder; any other name is unknown.
    """
    def getpwnam(name):
        if name not in homes:
            raise KeyError(name)
        return types.SimpleNamespace(pw_dir=homes[name])

    return getpwnam


class TestUnitLock(TempTestCase):
    """The unit state, from the lock directory and the accounts of the conf file."""

    conf = {"ORCH_ACCOUNT": "orchestrator", "SPEC_ACCOUNT": "specwriter",
            "IMPL_ACCOUNT": "implementer", "REV_ACCOUNT": "specwriter reviewer"}

    def setUp(self):
        super().setUp()
        self.locks = self.tmp / "lock"
        self.locks.mkdir()
        patcher = mock.patch.dict(os.environ, {"JIG_LOCK_DIR": str(self.locks)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def lock(self, name, started, expected=None):
        session = f"{PROJECT}-impl-u1"
        (self.locks / name).write_text(f"session={session}\nstart={orch.stamp(started)}\n",
                                       encoding="utf-8")
        if expected is not None:
            (self.locks / f"{name}.expected").write_text(f"{expected}\n", encoding="utf-8")

    def test_fresh_lock_of_an_account_of_the_conf_file_is_a_unit(self):
        # A lock of the second reviewer account, 10 minutes old with 60 expected, and
        # a lock with no expected file at all, each make the state unit.
        self.lock(f"{PROJECT}-reviewer", at(0), 60)
        self.assertTrue(orch.unit_running(self.conf, PROJECT, at(10)))
        (self.locks / f"{PROJECT}-reviewer").unlink()
        self.lock(f"{PROJECT}-implementer", at(0))
        self.assertTrue(orch.unit_running(self.conf, PROJECT, at(1000)))

    def test_stale_lock_and_the_files_of_other_names_are_no_unit(self):
        # A lock past 3 times its expected minutes is the lock of a dead unit. The lock
        # of a project whose name starts with this one, an expected file alone, and a
        # lock of an account that the conf file does not name, are not this project's.
        self.lock(f"{PROJECT}-implementer", at(0), 30)
        self.assertTrue(orch.unit_running(self.conf, PROJECT, at(89)))
        self.assertFalse(orch.unit_running(self.conf, PROJECT, at(90)))
        (self.locks / f"{PROJECT}-implementer").unlink()
        self.lock(f"{PROJECT}-x-implementer", at(0), 60)
        (self.locks / f"{PROJECT}-specwriter.expected").write_text("60\n", encoding="utf-8")
        self.lock(f"{PROJECT}-somebody", at(0), 60)
        self.assertFalse(orch.unit_running(self.conf, PROJECT, at(1)))

    def test_a_freeze_of_the_host_beside_the_lock_keeps_a_late_unit(self):
        # A lock with 30 expected minutes is 100 minutes old, past its 90. A freeze file
        # beside it with 20 minutes of this start makes the limit 110 minutes, so the
        # unit still runs; the same lock with no freeze file, or with a file that does
        # not parse, is the lock of a dead unit.
        name = f"{PROJECT}-implementer"
        self.lock(name, at(0), 30)
        self.assertFalse(orch.unit_running(self.conf, PROJECT, at(100)))
        mark = int(at(0).timestamp())
        freeze = self.locks / f"{name}.freeze"
        freeze.write_text(f"{mark}\t{mark + 600}\t{mark + 1800}\n", encoding="utf-8")
        self.assertTrue(orch.unit_running(self.conf, PROJECT, at(100)))
        self.assertFalse(orch.unit_running(self.conf, PROJECT, at(110)))
        freeze.write_text(f"{mark}\t{mark + 600}\t{mark + 1800}\nnot a freeze\n",
                          encoding="utf-8")
        self.assertFalse(orch.unit_running(self.conf, PROJECT, at(100)))

    def test_a_conf_file_without_the_account_reads_the_lock_of_orchestrator(self):
        # A conf file with no ORCH_ACCOUNT takes the account orchestrator, as the stall
        # check does, so a fresh lock of that account is a unit; a conf file that names
        # another orchestrator account does not read that lock.
        unnamed = {key: value for key, value in self.conf.items() if key != "ORCH_ACCOUNT"}
        self.lock(f"{PROJECT}-orchestrator", at(0), 60)
        self.assertTrue(orch.unit_running(unnamed, PROJECT, at(10)))
        self.assertFalse(orch.unit_running({**unnamed, "ORCH_ACCOUNT": "boss"}, PROJECT,
                                           at(10)))


class TestSince(unittest.TestCase):
    def test_since_stays_while_the_state_stays_and_changes_with_it(self):
        first = orch.kept_since(None, "idle", at(0), POLL)
        self.assertEqual(first, at(0))
        self.assertEqual(orch.kept_since(("idle", first, at(0)), "idle", at(1), POLL), at(0))
        self.assertEqual(orch.kept_since(("idle", at(0), at(1)), "busy", at(2), POLL), at(2))

    def test_restart_keeps_the_since_of_a_fresh_old_file_only(self):
        # The old file was written 3 polls ago: kept. Written 4 polls ago, as by a
        # loop that was killed: a new since.
        old = ("idle", at(0), at(10))
        self.assertEqual(orch.kept_since(old, "idle", at(13), POLL), at(0))
        self.assertEqual(orch.kept_since(old, "idle", at(14), POLL), at(14))

    def test_activity_line_parses_and_a_bad_line_does_not(self):
        line = f"idle\t{orch.stamp(at(0))}\t{orch.stamp(at(1))}\n"
        self.assertEqual(orch.parse_activity(line), ("idle", at(0), at(1)))
        for bad in ("", "idle\n", line + line, line.replace("idle", "asleep"),
                    line.rstrip("\n"), "idle\t2026-03-02T10:00:00\t2026-03-02T10:01:00\n"):
            self.assertIsNone(orch.parse_activity(bad), repr(bad))


class TestStalls(unittest.TestCase):
    """The stall and resumed lines of one waiting loop, one activity poll a minute."""

    def setUp(self):
        self.stalls = orch.Stalls(15 * 60, POLL)
        self.waits = [(OTHER, orch.stamp(at(0)), "the step 10 block")]
        self.found = (None, "missing")
        self.minute = 0
        # Whether the other loop goes on writing its file each minute.
        self.writing = True

    def other(self, state, since):
        """The other project's activity file as its loop writes it this minute."""
        self.found = ((state, at(since), at(self.minute)), None)

    def step(self, minutes=1):
        """Run the given minutes of polls; return the lines they sent."""
        lines = []
        for _ in range(minutes):
            self.minute += 1
            if self.writing and self.found[0] is not None:
                self.found = ((*self.found[0][:2], at(self.minute)), None)
            lines += self.stalls.step(self.waits, lambda other: self.found, at(self.minute))
        return lines

    def test_idle_past_the_stall_time_sends_one_stall_line_over_many_polls(self):
        self.other("idle", 0)
        self.assertEqual(self.step(14), [])
        self.assertEqual(self.step(1),
                         ["stall: other idle since 10:00 (waits on: the step 10 block)"])
        self.assertEqual(self.step(30), [])

    def test_stale_or_missing_activity_file_counts_as_down(self):
        # The other loop wrote its file at minute 0 and then nothing: after 3 polls it
        # is down since minute 0, and stalls at minute 15.
        self.found, self.writing = (("busy", at(0), at(0)), None), False
        self.assertEqual(self.step(14), [])
        self.assertEqual(self.step(1),
                         ["stall: other down since 10:00 (waits on: the step 10 block)"])
        missing = orch.Stalls(15 * 60, POLL)
        lines = [missing.step(self.waits, lambda other: (None, "missing"), at(minute))
                 for minute in range(5, 25)]
        self.assertEqual(lines[15], ["stall: other down since 10:05 (waits on: the step 10 "
                                     "block)"])
        self.assertEqual(sum(lines, []), lines[15])

    def test_busy_then_idle_then_busy_on_3_polls_sends_stall_then_resumed(self):
        self.other("busy", 0)
        self.assertEqual(self.step(5), [])
        self.other("idle", 5)
        self.assertEqual(self.step(15), ["stall: other idle since 10:05 (waits on: the step "
                                         "10 block)"])
        self.other("busy", 20)
        self.assertEqual(self.step(2), [])
        self.assertEqual(self.step(1), ["resumed: other busy"])
        # A later stall gets a line of its own.
        self.other("idle", 23)
        self.assertEqual(self.step(15), ["stall: other idle since 10:23 (waits on: the step "
                                         "10 block)"])

    def test_short_busy_between_two_idles_sends_neither_resumed_nor_a_second_stall(self):
        # The other orchestrator takes a one-minute turn on the stall line of its own
        # loop, then waits again: the stall goes on, and nothing more is sent.
        self.other("idle", 0)
        self.assertEqual(len(self.step(15)), 1)
        self.other("busy", 15)
        self.assertEqual(self.step(1), [])
        self.other("idle", 16)
        self.assertEqual(self.step(40), [])

    def test_unit_never_stalls_and_ends_a_stall_at_once(self):
        self.other("unit", 0)
        self.assertEqual(self.step(60), [])
        self.other("idle", 60)
        self.assertEqual(len(self.step(15)), 1)
        self.other("unit", 75)
        self.assertEqual(self.step(1), ["resumed: other unit"])

    def test_cleared_wait_sends_nothing_more(self):
        self.other("idle", 0)
        self.assertEqual(len(self.step(15)), 1)
        self.waits = []
        self.other("busy", 15)
        self.assertEqual(self.step(10), [])
        self.other("idle", 25)
        self.assertEqual(self.step(30), [])

    def test_stall_since_another_day_names_the_date(self):
        self.assertEqual(orch.clock(at(0), at(60)), "10:00")
        self.assertEqual(orch.clock(at(0), at(24 * 60)), "2026-03-02 10:00")


class TestIdle(TempTestCase):
    """The idle event of the loop's own project, one activity poll a minute from 10:00,
    with a stall time of 15 minutes and a loop that started at 10:00."""

    def setUp(self):
        super().setUp()
        self.idle = orch.Idle(PROJECT, 15 * 60, at(0))
        self.waiting = self.tmp / "waiting"
        self.minute = 0
        # When the loop last appended a report line, as the loop passes it to each poll.
        self.report = None

    def polls(self, state, minutes=1):
        """Run the given minutes of polls in one state, the first at the current
        minute; return the events they sent."""
        lines = []
        for _ in range(minutes):
            line = self.idle.step(state, self.waiting, at(self.minute), self.report)
            self.minute += 1
            if line:
                lines.append(line)
        return lines

    def event(self, since):
        return (f"idle: no unit since {since}; start the next step, or write why you wait "
                f"in ~/ws/reviews/{PROJECT}/orch/waiting")

    def touch(self, moment):
        """Write the waiting file and give it this modification time, as touch -d does."""
        self.waiting.write_text(f"{orch.stamp(moment)} waits on Eric: a yes\n",
                                encoding="utf-8")
        result = run(["touch", "-d", orch.stamp(moment), self.waiting])
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_idle_session_gives_one_event_after_the_stall_time_and_no_second(self):
        # An idle session with no lock: the period starts at the poll of 10:00, and the
        # event comes at 10:15, with the start of the loop as the last end of a unit;
        # then nothing while it stays idle: a second poll after the event gives no
        # second event.
        self.assertEqual(self.polls("idle", 15), [])
        self.assertEqual(self.polls("idle"), [self.event("10:00")])
        self.assertEqual(self.polls("idle"), [])
        self.assertEqual(self.polls("down", 60), [])

    def test_one_or_two_busy_polls_keep_the_period_and_give_no_second_event(self):
        # A turn of two polls before the stall time does not move the start of the
        # period; two after the event, as the turn that reads it, give no second one.
        self.assertEqual(self.polls("idle", 5), [])
        self.assertEqual(self.polls("busy", 2), [])
        self.assertEqual(self.polls("idle", 9), [self.event("10:00")])
        self.assertEqual(self.minute, 16)
        self.assertEqual(self.polls("busy", 2), [])
        self.assertEqual(self.polls("idle", 30), [])
        self.assertEqual(self.polls("busy", 2) + self.polls("idle", 30), [])

    def test_three_busy_polls_in_a_row_and_a_new_period_give_a_second_event(self):
        self.assertEqual(len(self.polls("idle", 16)), 1)
        # The third busy poll in a row, at 10:18, ends the period; the next one starts
        # at 10:19 and reaches the stall time at 10:34.
        self.assertEqual(self.polls("busy", 3), [])
        self.assertEqual(self.polls("idle", 15), [])
        self.assertEqual(self.polls("idle"), [self.event("10:00")])

    def test_unit_poll_ends_the_period_and_the_next_event_names_its_end(self):
        self.assertEqual(len(self.polls("idle", 16)), 1)
        # The last unit poll is at 10:20; the next period starts at 10:21.
        self.assertEqual(self.polls("unit", 5), [])
        self.assertEqual(self.polls("idle", 15), [])
        self.assertEqual(self.polls("idle"), [self.event("10:20")])

    def test_waiting_file_newer_than_the_last_end_holds_and_an_older_one_does_not(self):
        # A file from 09:59, before the start of the loop, holds no wait; one from
        # 10:00:30 holds the wait of the next period, so it gives no event.
        self.touch(at(-1))
        self.assertEqual(self.polls("idle", 16), [self.event("10:00")])
        self.assertEqual(self.polls("busy", 3), [])
        self.touch(at(0) + datetime.timedelta(seconds=30))
        self.assertEqual(self.polls("idle", 40), [])

    def test_waiting_file_written_after_the_last_unit_poll_holds_a_wait(self):
        # The worker closes and the orchestrator writes the file between the last unit
        # poll, at 10:02, and the next poll, at 10:03: the wait holds.
        self.assertEqual(self.polls("unit", 3), [])
        self.touch(at(2) + datetime.timedelta(seconds=40))
        self.assertEqual(self.polls("idle", 40), [])
        # Once the file is gone, the same period sends its one event.
        self.waiting.unlink()
        self.assertEqual(self.polls("idle"), [self.event("10:02")])
        self.assertEqual(self.polls("idle", 5), [])

    def test_a_report_after_the_waiting_file_starts_the_stall_time_again(self):
        # The waiting file of 10:00:30, after the start of the loop, holds a wait: no
        # event in two stall times. The loop's report line of 10:30:30 ends that wait,
        # and the event comes one stall time after the report, at the poll of 10:46,
        # and not before. A loop started again at 10:50 with the same file and no report
        # yet sends the event one stall time after its start: the file is older than
        # that start, so it holds no wait, as before reports ended waits.
        self.touch(at(0) + datetime.timedelta(seconds=30))
        self.assertEqual(self.polls("idle", 31), [])
        self.report = at(30) + datetime.timedelta(seconds=30)
        self.assertEqual(self.polls("idle", 15), [])
        self.assertEqual(self.polls("idle"), [self.event("10:00")])
        self.assertEqual(self.polls("idle", 30), [])
        self.idle, self.report, self.minute = orch.Idle(PROJECT, 15 * 60, at(50)), None, 50
        self.assertEqual(self.polls("idle", 15), [])
        self.assertEqual(self.polls("idle"), [self.event("10:50")])

    def test_a_waiting_file_written_after_the_report_holds_a_wait_again(self):
        # The report of 10:30:30 ended the wait of the first file; the orchestrator
        # then writes a new reason at 10:35:30, which holds the event back again.
        self.touch(at(0) + datetime.timedelta(seconds=30))
        self.assertEqual(self.polls("idle", 31), [])
        self.report = at(30) + datetime.timedelta(seconds=30)
        self.assertEqual(self.polls("idle", 5), [])
        self.touch(at(35) + datetime.timedelta(seconds=30))
        self.assertEqual(self.polls("idle", 40), [])

    def test_last_end_of_a_unit_on_another_day_names_the_date(self):
        self.minute = 24 * 60
        self.assertEqual(self.polls("idle", 16), [self.event("2026-03-02 10:00")])


class TestAccountIdle(TempTestCase):
    """The idle line of each worker account, one activity poll a minute from 10:00, with
    a stall time of 15 minutes and a loop that started at 10:00. The worker accounts are
    a and b, the orchestrator account is o, and the session is idle at each poll; the
    locks and account files are fixtures, read as the loop reads them."""

    conf = {"ORCH_ACCOUNT": "o", "SPEC_ACCOUNT": "a", "IMPL_ACCOUNT": "b"}

    def setUp(self):
        super().setUp()
        self.locks = self.tmp / "lock"
        self.locks.mkdir()
        self.batches = self.tmp / "batch"
        self.batches.mkdir()
        patcher = mock.patch.dict(os.environ, {"JIG_LOCK_DIR": str(self.locks),
                                               "JIG_BATCH_DIR": str(self.batches)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.waiting = self.tmp / "waiting"
        self.start_loop(0)

    def start_loop(self, minute):
        """Start the memory of a loop at this minute, as a new loop would."""
        self.minute = minute
        self.idle = orch.Idle(PROJECT, 15 * 60, at(minute))
        self.accounts = orch.AccountIdle(PROJECT, 15 * 60, at(minute))
        # When the loop last appended a report line: a new loop has none.
        self.report = None

    def polls(self, minutes=1):
        """Run the given minutes of polls, the first at the current minute; return the
        lines of the accounts and the idle events of the project that they sent."""
        lines = []
        for _ in range(minutes):
            now = at(self.minute)
            busy = orch.busy_accounts(self.conf, PROJECT, now)
            lines += self.accounts.step(orch.jig_units.accounts(self.conf), busy,
                                        self.waiting, now, self.report)
            event = self.idle.step("unit" if busy else "idle", self.waiting, now,
                                   self.report)
            if event:
                lines.append(event)
            self.minute += 1
        return lines

    def line(self, account, since):
        return (f"idle: {account}: no unit since {since}; start the next step, or write "
                f"why you wait in ~/ws/reviews/{PROJECT}/orch/waiting")

    def lock(self, account, started=None, expected=None):
        path = self.locks / f"{PROJECT}-{account}"
        path.write_text(f"session={PROJECT}-impl-u1\n"
                        f"start={orch.stamp(started or at(self.minute))}\n",
                        encoding="utf-8")
        if expected is not None:
            path.with_name(f"{path.name}.expected").write_text(f"{expected}\n",
                                                               encoding="utf-8")

    def unlock(self, account):
        (self.locks / f"{PROJECT}-{account}").unlink()

    def touch(self, moment):
        """Write the waiting file with this modification time, as touch -d does."""
        self.waiting.write_text(f"{orch.stamp(moment)} waits on Eric: a yes\n",
                                encoding="utf-8")
        result = run(["touch", "-d", orch.stamp(moment), self.waiting])
        self.assertEqual(result.returncode, 0, result.stderr)

    def account_file(self, account, pid):
        (self.batches / f"{PROJECT}-{account}").write_text(f"{pid} rows.tsv\n",
                                                           encoding="utf-8")

    def process(self, command):
        process = subprocess.Popen(command)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def test_an_idle_account_beside_a_unit_gives_one_line_after_the_stall_time(self):
        # b runs a unit from 10:00 and a has none: nothing before 10:15, then the line
        # of a with the start of the loop, and no second line in the same period. b is
        # busy and o is no worker account, so neither gets a line; a unit runs, so the
        # project has no idle event.
        self.lock("b")
        self.assertEqual(self.polls(15), [])
        self.assertEqual(self.polls(), [self.line("a", "10:00")])
        self.assertEqual(self.polls(60), [])

    def test_a_waiting_file_newer_than_the_last_end_in_the_account_holds_the_line(self):
        # a is busy at the polls of 10:00 and 10:01, its last end of a unit. A waiting
        # file from 10:01:30 holds a wait for a; one from 10:00:30, before that end,
        # does not, and the line comes one stall time after 10:02, the first poll at
        # which a was idle.
        for moment, lines in ((at(1) + datetime.timedelta(seconds=30), []),
                              (at(0) + datetime.timedelta(seconds=30),
                               [self.line("a", "10:01")])):
            with self.subTest(waiting=orch.stamp(moment)):
                self.start_loop(0)
                self.lock("b")
                self.lock("a")
                self.assertEqual(self.polls(2), [])
                self.unlock("a")
                self.touch(moment)
                self.assertEqual(self.polls(15), [])
                self.assertEqual(self.polls(40), lines)
                self.unlock("b")

    def test_a_report_after_the_waiting_file_ends_its_wait_for_the_line_of_an_account(self):
        # b runs a unit from 10:00, a has none, and a waiting file of 10:00:30 holds a
        # wait: no line of a in two stall times. The loop's report line of 10:30:30 ends
        # that wait. The line of a waits until every poll of the stall time came after
        # the report, so it comes at 10:46, the first poll after 10:45:30, and names the
        # start of the loop. A waiting file written again at 10:35:30, after the report,
        # holds the line back again.
        for rewritten in (False, True):
            with self.subTest(rewritten=rewritten):
                self.start_loop(0)
                self.lock("b")
                self.touch(at(0) + datetime.timedelta(seconds=30))
                self.assertEqual(self.polls(31), [])
                self.report = at(30) + datetime.timedelta(seconds=30)
                if rewritten:
                    self.assertEqual(self.polls(5), [])
                    self.touch(at(35) + datetime.timedelta(seconds=30))
                    self.assertEqual(self.polls(40), [])
                else:
                    self.assertEqual(self.polls(15), [])
                    self.assertEqual(self.polls(), [self.line("a", "10:00")])
                    self.assertEqual(self.polls(30), [])
                self.unlock("b")

    def test_an_account_named_while_the_loop_runs_gets_its_line_from_its_first_poll(self):
        # b runs a unit from 10:00; the conf file names c as a second implementer from
        # the poll of 10:05. a gets its line at 10:15, with the start of the loop; c gets
        # its line one stall time after 10:05, and not before, naming 10:05. A unit of c
        # from 10:21 to 10:22 ends its period, and the next line of c names 10:22.
        self.lock("b")
        self.assertEqual(self.polls(5), [])
        self.conf = {**self.conf, "IMPL_ACCOUNT": "b c"}
        self.assertEqual(self.polls(10), [])
        self.assertEqual(self.polls(), [self.line("a", "10:00")])
        self.assertEqual(self.polls(4), [])
        self.assertEqual(self.polls(), [self.line("c", "10:05")])
        self.lock("c")
        self.assertEqual(self.polls(2), [])
        self.unlock("c")
        self.assertEqual(self.polls(15), [])
        self.assertEqual(self.polls(), [self.line("c", "10:22")])

    def test_an_account_no_key_names_gets_no_line_and_named_again_starts_new(self):
        # b runs a unit, and the conf file drops a at 10:05, before its line: no line of
        # a in an hour. Named again at 11:05, a is a new account: its line comes one
        # stall time later and names 11:05, not the start of the loop. A waiting file of
        # 10:30, older than that poll, holds no wait for it.
        self.lock("b")
        self.assertEqual(self.polls(5), [])
        self.conf = {"ORCH_ACCOUNT": "o", "IMPL_ACCOUNT": "b"}
        self.touch(at(30))
        self.assertEqual(self.polls(60), [])
        self.conf = {**self.conf, "SPEC_ACCOUNT": "a"}
        self.assertEqual(self.polls(15), [])
        self.assertEqual(self.polls(), [self.line("a", "11:05")])

    def test_with_no_unit_in_any_account_only_the_idle_event_of_the_project_comes(self):
        self.assertEqual(self.polls(60), [
            f"idle: no unit since 10:00; start the next step, or write why you wait "
            f"in ~/ws/reviews/{PROJECT}/orch/waiting"])

    def test_a_unit_in_the_account_ends_its_period_and_the_next_line_names_its_end(self):
        # After the line of a at 10:15, a runs a unit from 10:16 to its last poll at
        # 10:19. The next period starts at 10:20 and gives its line at 10:35 with the
        # new last end. A unit of a at 10:36 starts a period at 10:37, and a unit of a
        # that starts before its stall time, at 10:45, gives no line in that period.
        self.lock("b")
        self.assertEqual(self.polls(16), [self.line("a", "10:00")])
        self.lock("a")
        self.assertEqual(self.polls(4), [])
        self.unlock("a")
        self.assertEqual(self.polls(15), [])
        self.assertEqual(self.polls(), [self.line("a", "10:19")])
        self.assertEqual(self.minute, 36)
        self.lock("a")
        self.assertEqual(self.polls(), [])
        self.unlock("a")
        self.assertEqual(self.polls(8), [])
        self.lock("a")
        self.assertEqual(self.polls(60), [])

    def test_a_lock_of_the_account_past_its_age_does_not_make_it_busy(self):
        # The lock of a is 200 minutes old with 30 expected, past 3 times that, so it
        # is the lock of a dead unit.
        self.lock("b")
        self.lock("a", started=at(-200), expected=30)
        self.assertEqual(self.polls(15), [])
        self.assertEqual(self.polls(), [self.line("a", "10:00")])

    def test_a_restarted_loop_gives_the_line_once_more_a_stall_time_after_its_start(self):
        self.lock("b")
        self.assertEqual(self.polls(16), [self.line("a", "10:00")])
        self.start_loop(20)
        self.assertEqual(self.polls(15), [])
        self.assertEqual(self.polls(), [self.line("a", "10:20")])

    def test_a_unit_that_starts_in_another_account_starts_the_count_of_the_stall_time(self):
        # No unit from 10:00 to 10:15 gives the idle event of the project at 10:15.
        # b starts at 10:16: the line of a comes one stall time after that poll, at
        # 10:31, and not at once, still with the start of the loop as its last end.
        self.assertEqual(len(self.polls(16)), 1)
        self.lock("b")
        self.assertEqual(self.polls(15), [])
        self.assertEqual(self.polls(), [self.line("a", "10:00")])

    def test_an_account_file_of_a_running_batch_holds_back_the_line(self):
        # The account file of a names a running fake jig batch: no line in two stall
        # times. Once the batch removes the file, the line comes at the next poll. A
        # file whose pid is another process holds back nothing.
        script = self.tmp / "bin" / "jig-batch"
        script.parent.mkdir(exist_ok=True)
        script.write_text(BATCH_DOUBLE, encoding="utf-8")
        script.chmod(0o755)
        self.account_file("a", self.process([str(script)]).pid)
        self.lock("b")
        self.assertEqual(self.polls(30), [])
        (self.batches / f"{PROJECT}-a").unlink()
        self.assertEqual(self.polls(), [self.line("a", "10:00")])
        self.start_loop(0)
        self.account_file("a", self.process(["sleep", "600"]).pid)
        self.assertEqual(self.polls(15), [])
        self.assertEqual(self.polls(), [self.line("a", "10:00")])


class TestAccountIdleInTheLoop(OrchTestCase):
    """One activity poll of an in-process loop, with the worker accounts a and b."""

    def test_a_busy_session_does_not_hold_back_the_line_of_an_account(self):
        # The session shows a running turn at the poll, and b runs a unit: with a stall
        # time of 0, the poll queues the line of a, the idle account, and nothing else.
        accounts_a_and_b(self)
        (self.reviews / "orch").mkdir()
        with mock.patch.dict(os.environ, self.base_env(), clear=True):
            loop = orch.Orch(PROJECT)
            loop.queue, loop.read_state = [], "busy"
            loop.activity_poll, loop.next_activity = POLL, 0
            started = datetime.datetime.now().astimezone()
            loop.idle = orch.Idle(PROJECT, 0, started)
            loop.account_idle = orch.AccountIdle(PROJECT, 0, started)
            # The parts of the poll that this test does not look at are left out.
            with mock.patch.object(loop, "watch_watcher"), \
                    mock.patch.object(loop, "judge_others"), \
                    mock.patch.object(loop, "write_activity"):
                loop.watch_activity()
        self.assertEqual([line for line, _ in loop.queue], [
            f"idle: a: no unit since {orch.clock(started, started)}; start the next "
            f"step, or write why you wait in ~/ws/reviews/{PROJECT}/orch/waiting"])

    def conf_lines(self):
        return [line.split(" ", 1)[1] for line in self.log().splitlines()
                if line.split(" ", 1)[1:] and line.split(" ", 1)[1].startswith("conf: ")]

    def test_a_conf_file_that_cannot_be_read_keeps_the_accounts_of_the_last_read(self):
        # a runs a unit at the first poll and b at every poll. Then the conf file
        # cannot be read, by its mode or as text with no REPO, and a's unit ends: with
        # a stall time of 0, the next poll still queues the line of a, as the accounts
        # of the first poll stay. Three polls of failed reads log one line, and the
        # first poll that reads the file again logs one line "conf: read again".
        conf = self.home / ".config" / "jig" / f"{PROJECT}.conf"
        accounts_a_and_b(self)
        good = conf.read_text(encoding="utf-8")
        cases = [("no REPO", lambda: conf.write_text(
            re.sub(r"(?m)^REPO=.*\n", "", good), encoding="utf-8"),
            "sets no REPO")]
        if os.geteuid() != 0:
            # root reads a file of any mode
            cases.append(("mode 0", lambda: conf.chmod(0), "Permission denied"))
        (self.reviews / "orch").mkdir()
        lock_a = self.tmp / "lock" / f"{PROJECT}-a"
        for case, spoil, reason in cases:
            with self.subTest(case=case):
                (self.reviews / "orch" / "supervisor.log").unlink(missing_ok=True)
                lock_a.write_text(f"session={PROJECT}-impl-u2\nstart={orch.now_text()}\n",
                                  encoding="utf-8")
                with mock.patch.dict(os.environ, self.base_env(), clear=True):
                    loop = orch.Orch(PROJECT)
                    loop.queue, loop.read_state = [], "idle"
                    loop.activity_poll = POLL
                    started = datetime.datetime.now().astimezone()
                    loop.idle = orch.Idle(PROJECT, 3600, started)
                    loop.account_idle = orch.AccountIdle(PROJECT, 0, started)

                    def poll():
                        loop.next_activity = 0
                        with mock.patch.object(loop, "watch_watcher"), \
                                mock.patch.object(loop, "judge_others"), \
                                mock.patch.object(loop, "write_activity"):
                            loop.watch_activity()

                    poll()
                    self.assertEqual(loop.queue, [])
                    spoil()
                    lock_a.unlink()
                    for _ in range(3):
                        poll()
                    [line] = [line for line, _ in loop.queue]
                    self.assertRegex(line, r"^idle: a: no unit since \d\d:\d\d; start ")
                    [failed] = self.conf_lines()
                    self.assertRegex(failed, rf"^conf: cannot read {re.escape(str(conf))}: "
                                             rf".*{reason}.*; the role keys of "
                                             rf"\d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\d.* stay$")
                    conf.chmod(0o644)
                    conf.write_text(good, encoding="utf-8")
                    poll()
                    poll()
                    self.assertEqual(self.conf_lines()[1:], ["conf: read again"])


class TestStallTime(TempTestCase):
    def conf(self, text):
        (self.tmp / "host.conf").write_text(text, encoding="utf-8")
        return orch.stall_time(self.tmp)

    def test_key_of_the_host_config_and_its_default(self):
        self.assertEqual(orch.stall_time(self.tmp), (900.0, None))
        self.assertEqual(self.conf("# the host\nHEAVY_SLOTS=1\n"), (900.0, None))
        self.assertEqual(self.conf("ORCH_STALL_MINUTES = 5\n"), (300.0, None))

    def test_bad_value_or_unreadable_file_uses_15_minutes_with_a_problem(self):
        for value in ("abc", "0", "-3", "1.5", ""):
            seconds, problem = self.conf(f"ORCH_STALL_MINUTES={value}\n")
            self.assertEqual(seconds, 900.0, value)
            self.assertIn("is not a whole number of 1 or more", problem)
        (self.tmp / "host.conf").unlink()
        (self.tmp / "host.conf").mkdir()
        seconds, problem = orch.stall_time(self.tmp)
        self.assertEqual(seconds, 900.0)
        self.assertIn("cannot read", problem)


class TestStallAccount(OrchTestCase):
    """The home in which the stall check reads the activity files of other projects."""

    def stall_lines(self, conf_text):
        """Run one activity poll of an in-process loop with this conf file and return the
        lines it queues. The account database knows only the account orchestrator,
        whose home is a fixture folder apart from HOME, and the loop runs in another
        account."""
        conf = self.home / ".config" / "jig" / f"{PROJECT}.conf"
        conf.write_text(conf_text, encoding="utf-8")
        getpwnam = account_database({"orchestrator": str(self.orch_home)})
        env = self.base_env()
        env.update(LOGNAME="fixture-runner", USER="fixture-runner")
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("pwd.getpwnam", getpwnam):
            loop = orch.Orch(PROJECT)
            # A stall time of one minute, with polls of a minute.
            loop.stalls = orch.Stalls(60, POLL)
            loop.queue = []
            loop.waits_file.parent.mkdir(parents=True, exist_ok=True)
            loop.waits_file.write_text(f"{OTHER}\t{orch.stamp(self.now)}\tthe block\n",
                                       encoding="utf-8")
            loop.watch_waits(self.now)
        return [line for line, _ in loop.queue]

    def test_a_conf_file_without_the_account_reads_the_home_of_orchestrator(self):
        # The other project has sat idle for two hours by its file in the home of the
        # account orchestrator, and HOME holds no such file. A conf file without
        # ORCH_ACCOUNT gives the same stall line, idle and not down, as one with
        # ORCH_ACCOUNT=orchestrator.
        self.now = datetime.datetime.now().astimezone()
        self.orch_home = self.tmp / "orchestrator-home"
        theirs = self.orch_home / "ws" / "reviews" / OTHER / "orch"
        theirs.mkdir(parents=True)
        since = self.now - datetime.timedelta(hours=2)
        (theirs / "activity").write_text(
            f"idle\t{orch.stamp(since)}\t{orch.stamp(self.now)}\n", encoding="utf-8")
        conf = self.home / ".config" / "jig" / f"{PROJECT}.conf"
        text = conf.read_text(encoding="utf-8")
        self.assertIn("ORCH_ACCOUNT=orchestrator\n", text)
        named = self.stall_lines(text)
        unnamed = self.stall_lines(text.replace("ORCH_ACCOUNT=orchestrator\n", ""))
        self.assertEqual(named, [f"stall: {OTHER} idle since {orch.clock(since, self.now)} "
                                 f"(waits on: the block)"])
        self.assertEqual(unnamed, named)


class TestOrchestratorHome(OrchTestCase):
    """status and wait-on read the activity file of another project where the stall
    check reads it: in the home of the account that ORCH_ACCOUNT names."""

    def setUp(self):
        super().setUp()
        # The account database knows only the account boss, whose home is a fixture
        # folder apart from HOME; the commands run in another account.
        self.boss_home = self.tmp / "boss-home"
        self.now = datetime.datetime.now().astimezone()
        self.since = self.now - datetime.timedelta(hours=2)
        theirs = self.boss_home / "ws" / "reviews" / OTHER / "orch"
        theirs.mkdir(parents=True)
        (theirs / "activity").write_text(
            f"idle\t{orch.stamp(self.since)}\t{orch.stamp(self.now)}\n", encoding="utf-8")
        # HOME holds the directory of the same project with no activity file: a command
        # that read there would show no activity file, and wait-on would warn.
        (self.home / "ws" / "reviews" / OTHER / "orch").mkdir(parents=True)
        conf = self.home / ".config" / "jig" / f"{PROJECT}.conf"
        text = conf.read_text(encoding="utf-8")
        self.assertIn("ORCH_ACCOUNT=orchestrator\n", text)
        conf.write_text(text.replace("ORCH_ACCOUNT=orchestrator\n", "ORCH_ACCOUNT=boss\n"),
                        encoding="utf-8")
        (self.reviews / "orch").mkdir()
        (self.reviews / "orch" / "waits").write_text(
            f"{OTHER}\t{orch.stamp(self.now)}\ta block\n", encoding="utf-8")

    def in_process(self, call, known=True):
        """Run call with the fixture's environment and account database; return what it
        printed. With known false, the database does not know the account boss."""
        getpwnam = account_database({"boss": str(self.boss_home)} if known else {})
        env = self.base_env()
        env.update(LOGNAME="fixture-runner", USER="fixture-runner")
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("pwd.getpwnam", getpwnam), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            call()
        return out.getvalue()

    def test_status_and_wait_on_show_the_file_in_the_home_of_the_account(self):
        shown = f"waits on {OTHER}: idle since {orch.stamp(self.since)};"
        status = self.in_process(lambda: orch.Orch(PROJECT).status(POLL))
        self.assertIn(shown, status)
        listed = self.in_process(lambda: orch.wait_on(PROJECT, [], POLL))
        self.assertIn(shown, listed)
        # A write finds the directory and the fresh file there, so it gives no warning.
        written = self.in_process(lambda: orch.wait_on(PROJECT, [OTHER, "a block"], POLL))
        self.assertIn(f"waits on {OTHER}", written)
        self.assertNotIn("warning", written)

    def test_wait_on_with_an_unknown_account_refuses_after_its_own_directory(self):
        # A host without the account boss: a project with no orch directory of its own
        # is refused for that directory first, as on a host with the account; a
        # project that has one is refused for the account.
        (self.reviews / "orch" / "waits").unlink()
        refused = self.in_process(lambda: orch.wait_on("nobody", [OTHER, "a block"], POLL),
                                  known=False)
        self.assertIn(f"{self.home / 'ws' / 'reviews' / 'nobody' / 'orch'} does not exist",
                      refused)
        refused = self.in_process(lambda: orch.wait_on(PROJECT, [OTHER, "a block"], POLL),
                                  known=False)
        self.assertIn("the orchestrator account boss is not known", refused)
        self.assertFalse((self.reviews / "orch" / "waits").exists())


class TestQuietLines(OrchTestCase):
    def test_stall_line_is_no_change_for_the_next_hourly_tick(self):
        # A stall line goes from the queue into the event file. The hourly tick after it
        # finds no change: it writes the idle line and queues nothing, and the line goes
        # into no record of the loop.
        (self.reviews / "orch").mkdir()
        environment = {"HOME": str(self.home), "JIG_SRV": str(self.srv),
                       "JIG_LOCK_DIR": str(self.tmp / "lock")}
        with mock.patch.dict(os.environ, environment):
            loop = orch.Orch(PROJECT)
            stall = "stall: other idle since 10:00 (waits on: a block)"
            loop.queue, loop.stopping, loop.held = [(stall, orch.QUIET)], False, None
            loop.changed, loop.last_change = False, orch.now_text()
            loop.append_queue()
            self.assertEqual(self.events(), [stall])
            self.assertFalse(loop.changed)
            loop.next_tick, loop.hourly = 0.0, 3600.0
            loop.reminded, loop.remind_problem = set(), None
            loop.tick()
        self.assertEqual(loop.queue, [])
        self.assertIn("idle: waits for the orchestrator", self.read(
            self.clone / "impl" / "orch" / "updates.log"))
        for record in ("reminded", "reported", "announced"):
            self.assertFalse((self.reviews / "orch" / record).exists(), record)


class WaitsTestCase(TempTestCase):
    """jig orch <project> wait-on, run as a command in a home with two orch directories."""

    def setUp(self):
        super().setUp()
        self.mine = self.home / "ws" / "reviews" / PROJECT / "orch"
        self.theirs = self.home / "ws" / "reviews" / OTHER / "orch"
        self.mine.mkdir(parents=True)
        self.theirs.mkdir(parents=True)
        self.fresh()
        conf = self.home / ".config" / "jig" / f"{PROJECT}.conf"
        conf.parent.mkdir(parents=True)
        conf.write_text("REPO=~/ws/src/demo\nBRANCH=master\nORCH_ACCOUNT=orchestrator\n",
                        encoding="utf-8")
        run_as_orchestrator(conf)

    def fresh(self, state="busy", since=None, written=None):
        """Write the other project's activity file as its running loop does."""
        now = datetime.datetime.now().astimezone()
        written = written or now
        (self.theirs / "activity").write_text(
            f"{state}\t{orch.stamp(since or written)}\t{orch.stamp(written)}\n",
            encoding="utf-8")

    def wait_on(self, *args, **extra):
        return run([ORCH, PROJECT, "wait-on", *args], env=self.env(**extra))

    def waits(self):
        path = self.mine / "waits"
        return [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()] \
            if path.exists() else []


class TestWaitOn(WaitsTestCase):
    def test_write_replace_and_kept_since(self):
        # The first call writes the line; the same text again keeps its since; a new
        # text replaces the line with a new since. Tabs and newlines become spaces.
        result = self.wait_on(OTHER, "the", "step\t10\nblock")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("warning", result.stdout)
        [[other, since, what]] = self.waits()
        self.assertEqual((other, what), (OTHER, "the step 10 block"))
        self.assertIsNotNone(orch.parse_stamp(since))
        # The stamps count whole seconds: wait for the next one, so that a since that
        # the second call wrongly renewed would differ from the first.
        self.assertTrue(wait_for(
            lambda: orch.stamp(datetime.datetime.now().astimezone()) != since),
            "the clock did not reach the next second")
        self.assertEqual(self.wait_on(OTHER, "the step 10 block").returncode, 0)
        self.assertEqual(self.waits(), [[OTHER, since, "the step 10 block"]])
        self.assertEqual(self.wait_on(OTHER, "a release").returncode, 0)
        [[_, new_since, what]] = self.waits()
        self.assertEqual(what, "a release")
        self.assertNotEqual(new_since, since)
        self.assertEqual(list(self.mine.glob(".waits.*")), [])

    def test_clear_and_clear_of_a_missing_line(self):
        third = self.home / "ws" / "reviews" / "third" / "orch"
        third.mkdir(parents=True)
        self.wait_on(OTHER, "a block")
        self.wait_on("third", "a review")
        result = self.wait_on(OTHER, "--clear")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([fields[0] for fields in self.waits()], ["third"])
        result = self.wait_on(OTHER, "--clear")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("did not wait on other", result.stdout)
        self.assertEqual([fields[0] for fields in self.waits()], ["third"])

    def test_list_shows_each_wait_with_the_state_of_the_other_or_no_waits(self):
        result = self.wait_on()
        self.assertEqual((result.returncode, result.stdout.strip()),
                         (0, f"jig orch: {PROJECT}: no waits"))
        self.wait_on(OTHER, "a block")
        since = datetime.datetime.now().astimezone() - datetime.timedelta(minutes=20)
        self.fresh("idle", since)
        result = self.wait_on()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, rf"^jig orch: {PROJECT}: waits on other: idle since "
                                        rf"{re.escape(orch.stamp(since))}; waited on since \S+: a "
                                        rf"block\n$")
        (self.theirs / "activity").unlink()
        self.assertIn("waits on other: no activity file;", self.wait_on().stdout)

    def test_usage_errors_and_the_refusal(self):
        for args in ((PROJECT, "a block"), ("Not/A-name", "a block"), (OTHER,),
                     (OTHER, " \t "), (OTHER, "--clear", "now")):
            result = self.wait_on(*args)
            self.assertEqual(result.returncode, 2, args)
        self.assertEqual(self.waits(), [])
        result = self.wait_on("nobody", "a block")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(result.stderr.strip().splitlines()), 1)
        self.assertIn("no orchestrator of nobody", result.stderr)
        self.assertEqual(self.waits(), [])

    def test_refusal_when_the_project_itself_has_no_orch_directory(self):
        # The first name is mistyped, so its orch directory does not exist. The wait
        # would sit in a file that no loop reads; the command refuses in one line that
        # names the directory, and makes nothing.
        result = run([ORCH, "nobody", "wait-on", OTHER, "a block"], env=self.env())
        missing = self.home / "ws" / "reviews" / "nobody"
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(result.stderr.count("\n"), 1, result.stderr)
        self.assertIn(f"{missing / 'orch'} does not exist", result.stderr)
        self.assertFalse(missing.exists())

    def test_missing_or_stale_activity_file_gives_a_warning_after_the_write(self):
        (self.theirs / "activity").unlink()
        result = self.wait_on(OTHER, "a block")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.waits()), 1)
        warning = [line for line in result.stdout.splitlines() if "warning" in line]
        self.assertEqual(len(warning), 1)
        self.assertIn("older than 0.8.0 or no loop runs", warning[0])
        # With polls of a minute, a file written just now is fresh however slowly the
        # command starts, and one written an hour ago is stale; no test waits on a clock.
        self.fresh()
        result = self.wait_on(OTHER, "a block", JIG_ORCH_ACTIVITY="60")
        self.assertNotIn("warning", result.stdout)
        hour_ago = datetime.datetime.now().astimezone() - datetime.timedelta(hours=1)
        self.fresh(written=hour_ago)
        result = self.wait_on(OTHER, "a block", JIG_ORCH_ACTIVITY="60")
        self.assertIn(f"warning: other has no activity file since {orch.stamp(hour_ago)}",
                      result.stdout)


class TestStatusLines(OrchTestCase):
    def setUp(self):
        super().setUp()
        run_as_orchestrator(self.home / ".config" / "jig" / f"{PROJECT}.conf")

    def test_status_prints_the_activity_and_each_wait(self):
        # No loop runs; the activity file is the one the last loop left, and the waits
        # file holds one wait on a project whose loop writes no activity file.
        orch_files = self.reviews / "orch"
        orch_files.mkdir()
        now = datetime.datetime.now().astimezone()
        (orch_files / "activity").write_text(f"down\t{orch.stamp(now)}\t{orch.stamp(now)}\n",
                                             encoding="utf-8")
        (orch_files / "waits").write_text(f"{OTHER}\t{orch.stamp(now)}\ta block\n",
                                          encoding="utf-8")
        result = self.orch("status")
        self.assertEqual(result.returncode, 3, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[1], f"jig orch: {PROJECT}: activity: down since "
                                   f"{orch.stamp(now)}")
        self.assertEqual(lines[2], f"jig orch: {PROJECT}: waits on other: no activity file; "
                                   f"waited on since {orch.stamp(now)}: a block")

    def test_status_prints_the_line_of_the_waiting_file_or_none(self):
        # With no waiting file the line before the hold line, which comes last, says
        # none; with one, it is the file's line as the orchestrator wrote it, whatever
        # its time.
        orch_files = self.reviews / "orch"
        orch_files.mkdir()
        result = self.orch("status")
        self.assertEqual(result.stdout.splitlines()[-2], f"jig orch: {PROJECT}: waiting: none")
        self.assertTrue(result.stdout.splitlines()[-1].startswith(f"jig orch: {PROJECT}: hold: "))
        line = "2026-11-19T20:41:07-08:00 waits on Eric: the yes for the release"
        (orch_files / "waiting").write_text(line + "\n", encoding="utf-8")
        result = self.orch("status")
        self.assertEqual(result.stdout.splitlines()[-2],
                         f"jig orch: {PROJECT}: waiting: {line}")


class LoopWaitsCase(OrchTestCase):
    """A running loop with short activity polls and a short stall time.

    The loop calls a project down when its activity file is older than 3 polls, and
    takes a gap of more than 3 polls between its own polls for a freeze of the host.
    A busy host can hold back a write of the other loop, or a poll of this one, by
    BUSY_DELAY; and the file's stamp counts whole seconds, so it can look up to a
    second older than it is. A poll of BUSY_DELAY leaves room for both, so that load
    never makes a busy project look down or makes a freeze. The stall time is 3 polls,
    so a loop that stalled too early, at half of it, would still show it.
    """

    activity = str(BUSY_DELAY)
    stall = str(3 * BUSY_DELAY)

    def setUp(self):
        super().setUp()
        run_as_orchestrator(self.home / ".config" / "jig" / f"{PROJECT}.conf")

    def base_env(self):
        env = super().base_env()
        env.update(JIG_ORCH_ACTIVITY=self.activity, JIG_ORCH_STALL_SECONDS=self.stall)
        return env

    def activity_file(self):
        return orch.parse_activity(self.read(self.reviews / "orch" / "activity"))


class TestLoopActivity(LoopWaitsCase):
    def test_loop_writes_its_state_keeps_since_and_writes_down_when_it_stops(self):
        # The session waits at its input box: idle, with a since that stays across
        # writes. A fresh unit lock makes it unit with a new since; the stop writes down.
        self.start()
        self.until(lambda: self.activity_file() and self.activity_file()[0] == "idle",
                   what="the idle activity line")
        first = self.activity_file()
        self.until(lambda: self.activity_file()[2] > first[2], what="a second write")
        self.assertEqual(self.activity_file()[:2], first[:2])
        locks = self.tmp / "lock"
        locks.mkdir()
        (locks / f"{PROJECT}-implementer").write_text(
            f"session={PROJECT}-impl-u1\nstart={orch.now_text()}\n", encoding="utf-8")
        self.until(lambda: self.activity_file()[0] == "unit", what="the unit state")
        self.assertGreater(self.activity_file()[1], first[1])
        self.assertEqual(self.orch("stop").returncode, 0, self.log())
        self.assertEqual(self.activity_file()[0], "down")


class TestLoopStall(LoopWaitsCase):
    def test_stall_line_of_a_down_project_reaches_the_event_file_after_the_stall_time(self):
        # The project waits on another whose loop writes no activity file, so it is
        # down from the first poll; host.conf holds a bad stall key, which the loop
        # logs once. The running loop appends one stall line to the event file, and not
        # before the stall time. The resumed line that follows busy polls takes the same
        # way to the event file; its rule is tested in-process with the stall rule.
        (self.srv / "host.conf").write_text("ORCH_STALL_MINUTES=soon\n", encoding="utf-8")
        # The wait is written before the first start, so the project's own orch
        # directory is made here, as an earlier start of its loop would have made it.
        (self.reviews / "orch").mkdir(parents=True)
        (self.home / "ws" / "reviews" / OTHER / "orch").mkdir(parents=True)
        result = run([ORCH, PROJECT, "wait-on", OTHER, "the step 10 block"],
                     env=self.base_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        began = time.monotonic()
        self.start()
        self.until(lambda: any(line.startswith("stall: ") for line in self.events()),
                   what="the stall line")
        stalled = time.monotonic() - began
        [stall] = [line for line in self.events() if line.startswith("stall: ")]
        self.assertRegex(stall, r"^stall: other down since \d\d:\d\d \(waits on: the step 10 "
                                r"block\)$")
        self.assertGreaterEqual(stalled, float(self.stall))
        # The loop has polled the other project's file several times by now, and the
        # bad key still has one line.
        self.assertEqual(self.log().count("ORCH_STALL_MINUTES='soon' is not a whole number"), 1)
        print(f"\nstall line {stalled:.1f} s after the start, stall time {self.stall} s",
              file=sys.stderr)


class TestLoopAccountIdle(LoopWaitsCase):
    def test_the_line_of_an_idle_account_reaches_the_event_file_after_the_stall_time(self):
        # The worker accounts are a and b, and b runs a unit from before the start. The
        # running loop appends one line for a, not before the stall time, and none for
        # b; the session stays idle, but a unit runs, so no idle event of the project.
        accounts_a_and_b(self)
        began = time.monotonic()
        self.start()
        self.until(lambda: any(line.startswith("idle: ") for line in self.events()),
                   what="the idle line of a")
        waited = time.monotonic() - began
        self.assertGreaterEqual(waited, float(self.stall))
        time.sleep(2 * float(self.activity))
        idle = [line for line in self.events() if line.startswith("idle: ")]
        self.assertEqual(len(idle), 1, idle)
        self.assertRegex(idle[0], rf"^idle: a: no unit since \d\d:\d\d; start the next "
                                  rf"step, or write why you wait in "
                                  rf"~/ws/reviews/{PROJECT}/orch/waiting$")


    def test_an_account_added_to_the_conf_file_of_a_running_loop_gets_its_line(self):
        # a and b run units, so neither gets a line. Once the loop has polled, the test
        # adds c to IMPL_ACCOUNT: the running loop appends one line of c, with no
        # restart, and not before one stall time after the change.
        accounts_a_and_b(self)
        (self.tmp / "lock" / f"{PROJECT}-a").write_text(
            f"session={PROJECT}-impl-u2\nstart={orch.now_text()}\n", encoding="utf-8")
        self.start()
        self.until(lambda: self.activity_file() and self.activity_file()[0] == "unit",
                   what="the first poll")
        conf = self.home / ".config" / "jig" / f"{PROJECT}.conf"
        conf.write_text(conf.read_text(encoding="utf-8").replace(
            "IMPL_ACCOUNT=b\n", "IMPL_ACCOUNT=b c\n"), encoding="utf-8")
        added = time.monotonic()
        self.until(lambda: any(line.startswith("idle: c: ") for line in self.events()),
                   what="the idle line of c")
        self.assertGreaterEqual(time.monotonic() - added, float(self.stall))
        time.sleep(2 * float(self.activity))
        idle = [line for line in self.events() if line.startswith("idle: ")]
        self.assertEqual(len(idle), 1, idle)
        self.assertRegex(idle[0], r"^idle: c: no unit since \d\d:\d\d; start the next ")


class TestLoopReportAfterWaiting(LoopWaitsCase, ReportTestCase):
    """A running loop with the polls of LoopWaitsCase and a fixture origin, whose report
    commits the loop turns into report lines."""

    def test_a_report_line_after_the_waiting_file_gives_the_line_of_an_account(self):
        # The worker accounts are a and b, and b runs a unit. The orchestrator writes the
        # waiting file once the loop has polled, so the file is newer than the start of
        # the loop: no line of a in two stall times. Then the report of u1 reaches
        # origin, and the loop appends its report line. The line of a comes one stall
        # time after that line and not before, by the times of the loop's own log, which
        # count whole seconds: a time from the push would also count the fetch and the
        # poll that follow it, and could pass a loop that gives the line at once.
        accounts_a_and_b(self)
        self.start()
        self.until(lambda: self.activity_file() and self.activity_file()[0] == "unit",
                   what="the first poll")
        (self.reviews / "orch" / "waiting").write_text(
            f"{orch.now_text()} waits on Eric: a yes\n", encoding="utf-8")
        time.sleep(2 * float(self.stall))
        self.assertEqual([line for line in self.events() if line.startswith("idle: ")], [])
        self.push_log("u1", "OK")
        self.until(lambda: any(line.startswith("idle: a: ") for line in self.events()),
                   what="the line of a")

        def logged(start):
            [moment] = [line.split(" ", 1)[0] for line in self.log().splitlines()
                        if line.split(" ", 1)[1:] and line.split(" ", 1)[1].startswith(start)]
            return datetime.datetime.fromisoformat(moment)

        waited = logged("queued: idle: a: ") - logged("appended: report: u1 OK")
        self.assertGreaterEqual(waited.total_seconds(), float(self.stall) - 1)
        events = self.events()
        self.assertLess(events.index("report: u1 OK"),
                        [line.startswith("idle: a: ") for line in events].index(True))


FIXTURE = [sys.executable, "-c",
           "import pathlib, signal, sys, time\n"
           "def ended(number, frame):\n"
           "    pathlib.Path(sys.argv[1]).write_text('SIGTERM\\n')\n"
           "    sys.exit(0)\n"
           "signal.signal(signal.SIGTERM, ended)\n"
           "time.sleep(120)\n"]


class TestRollover(OrchTestCase):
    """jig orch rollover. In the refusal tests the test itself holds the loop's lock, in
    place of a loop, and makes the session with a fixture process in place of Claude
    Code that notes a SIGTERM in a file."""

    def setUp(self):
        super().setUp()
        (self.reviews / "orch").mkdir()
        self.claude_id = str(uuid.uuid4())

    def hold_lock(self):
        descriptor = os.open(self.reviews / "orch" / "loop.lock", os.O_RDWR | os.O_CREAT)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.write(descriptor, b"1\n")
        self.addCleanup(os.close, descriptor)

    def fixture_session(self, record=True, command=None):
        """Start the session with the fixture, and record it as the loop's own."""
        noted = self.tmp / "fixture-signal"
        words = command or [*FIXTURE, str(noted), "--session-id", self.claude_id]
        result = self.tmux("new-session", "-d", "-s", SESSION, "-x", "80", "-y", "20",
                           "exec " + subprocess.list2cmdline(words))
        self.assertEqual(result.returncode, 0, result.stderr)
        tmux_id = self.tmux("display-message", "-p", "-t", f"={SESSION}:",
                            "#{session_id}").stdout.strip()
        if record:
            (self.reviews / "orch" / "session-ids").write_text(
                f"{tmux_id} {self.claude_id}\n", encoding="utf-8")
        if command is None:
            self.until(lambda: self.claude_id in self.arguments(), what="the fixture process")
        return noted

    def arguments(self):
        """The arguments of the process of the session's pane, as one text."""
        try:
            return pathlib.Path(f"/proc/{self.pane()['pid']}/cmdline").read_text(
                errors="replace").replace("\0", " ")
        except (OSError, TypeError):
            return ""

    def where(self):
        """The TMUX and TMUX_PANE values of a shell inside the session's pane."""
        shown = self.tmux("display-message", "-p", "-t", f"={SESSION}:",
                          "#{socket_path}\t#{pane_id}").stdout.strip().split("\t")
        return {"TMUX": f"{shown[0]},1,0", "TMUX_PANE": shown[1]}

    def rollover(self, **extra):
        env = self.base_env()
        env.update(extra)
        return run([ORCH, PROJECT, "rollover"], env=env)

    def assert_refused(self, result, words, pid=None):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(len(result.stderr.strip().splitlines()), 1, result.stderr)
        self.assertIn(words, result.stderr)
        self.assertEqual(result.stdout, "")
        if pid is not None:
            os.kill(pid, 0)
            self.assertFalse((self.tmp / "fixture-signal").exists())

    def test_refusals_signal_nothing(self):
        # No loop runs: refused, though the session is its own and the caller in it.
        noted = self.fixture_session()
        pid, inside = self.pane()["pid"], self.where()
        self.assert_refused(self.rollover(**inside), "no loop runs", pid)
        self.hold_lock()
        # The caller outside the pane: another pane ID, or the same ID on another server.
        self.assert_refused(self.rollover(TMUX=inside["TMUX"], TMUX_PANE="%99"),
                            "does not run inside the pane", pid)
        self.assert_refused(self.rollover(TMUX="/tmp/no-such-socket,1,0",
                                          TMUX_PANE=inside["TMUX_PANE"]),
                            "does not run inside the pane", pid)
        self.assert_refused(self.rollover(), "does not run inside the pane", pid)
        # A session whose IDs differ from the record is not the loop's own.
        (self.reviews / "orch" / "session-ids").write_text(f"$99 {uuid.uuid4()}\n",
                                                          encoding="utf-8")
        self.assert_refused(self.rollover(**inside), "is not the loop's own", pid)
        self.assertFalse(noted.exists())

    def test_session_that_is_not_live_or_runs_another_process_is_refused(self):
        self.hold_lock()
        self.assert_refused(self.rollover(), "is not live")
        # The pane's start command names the session ID, but the process that runs
        # there, after the shell's exec, does not hold it among its arguments.
        self.fixture_session(command=["sleep", "120", ";", "--session-id", self.claude_id])
        tmux_id = self.tmux("display-message", "-p", "-t", f"={SESSION}:",
                            "#{session_id}").stdout.strip()
        (self.reviews / "orch" / "session-ids").write_text(f"{tmux_id} {self.claude_id}\n",
                                                          encoding="utf-8")
        pid = self.pane()["pid"]
        self.assert_refused(self.rollover(**self.where()), "does not run with --session-id",
                            pid)
        self.tmux("kill-session", "-t", f"={SESSION}")
        self.until(lambda: self.pane() is None, what="the end of the session")
        self.assert_refused(self.rollover(), "is not live")

    def test_own_pane_gets_sigterm_and_the_loop_starts_the_next_session(self):
        # A real loop runs the double for claude in its pane. A process outside the pane
        # that carries the same session ID, as a fork would, is not signalled.
        self.start()
        first = self.pane()
        bystander = subprocess.Popen([*FIXTURE, str(self.tmp / "bystander-signal"),
                                      "--session-id", self.session_ids()[0]])
        self.addCleanup(bystander.kill)
        result = self.rollover(**self.where())
        self.assertEqual(result.returncode, 0, result.stderr + self.log())
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertIn(f"ending Claude Code session {self.session_ids()[0]}", result.stdout)
        self.until(lambda: len(self.calls()) == 2 and self.ready(),
                   what="the next session")
        self.assertEqual(self.pane()["id"], first["id"])
        self.assertIsNone(bystander.poll())
        self.assertFalse((self.tmp / "bystander-signal").exists())
        os.kill(self.loop_pid(), 0)


if __name__ == "__main__":
    unittest.main()
